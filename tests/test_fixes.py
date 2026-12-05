from __future__ import annotations

import ctypes
import os
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import QApplication

from resg_helper.config import AppConfig, default_augment_slots
from resg_helper.hotkeys import GlobalHotkeyManager, _to_pynput_spec
from resg_helper.lol_detector import GameState, LolDetector, _find_process_pids, _parse_lockfile
from resg_helper.resg_api import ResgClient
from resg_helper.ui.main_window import MainWindow
from resg_helper.ui.theme import (
    _GetWindowLongPtrW,
    _HWND_TOPMOST,
    HEXTECH_QSS,
    get_logical_monitor_geom,
    get_screen_for_monitor,
)
from resg_helper.vision import AugmentRecognizer, OcrBox, WinRtOcrWorker, _similarity


def test_config_atomic_and_backup() -> None:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "config.json"
        cfg = AppConfig(monitor_index=2)
        cfg.save(p)
        assert p.exists()
        assert AppConfig.load(p).monitor_index == 2

        # Corrupted JSON should back up to .bak before resetting
        p.write_text("{broken json", encoding="utf-8")
        recovered = AppConfig.load(p)
        assert recovered.monitor_index == 1
        assert p.with_suffix(".json.bak").exists()
    print("[PASS] config atomic save & corrupted backup")


def test_hotkeys_spec_and_validation() -> None:
    assert _to_pynput_spec("Escape") == "<esc>"
    assert _to_pynput_spec("Return") == "<enter>"
    assert _to_pynput_spec("Meta+R") == "<cmd>+r"
    assert _to_pynput_spec("Ctrl+Tilde") == "<ctrl>+`"
    assert _to_pynput_spec("F7") == "<f7>"
    assert _to_pynput_spec("NonExistentKeyXYZ") == ""

    hk = GlobalHotkeyManager()
    assert hk.register("NonExistentKeyXYZ", lambda: None) is False
    assert hk.status_log["NonExistentKeyXYZ"] == "invalid"
    assert hk.register("F7", lambda: None) is True
    hk.unregister_all()
    print("[PASS] hotkey spec conversion & validation")


def test_win32_64bit_ctypes() -> None:
    # Must NOT raise OverflowError on >32-bit HWND value
    res = _GetWindowLongPtrW(wintypes.HWND(0x100000001), -20)
    assert isinstance(res, int)
    assert _HWND_TOPMOST.value is not None
    print("[PASS] 64-bit Win32 ctypes argtypes")


def test_ocr_matching_and_worker_cleanup() -> None:
    client = ResgClient()
    client.load_base_data()
    rec = AugmentRecognizer()
    rec.update_augments(client.augments)

    # 1. 2-char "属性" inside a long description sentence must NOT false-match
    assert _similarity("获得2个属性锻造器并提升生命值", "属性") < 0.62
    assert _similarity("属性", "属性") == 1.0

    # 2. Slight title OCR typo + description containing "属性" should still pick real title
    aid, sc = rec.match_lines_to_augment(
        ["命运之武哭", "获得额外属性和攻击力加成效果"],
        line_weights=[1.0, 0.92],
    )
    assert aid is not None and client.augments[aid].name == "命运之武器", f"Got {aid}: {client.augments.get(aid)}"

    # 3. Disambiguate "罪恶快感！" (3004) vs "罪恶快感" (1322)
    aid_bang, _ = rec.match_lines_to_augment(["罪恶快感！"])
    aid_plain, _ = rec.match_lines_to_augment(["罪恶快感"])
    assert aid_bang == 3004, f"Expected 3004 for 罪恶快感！, got {aid_bang}"
    assert aid_plain == 1322, f"Expected 1322 for 罪恶快感, got {aid_plain}"

    # 4. Out-of-order boxes within slot are sorted top-to-bottom
    slots = default_augment_slots()
    s0 = slots[0]
    boxes_norm = [
        (OcrBox("护手", 0, 0, 10, 10), s0.x + 0.05, s0.y + 0.35),
        (OcrBox("珠光", 0, 0, 10, 10), s0.x + 0.05, s0.y + 0.28),
    ]
    matches = rec._assign_boxes_to_slots(boxes_norm, slots, min_score=0.62)
    assert matches[0].augment_id is not None
    assert client.augments[matches[0].augment_id].name == "珠光护手"

    # 5. Per-PID temp dir exists and is cleaned up on close()
    w = WinRtOcrWorker()
    tmp_dir = w._tmp_dir
    assert str(os.getpid()) in tmp_dir.name and tmp_dir.exists()
    w.close()
    assert not tmp_dir.exists()

    rec.close()
    client.close()
    print("[PASS] OCR anti-false-positive, punctuation disambiguation & worker cleanup")


