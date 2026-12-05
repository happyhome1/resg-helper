from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from .config import CACHE_DIR

logger = logging.getLogger("resg_helper.resg_api")

CDN_BASE = "https://cdn.resg.top"
API_BASE = f"{CDN_BASE}/api/v1"

QUALITY_LABELS = {
    1: "白银",
    2: "黄金",
    3: "棱彩",
}

QUALITY_COLORS = {
    1: "#A8B8C8",  # Silver
    2: "#E6B84C",  # Gold
    3: "#D87BFF",  # Prismatic
}

TIER_TO_GRADE = {
    "T0": "S+",
    "T1": "S",
    "T2": "A",
    "T3": "B",
    "T4": "C",
    "T5": "D",
}

SUMMONER_SPELLS = {
    1: "净化",
    3: "虚弱",
    4: "闪现",
    6: "幽灵疾步",
    7: "治疗",
    11: "惩戒",
    13: "清晰术",
    14: "点燃",
    21: "屏障",
    32: "标记(雪球)",
}


def strip_html(text: str) -> str:
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _parse_es_module_json(raw_text: str):
    text = raw_text.strip()
    prefix = "export default "
    if text.startswith(prefix):
        text = text[len(prefix) :].strip()
    if text.endswith(";"):
        text = text[:-1].strip()
    return json.loads(text)


def compute_champ_augment_grade(
    wr: float, delta_wr: float, matches: int, fallback_tier: str = "T3"
) -> str:
    """Map champion-specific augment win-rate lift & win-rate into S+/S/A/B/C/D."""
    if matches < 50:
        return TIER_TO_GRADE.get(fallback_tier, "B")
    if delta_wr >= 0.038 or (delta_wr >= 0.025 and wr >= 0.60):
        return "S+"
    if delta_wr >= 0.015 or wr >= 0.57:
        return "S"
    if delta_wr >= -0.002 or wr >= 0.525:
        return "A"
    if delta_wr >= -0.022:
        return "B"
    if delta_wr >= -0.045:
        return "C"
    return "D"


@dataclass
class AugmentInfo:
    id: int
    name: str
    description: str
    tooltip: str
    icon_rel_path: str
    matches: int
    win_rate: float
    pick_rate: float
    tier: str
    quality: int

    @property
    def quality_label(self) -> str:
        return QUALITY_LABELS.get(self.quality, "强化")

    @property
    def grade(self) -> str:
        return TIER_TO_GRADE.get(self.tier, "B")

    @property
    def clean_desc(self) -> str:
        return strip_html(self.tooltip or self.description)


@dataclass
class ChampionInfo:
    id: int
    name: str  # e.g. 疾风剑豪
    title: str  # e.g. 亚索
    alias: str  # e.g. Yasuo
    roles: List[str]
    icon_rel_path: str
    matches: int
    win_rate: float
    tier: str

    @property
    def display_name(self) -> str:
        if self.title and self.title != self.name:
            return f"{self.title} · {self.name}"
        return self.name


@dataclass
class ChampAugmentStat:
    id: int
    name: str
    quality: int
    matches: int
    win_rate: float
    pick_rate: float
    delta_wr: float
    confidence: str
    grade: str
    global_tier: str
    description: str
    icon_rel_path: str

    @property
    def quality_label(self) -> str:
        return QUALITY_LABELS.get(self.quality, "强化")


@dataclass
class ItemStat:
    item_id: int
    name: str
    icon_rel_path: str
    matches: int
    win_rate: float
    pick_rate: float


@dataclass
class BuildRow:
    rank: int
    ids: List[int]
    labels: List[str]
    matches: int
    win_rate: float
    pick_rate: float


@dataclass
class ComboItemBuild:
    item_ids: List[int]
    item_names: List[str]
    matches: int
    win_rate: float


@dataclass
class AugmentCombo:
    """Two-augment synergy combo from RESG (.ac.js) with paired item builds."""

    rank: int
    augment_ids: List[int]
    augment_names: List[str]
    qualities: List[int]
    matches: int
    win_rate: float
    delta_wr: float
    builds: List[ComboItemBuild] = field(default_factory=list)


