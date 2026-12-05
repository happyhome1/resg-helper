from __future__ import annotations

import json
import logging
import os
import shutil
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List

logger = logging.getLogger("resg_helper.config")


def _resolve_app_dir() -> Path:
    """
    Resolve persistent app data directory (config.json, cache/, logs/).
    - Source mode: project root folder.
    - Frozen EXE mode: folder containing the .exe (portable), with automatic fallback
      to %LOCALAPPDATA%\\RESG-Helper if the EXE sits in a read-only folder (e.g. Program Files).
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        probe = exe_dir / f".resg_write_probe_{os.getpid()}"
        try:
            probe.write_text("", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return exe_dir
        except Exception:
            fallback = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RESG-Helper"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
    return Path(__file__).resolve().parent.parent


APP_DIR = _resolve_app_dir()
CACHE_DIR = APP_DIR / "cache"
CONFIG_PATH = APP_DIR / "config.json"


@dataclass
class SlotRect:
    """Normalized (0.0~1.0) bounding box for one augment card on the game screen."""

    x: float
    y: float
    w: float
    h: float


def default_augment_slots() -> List[SlotRect]:
    """
    Default normalized coordinates for the 3 ARAM Mayhem / Arena augment cards
    on standard 16:9 screens (e.g. 1920x1080, 2560x1440).
    """
    return [
        SlotRect(x=0.195, y=0.255, w=0.195, h=0.455),
        SlotRect(x=0.402, y=0.255, w=0.195, h=0.455),
        SlotRect(x=0.610, y=0.255, w=0.195, h=0.455),
    ]


def default_augment_slots_4() -> List[SlotRect]:
    """
    Default normalized coordinates when 4 augment cards appear in a round
    on standard 16:9 screens.
    """
    return [
        SlotRect(x=0.095, y=0.255, w=0.190, h=0.455),
        SlotRect(x=0.300, y=0.255, w=0.190, h=0.455),
        SlotRect(x=0.505, y=0.255, w=0.190, h=0.455),
        SlotRect(x=0.710, y=0.255, w=0.190, h=0.455),
    ]


@dataclass
class AppConfig:
    # Version: "auto" picks latest version from RESG
    version: str = "auto"

    # Global hotkeys (conflict-free defaults for League of Legends & NVIDIA Overlay)
    hotkey_toggle_sidebar: str = "F7"
    hotkey_scan_now: str = "F8"
    hotkey_toggle_overlay: str = "F6"

    # Edge pull-tab handle docked on right edge of screen for one-click sidebar pull-out
    edge_handle_enabled: bool = True
    edge_handle_y_ratio: float = 0.42

    # Scanning & overlay behavior
    auto_scan_enabled: bool = True
    scan_interval_ms: int = 1200
    overlay_auto_hide_seconds: int = 12
    overlay_opacity: float = 0.94
    sidebar_opacity: float = 0.95
    monitor_index: int = 1  # mss monitor index (1 = primary monitor)

    # Game integration
    lol_detect_enabled: bool = True
    lol_poll_interval_ms: int = 2000

    # Three-card and four-card normalized regions (0.0 ~ 1.0 of monitor width/height)
    augment_slots: List[SlotRect] = field(default_factory=default_augment_slots)
    augment_slots_4: List[SlotRect] = field(default_factory=default_augment_slots_4)

    def save(self, path: Path = CONFIG_PATH) -> None:
        data = asdict(self)
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        tmp_path = path.with_suffix(path.suffix + ".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, path)

    @classmethod
    def load(cls, path: Path = CONFIG_PATH) -> "AppConfig":
        if not path.exists():
            cfg = cls()
            cfg.save(path)
            return cfg
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("config root must be a JSON object")
            migrated = False
            # Migrate old Alt+R/Q/H defaults which conflict with NVIDIA Overlay on Windows
            if (
                raw.get("hotkey_toggle_sidebar") == "Alt+R"
                and raw.get("hotkey_scan_now") == "Alt+Q"
                and raw.get("hotkey_toggle_overlay") == "Alt+H"
            ):
                raw["hotkey_toggle_sidebar"] = "F7"
                raw["hotkey_scan_now"] = "F8"
                raw["hotkey_toggle_overlay"] = "F6"
                migrated = True

            slots_raw = raw.get("augment_slots")
            slots = (
                [SlotRect(**s) for s in slots_raw]
                if isinstance(slots_raw, list) and len(slots_raw) == 3
                else default_augment_slots()
            )
            slots4_raw = raw.get("augment_slots_4")
            slots_4 = (
                [SlotRect(**s) for s in slots4_raw]
                if isinstance(slots4_raw, list) and len(slots4_raw) == 4
                else default_augment_slots_4()
            )
            valid_keys = {f.name for f in cls.__dataclass_fields__.values()}
            kwargs = {
                k: v
                for k, v in raw.items()
                if k in valid_keys and k not in ("augment_slots", "augment_slots_4")
            }
            cfg = cls(augment_slots=slots, augment_slots_4=slots_4, **kwargs)
            if migrated:
                cfg.save(path)
            return cfg
        except Exception as exc:
            logger.warning("Failed to load config %s (%s); backing up and resetting to defaults", path, exc)
            try:
                bak_path = path.with_suffix(path.suffix + ".bak")
                shutil.copy2(path, bak_path)
            except Exception:
                pass
            cfg = cls()
            cfg.save(path)
            return cfg