def test_lol_detector_helpers() -> None:
    # Fast process enumeration without PowerShell
    t0 = time.perf_counter()
    pids = _find_process_pids("DefinitelyNotARealExe12345.exe")
    dt_ms = (time.perf_counter() - t0) * 1000
    assert pids == [] and dt_ms < 200, f"Process scan took {dt_ms:.1f}ms"

    # Exact riotId priority prevents same-name #tag collision
    active = {"riotId": "Hero#2222", "riotIdGameName": "Hero", "summonerName": "Hero"}
    players = [
        {"riotId": "Hero#1111", "riotIdGameName": "Hero", "summonerName": "Other", "rawChampionName": "game_character_displayname_Ahri"},
        {"riotId": "Hero#2222", "riotIdGameName": "Hero", "summonerName": "Hero", "rawChampionName": "game_character_displayname_Yasuo"},
    ]
    matched = LolDetector._find_active_player(active, players)
    assert matched is not None and "Yasuo" in matched["rawChampionName"]

    # Lockfile parsing
    with tempfile.TemporaryDirectory() as td:
        lf = Path(td) / "lockfile"
        lf.write_text("LeagueClient:1234:54321:secret-token_1:https", encoding="utf-8")
        assert _parse_lockfile(lf) == (54321, "secret-token_1")
    print("[PASS] LoL detector process check, exact riotId match & lockfile parser")


def test_resg_client_and_ui_fixes() -> None:
    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(HEXTECH_QSS)

    client = ResgClient()
    ver = client.load_base_data()
    # Full URL icon path must produce safe local path without ':'
    lp = client.get_icon_local_path("https://cdn.resg.top/assets/game/item-icons/3031.png")
    assert lp is not None and ":" not in lp.relative_to(client.icon_cache).as_posix()

    detail = client.get_champion_detail(157)
    assert detail is not None

    cfg = AppConfig.load()
    mw = MainWindow(cfg)
    mw._on_base_loaded(ver)
    mw._on_champ_loaded(detail)

    # 1. Completer uses MatchContains on both comboboxes
    assert mw.combo_champ.completer().filterMode() == Qt.MatchContains
    assert mw.sidebar.combo_champ.completer().filterMode() == Qt.MatchContains

    # 2. Small-screen minimum heights fit 1080p@150% (720px logical height)
    assert mw.sidebar.minimumHeight() <= 600
    assert mw.minimumHeight() <= 600

    # 3. Stale out-of-order champ response is ignored (use cached champion 141 Kayn)
    mw._champ_req_seq = 10
    other = client.get_champion_detail(141)
    if other is not None:
        mw._on_champ_loaded(other, req_seq=5)  # stale!
        assert mw._current_detail.champion.id == 157

    # 4. picked_augments_changed updates showcase cards live
    top_combo = detail.augment_combos[0]
    p_id = top_combo.augment_ids[0]
    partner_id = top_combo.augment_ids[1]
    ev_partner = client.evaluate_augment(partner_id, detail)
    mw._update_showcase_cards([ev_partner, None, None], title="test")
    mw.sidebar.toggle_picked_augment(p_id)
    assert "搭「" in mw.showcase_cards[0].lbl_delta.text()

    # 5. Entering a new match clears picked augments even for same champion
    mw._on_game_state_updated(GameState(connected=True, in_game=False, phase="Lobby"))
    mw._on_game_state_updated(GameState(connected=True, in_game=True, phase="InProgress", game_mode="ARAM"))
    assert mw.sidebar.get_picked_augment_ids() == []

    # 6. Preview status bar uses configured hotkey instead of hardcoded Alt+H
    mw.preview_overlay_demo(count=3)
    assert cfg.hotkey_toggle_overlay in mw.statusBar().currentMessage()
    assert "Alt+H" not in mw.statusBar().currentMessage()

    # 7. Logical DPI screen geom helper returns valid rect
    lg = get_logical_monitor_geom(1)
    assert lg[2] > 0 and lg[3] > 0
    assert get_screen_for_monitor(1) is not None

    # 8. Performance benchmark for table refresh after O(1) synergy pre-indexing
    t0 = time.perf_counter()
    mw._refresh_champ_aug_table()
    t1 = time.perf_counter()
    mw.sidebar._refresh_tables()
    t2 = time.perf_counter()
    print(f"      Table refresh latency: main_champ_augs={(t1-t0)*1000:.1f}ms, sidebar={(t2-t1)*1000:.1f}ms")
    assert (t1 - t0) < 0.08, f"main_champ_augs too slow: {(t1-t0)*1000:.1f}ms"
    assert (t2 - t1) < 0.12, f"sidebar too slow: {(t2-t1)*1000:.1f}ms"

    mw._cleanup()
    client.close()
    print("[PASS] ResgClient & MainWindow/Sidebar UI linkages, DPI & perf")


if __name__ == "__main__":
    test_config_atomic_and_backup()
    test_hotkeys_spec_and_validation()
    test_win32_64bit_ctypes()
    test_ocr_matching_and_worker_cleanup()
    test_lol_detector_helpers()
    test_resg_client_and_ui_fixes()
    print("\nALL REGRESSION TESTS PASSED!")