@dataclass
class ChampionDetail:
    champion: ChampionInfo
    recommended_augments: List[ChampAugmentStat]
    augment_by_id: Dict[int, ChampAugmentStat]
    top_items: List[ItemStat]
    two_item_combos: List[BuildRow]
    starting_items: List[BuildRow]
    boots: List[BuildRow]
    spells: List[BuildRow]
    skill_orders: List[BuildRow]
    augment_combos: List[AugmentCombo] = field(default_factory=list)
    single_aug_builds: Dict[int, List[ComboItemBuild]] = field(default_factory=dict)
    _synergies_by_aug_id: Dict[int, List[AugmentCombo]] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        idx: Dict[int, List[AugmentCombo]] = {}
        for combo in self.augment_combos:
            for aid in combo.augment_ids:
                idx.setdefault(aid, []).append(combo)
        for lst in idx.values():
            lst.sort(key=lambda c: (c.matches >= 200, c.delta_wr, c.win_rate), reverse=True)
        self._synergies_by_aug_id = idx

    def get_synergies_for(self, augment_id: int, limit: int = 8) -> List[AugmentCombo]:
        """Return top 2-augment combos containing augment_id, sorted by delta_wr & reliability."""
        return self._synergies_by_aug_id.get(augment_id, [])[:limit]

    def find_best_synergy(self, candidate_id: int, picked_ids: List[int]) -> Optional[Tuple[str, AugmentCombo]]:
        """
        Given already-picked augments in the current match, find the strongest RESG
        2-augment combo that pairs candidate_id with one of picked_ids.
        Returns (partner_name, AugmentCombo) or None.
        """
        if not picked_ids:
            return None
        best_combo: Optional[AugmentCombo] = None
        best_partner: str = ""
        picked_set = set(picked_ids)
        for combo in self._synergies_by_aug_id.get(candidate_id, ()):
            others = [aid for aid in combo.augment_ids if aid != candidate_id]
            if any(o in picked_set for o in others):
                if best_combo is None or (combo.matches >= 100, combo.delta_wr, combo.win_rate) > (
                    best_combo.matches >= 100,
                    best_combo.delta_wr,
                    best_combo.win_rate,
                ):
                    best_combo = combo
                    partner_id = next(o for o in others if o in picked_set)
                    idx = combo.augment_ids.index(partner_id)
                    best_partner = combo.augment_names[idx]
        if best_combo is None:
            return None
        return best_partner, best_combo


@dataclass
class AugmentEval:
    """Unified evaluation card shown in overlay or search results."""

    augment_id: int
    name: str
    quality: int
    grade: str
    win_rate: float
    pick_rate: float
    matches: int
    delta_wr: Optional[float]  # Present when champion-specific
    tier_label: str  # e.g. "英雄专属" or "全局 T1"
    description: str
    icon_rel_path: str
    confidence: str = ""
    match_score: float = 1.0  # OCR/icon match confidence
    source: str = ""  # "ocr" / "icon" / "hybrid"
    synergy_hint: str = ""  # e.g. "搭「xxx」胜率 74.9% (+16.4%)"
    paired_items_hint: str = ""  # e.g. "配装：饮血剑 + 死舞"

    @property
    def quality_label(self) -> str:
        return QUALITY_LABELS.get(self.quality, "强化")


class ResgClient:
    """Fetches and caches RESG ARAM Mayhem stats and game icons."""

    def __init__(self, cache_dir: Path = CACHE_DIR, ttl_seconds: int = 6 * 3600):
        self.cache_dir = cache_dir
        self.data_cache = cache_dir / "api"
        self.icon_cache = cache_dir / "icons"
        self.data_cache.mkdir(parents=True, exist_ok=True)
        self.icon_cache.mkdir(parents=True, exist_ok=True)
        self.ttl_seconds = ttl_seconds
        self._tls = threading.local()
        self._http_lock = threading.Lock()
        self._http_clients: List[httpx.Client] = []
        self._closed = False

        self.versions: List[dict] = []
        self.active_version: str = ""
        self.augments: Dict[int, AugmentInfo] = {}
        self.augments_by_name: Dict[str, AugmentInfo] = {}
        self.champions: Dict[int, ChampionInfo] = {}
        self.champions_by_alias: Dict[str, ChampionInfo] = {}
        self.items_detail: Dict[int, dict] = {}
        self._champ_details_mem: Dict[Tuple[str, int], ChampionDetail] = {}

    def _get_http(self) -> httpx.Client:
        cli = getattr(self._tls, "client", None)
        if cli is None or cli.is_closed:
            cli = httpx.Client(
                timeout=15.0,
                follow_redirects=True,
                headers={"User-Agent": "RESG-Helper/1.0 (+https://www.resg.top)"},
            )
            self._tls.client = cli
            with self._http_lock:
                if not self._closed:
                    self._http_clients.append(cli)
        return cli

    def close(self) -> None:
        with self._http_lock:
            self._closed = True
            clients = list(self._http_clients)
            self._http_clients.clear()
        for cli in clients:
            try:
                cli.close()
            except Exception:
                pass

    @staticmethod
    def _atomic_write_text(path: Path, text: str) -> None:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    @staticmethod
    def _atomic_write_bytes(path: Path, data: bytes) -> None:
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def _fetch_es_json(self, url: str, cache_name: str, force: bool = False):
        cache_path = self.data_cache / cache_name
        cache_path.parent.mkdir(parents=True, exist_ok=True)

        if not force and cache_path.exists():
            age = time.time() - cache_path.stat().st_mtime
            if age < self.ttl_seconds:
                try:
                    return json.loads(cache_path.read_text(encoding="utf-8"))
                except Exception:
                    pass

        try:
            resp = self._get_http().get(url)
            resp.raise_for_status()
            parsed = _parse_es_module_json(resp.text)
            self._atomic_write_text(cache_path, json.dumps(parsed, ensure_ascii=False))
            return parsed
        except Exception as exc:
            # Offline fallback to stale cache if available
            if cache_path.exists():
                logger.warning("Fetch %s failed (%s); using stale cache %s", url, exc, cache_name)
                return json.loads(cache_path.read_text(encoding="utf-8"))
            raise

    def load_base_data(self, preferred_version: str = "auto", force: bool = False) -> str:
        """Load versions, augments, champions, and item metadata (atomic swap for thread safety)."""
        versions = self._fetch_es_json(f"{API_BASE}/versions.js", "versions.json", force=force)
        if not versions:
            raise RuntimeError("无法获取 RESG 版本列表")

        if preferred_version != "auto" and any(v["version"] == preferred_version for v in versions):
            ver = preferred_version
        else:
            ver = versions[0]["version"]

        # 1. Augments
        aug_raw = self._fetch_es_json(
            f"{API_BASE}/versions/{ver}/augments.js",
            f"v_{ver}_augments.json",
            force=force,
        )
        new_augments: Dict[int, AugmentInfo] = {}
        new_augments_by_name: Dict[str, AugmentInfo] = {}
        for item in aug_raw.get("items", []):
            aug = AugmentInfo(
                id=int(item["id"]),
                name=str(item.get("name", "")).strip(),
                description=str(item.get("description", "")),
                tooltip=str(item.get("tooltip", "")),
                icon_rel_path=str(item.get("ip", "")),
                matches=int(item.get("tm", 0)),
                win_rate=float(item.get("wr", 0.0)),
                pick_rate=float(item.get("pr", 0.0)),
                tier=str(item.get("tier", "T3")),
                quality=int(item.get("quality", 1)),
            )
            new_augments[aug.id] = aug
            if aug.name:
                new_augments_by_name[aug.name] = aug

        # 2. Champions
        champ_raw = self._fetch_es_json(
            f"{API_BASE}/versions/{ver}/champions.js",
            f"v_{ver}_champions.json",
            force=force,
        )
        new_champions: Dict[int, ChampionInfo] = {}
        new_champions_by_alias: Dict[str, ChampionInfo] = {}
        for item in champ_raw.get("items", []):
            c = ChampionInfo(
                id=int(item["id"]),
                name=str(item.get("name", "")).strip(),
                title=str(item.get("title", "")).strip(),
                alias=str(item.get("alias", "")).strip(),
                roles=list(item.get("roles", [])),
                icon_rel_path=str(item.get("ip", "")),
                matches=int(item.get("tm", 0)),
                win_rate=float(item.get("wr", 0.0)),
                tier=str(item.get("tier", "T3")),
            )
            new_champions[c.id] = c
            if c.alias:
                new_champions_by_alias[c.alias.lower()] = c

        # 3. Items metadata (preserve previous dict on transient error)
        new_items = self.items_detail
        try:
            items_raw = self._fetch_es_json(
                f"{API_BASE}/items-detail.js",
                "items_detail.json",
                force=force,
            )
            new_items = {int(k): v for k, v in items_raw.items() if str(k).isdigit()}
        except Exception as exc:
            logger.warning("Failed to load items-detail.js: %s", exc)

        # Atomic reference swaps so concurrent readers never see half-cleared dicts
        self.versions = versions
        self.active_version = ver
        self.augments = new_augments
        self.augments_by_name = new_augments_by_name
        self.champions = new_champions
        self.champions_by_alias = new_champions_by_alias
        self.items_detail = new_items
        self._champ_details_mem = {}
        return self.active_version

    def get_champion_by_name_or_alias(self, query: str) -> Optional[ChampionInfo]:
        q = query.strip().lower()
        if not q:
            return None
        if q in self.champions_by_alias:
            return self.champions_by_alias[q]
        for c in self.champions.values():
            if q == c.name.lower() or q == c.title.lower() or q == c.alias.lower():
                return c
        # Partial match fallback
        for c in self.champions.values():
            if q in c.name.lower() or q in c.title.lower() or q in c.alias.lower():
                return c
        return None

    def get_champion_detail(self, champion_id: int, force: bool = False) -> Optional[ChampionDetail]:
        if not self.active_version or champion_id not in self.champions:
            return None
        key = (self.active_version, champion_id)
        if not force and key in self._champ_details_mem:
            return self._champ_details_mem[key]

        raw = self._fetch_es_json(
            f"{API_BASE}/versions/{self.active_version}/champions/{champion_id}.js",
            f"v_{self.active_version}_champ_{champion_id}.json",
            force=force,
        )
        champ = self.champions[champion_id]

        # Decode ra: [id, quality, tm, wm, wr*10000, pr*10000, awr*10000, dl*10000, cl, ch, cf]
        rec_augs: List[ChampAugmentStat] = []
        aug_by_id: Dict[int, ChampAugmentStat] = {}
        for row in raw.get("ra", []):
            if not isinstance(row, list) or len(row) < 8:
                continue
            aid = int(row[0])
            base_aug = self.augments.get(aid)
            quality = int(row[1] or (base_aug.quality if base_aug else 1))
            tm = int(row[2] or 0)
            wr = float(row[4] or 0) / 10000.0
            pr = float(row[5] or 0) / 10000.0
            dl = float(row[7] or 0) / 10000.0
            cf = str(row[10]) if len(row) > 10 else ""
            global_tier = base_aug.tier if base_aug else "T3"
            grade = compute_champ_augment_grade(wr, dl, tm, global_tier)
            stat = ChampAugmentStat(
                id=aid,
                name=base_aug.name if base_aug else f"海克斯 #{aid}",
                quality=quality,
                matches=tm,
                win_rate=wr,
                pick_rate=pr,
                delta_wr=dl,
                confidence=cf,
                grade=grade,
                global_tier=global_tier,
                description=base_aug.clean_desc if base_aug else "",
                icon_rel_path=base_aug.icon_rel_path if base_aug else f"/assets/game/augment-icons/{aid}.png",
            )
            rec_augs.append(stat)
            aug_by_id[aid] = stat

        # Sort recommended augments: prioritize reliable sample size + delta win rate
        rec_augs.sort(key=lambda x: (x.matches >= 100, x.delta_wr, x.win_rate), reverse=True)

        # Decode ia.items: [item_id, tm, wm, wr*10000, pr*10000]
        top_items: List[ItemStat] = []
        ia = raw.get("ia") or {}
        for row in ia.get("items", []):
            if isinstance(row, list) and len(row) >= 5:
                iid = int(row[0])
                meta = self.items_detail.get(iid, {})
                top_items.append(
                    ItemStat(
                        item_id=iid,
                        name=str(meta.get("name", f"装备 #{iid}")),
                        icon_rel_path=str(meta.get("ip", f"/assets/game/item-icons/{iid}.png")),
                        matches=int(row[1] or 0),
                        win_rate=float(row[3] or 0) / 10000.0,
                        pick_rate=float(row[4] or 0) / 10000.0,
                    )
                )

        def decode_build_rows(rows, kind: str) -> List[BuildRow]:
            out: List[BuildRow] = []
            for r in rows or []:
                if not isinstance(r, list) or len(r) < 6:
                    continue
                rank = int(r[0] or 0)
                vals = r[1] if isinstance(r[1], list) else []
                ids: List[int] = []
                labels: List[str] = []
                for v in vals:
                    if isinstance(v, int):
                        ids.append(v)
                        if kind == "spell":
                            labels.append(SUMMONER_SPELLS.get(v, f"技能{v}"))
                        else:
                            meta = self.items_detail.get(v, {})
                            labels.append(str(meta.get("name", f"#{v}")))
                    else:
                        labels.append(str(v))
                out.append(
                    BuildRow(
                        rank=rank,
                        ids=ids,
                        labels=labels,
                        matches=int(r[2] or 0),
                        win_rate=float(r[4] or 0) / 10000.0,
                        pick_rate=float(r[5] or 0) / 10000.0,
                    )
                )
            return out

        combos = (ia.get("combos") or {}).get("2") or (ia.get("combos") or {}).get("1") or []
        b = raw.get("b") or {}

        # Fetch champion augment combos & paired builds (.ac.js)
        aug_combos: List[AugmentCombo] = []
        single_aug_builds: Dict[int, List[ComboItemBuild]] = {}
        try:
            ac_raw = self._fetch_es_json(
                f"{API_BASE}/versions/{self.active_version}/champions/{champion_id}.ac.js",
                f"v_{self.active_version}_champ_{champion_id}_ac.json",
                force=force,
            )
            if isinstance(ac_raw, dict):
                def _decode_builds(b_list) -> List[ComboItemBuild]:
                    res: List[ComboItemBuild] = []
                    for br in b_list or []:
                        if isinstance(br, list) and len(br) >= 3 and isinstance(br[0], list):
                            iids = [int(x) for x in br[0] if isinstance(x, int)]
                            inames = [
                                str(self.items_detail.get(iid, {}).get("name", f"#{iid}"))
                                for iid in iids
                            ]
                            res.append(
                                ComboItemBuild(
                                    item_ids=iids,
                                    item_names=inames,
                                    matches=int(br[1] or 0),
                                    win_rate=float(br[2] or 0) / 10000.0,
                                )
                            )
                    return res

                for row in ac_raw.get("1") or []:
                    if isinstance(row, list) and len(row) >= 8 and isinstance(row[1], list) and row[1]:
                        aid = int(row[1][0])
                        single_aug_builds[aid] = _decode_builds(row[7])

                for row in ac_raw.get("2") or []:
                    if isinstance(row, list) and len(row) >= 8 and isinstance(row[1], list) and len(row[1]) >= 2:
                        aids = [int(x) for x in row[1]]
                        anames = [
                            self.augments[a].name if a in self.augments else f"海克斯#{a}"
                            for a in aids
                        ]
                        quals = [
                            self.augments[a].quality if a in self.augments else 1
                            for a in aids
                        ]
                        aug_combos.append(
                            AugmentCombo(
                                rank=int(row[0] or 0),
                                augment_ids=aids,
                                augment_names=anames,
                                qualities=quals,
                                matches=int(row[2] or 0),
                                win_rate=float(row[4] or 0) / 10000.0,
                                delta_wr=float(row[5] or 0) / 10000.0,
                                builds=_decode_builds(row[7]),
                            )
                        )
                aug_combos.sort(key=lambda x: (x.matches >= 300, x.delta_wr, x.win_rate), reverse=True)
        except Exception:
            pass

        detail = ChampionDetail(
            champion=champ,
            recommended_augments=rec_augs,
            augment_by_id=aug_by_id,
            top_items=top_items[:12],
            two_item_combos=decode_build_rows(combos, "item")[:5],
            starting_items=decode_build_rows(raw.get("si", []), "item")[:4],
            boots=decode_build_rows(b.get("BOOTS", []), "item")[:4],
            spells=decode_build_rows(b.get("SPELLS", []), "spell")[:4],
            skill_orders=decode_build_rows(b.get("SKILL_ORDER", []), "skill")[:4],
            augment_combos=aug_combos,
            single_aug_builds=single_aug_builds,
        )
        self._champ_details_mem[key] = detail
        return detail

    def evaluate_augment(
        self,
        augment_id: int,
        champion_detail: Optional[ChampionDetail] = None,
        match_score: float = 1.0,
        source: str = "ocr",
        picked_augment_ids: Optional[List[int]] = None,
    ) -> Optional[AugmentEval]:
        """Return champion-specific evaluation (with synergy & build hints) if available."""
        base = self.augments.get(augment_id)
        synergy_hint = ""
        paired_items_hint = ""

        if champion_detail is not None:
            # 1. Check synergy with already-picked augments in the current match
            if picked_augment_ids:
                syn = champion_detail.find_best_synergy(augment_id, picked_augment_ids)
                if syn is not None:
                    partner_name, combo = syn
                    sign = "+" if combo.delta_wr >= 0 else ""
                    synergy_hint = (
                        f"搭「{partner_name}」胜率 {combo.win_rate*100:.1f}% ({sign}{combo.delta_wr*100:.1f}%)"
                    )
                    if combo.builds:
                        paired_items_hint = "配装：" + " + ".join(combo.builds[0].item_names[:3])

            # 2. Otherwise show its best popular partner combo or paired single-augment build
            if not synergy_hint:
                top_syns = champion_detail.get_synergies_for(augment_id, limit=1)
                if top_syns:
                    c0 = top_syns[0]
                    partner = next(
                        (n for aid, n in zip(c0.augment_ids, c0.augment_names) if aid != augment_id),
                        "",
                    )
                    if partner and c0.delta_wr > 0.01:
                        synergy_hint = f"绝配「{partner}」({c0.win_rate*100:.1f}%)"
            if not paired_items_hint and augment_id in champion_detail.single_aug_builds:
                b_list = champion_detail.single_aug_builds[augment_id]
                if b_list:
                    paired_items_hint = "推荐出装：" + " + ".join(b_list[0].item_names[:2])

        if champion_detail and augment_id in champion_detail.augment_by_id:
            s = champion_detail.augment_by_id[augment_id]
            return AugmentEval(
                augment_id=s.id,
                name=s.name,
                quality=s.quality,
                grade=s.grade,
                win_rate=s.win_rate,
                pick_rate=s.pick_rate,
                matches=s.matches,
                delta_wr=s.delta_wr,
                tier_label=f"{champion_detail.champion.title or champion_detail.champion.name} 专属",
                description=s.description,
                icon_rel_path=s.icon_rel_path,
                confidence=s.confidence,
                match_score=match_score,
                source=source,
                synergy_hint=synergy_hint,
                paired_items_hint=paired_items_hint,
            )
        if not base:
            return None
        return AugmentEval(
            augment_id=base.id,
            name=base.name,
            quality=base.quality,
            grade=base.grade,
            win_rate=base.win_rate,
            pick_rate=base.pick_rate,
            matches=base.matches,
            delta_wr=None,
            tier_label=f"全英雄 {base.tier}",
            description=base.clean_desc,
            icon_rel_path=base.icon_rel_path,
            match_score=match_score,
            source=source,
            synergy_hint=synergy_hint,
            paired_items_hint=paired_items_hint,
        )

    def get_icon_local_path(self, rel_path: str) -> Optional[Path]:
        """Map an icon relative path or URL to a safe local cache path."""
        if not rel_path:
            return None
        if rel_path.startswith(("http://", "https://")):
            clean = urlparse(rel_path).path.lstrip("/")
        else:
            clean = rel_path.lstrip("/")
        clean = clean.replace("..", "").lstrip("/")
        if not clean:
            return None
        return self.icon_cache / clean

    def get_icon_path(self, rel_path: str) -> Optional[Path]:
        """Download and cache a CDN icon locally; returns local file Path or None."""
        local_path = self.get_icon_local_path(rel_path)
        if local_path is None:
            return None
        if local_path.exists() and local_path.stat().st_size > 100:
            return local_path

        local_path.parent.mkdir(parents=True, exist_ok=True)
        url = rel_path if rel_path.startswith(("http://", "https://")) else f"{CDN_BASE}/{rel_path.lstrip('/')}"
        try:
            resp = self._get_http().get(url, timeout=8.0)
            if resp.status_code == 200 and len(resp.content) > 100:
                self._atomic_write_bytes(local_path, resp.content)
                return local_path
        except Exception as exc:
            logger.debug("Icon fetch failed (%s): %s", url, exc)
        return None
