from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from resg_helper.config import AppConfig, default_augment_slots, default_augment_slots_4
from resg_helper.lol_detector import LolDetector
from resg_helper.resg_api import ResgClient
from resg_helper.vision import AugmentRecognizer


def _load_cn_font(size: int) -> ImageFont.FreeTypeFont:
    for p in [
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
    ]:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def make_synthetic_augment_screen(names: list[str], slots) -> np.ndarray:
    """Create a 1920x1080 dark Hextech mock screen with 3 or 4 augment cards."""
    w, h = 1920, 1080
    img = Image.new("RGB", (w, h), (10, 18, 34))
    draw = ImageDraw.Draw(img)
    title_font = _load_cn_font(32)
    desc_font = _load_cn_font(18)

    for name, slot in zip(names, slots):
        x1 = int(slot.x * w)
        y1 = int(slot.y * h)
        x2 = int((slot.x + slot.w) * w)
        y2 = int((slot.y + slot.h) * h)
        draw.rectangle([x1, y1, x2, y2], fill=(18, 30, 52), outline=(200, 155, 60), width=4)
        cx = (x1 + x2) // 2
        draw.ellipse([cx - 42, y1 + 38, cx + 42, y1 + 122], fill=(40, 75, 115), outline=(230, 184, 76), width=3)
        bbox = draw.textbbox((0, 0), name, font=title_font)
        tw = bbox[2] - bbox[0]
        draw.text((cx - tw // 2, y1 + 175), name, font=title_font, fill=(248, 240, 224))
        sub = "海克斯强化效果"
        sb = draw.textbbox((0, 0), sub, font=desc_font)
        draw.text((cx - (sb[2] - sb[0]) // 2, y1 + 240), sub, font=desc_font, fill=(160, 185, 215))

    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def run_tests() -> None:
    print("[1/5] Testing RESG API data sync, Yasuo detail & .ac.js augment combos...")
    client = ResgClient()
    ver = client.load_base_data()
    assert ver and len(client.champions) > 100 and len(client.augments) > 100

    yasuo = client.get_champion_by_name_or_alias("Yasuo")
    assert yasuo is not None and yasuo.id == 157
    detail = client.get_champion_detail(yasuo.id)
    assert detail is not None and len(detail.recommended_augments) > 50
    assert len(detail.augment_combos) > 100, f"Expected >100 augment combos, got {len(detail.augment_combos)}"
    assert len(detail.single_aug_builds) > 20, "Expected single-augment paired item builds"

    top_combo = detail.augment_combos[0]
    print(
        f"      OK: version={ver}, combos={len(detail.augment_combos)}, "
        f"top combo = {' + '.join(top_combo.augment_names)} "
        f"(wr={top_combo.win_rate*100:.1f}%, delta={top_combo.delta_wr*100:+.1f}%, "
        f"items={'+'.join(top_combo.builds[0].item_names[:3]) if top_combo.builds else 'N/A'})"
    )

    # Test picked-augment synergy evaluation
    picked_id = top_combo.augment_ids[0]
    partner_id = top_combo.augment_ids[1]
    ev_syn = client.evaluate_augment(partner_id, detail, picked_augment_ids=[picked_id])
    assert ev_syn is not None and ev_syn.synergy_hint, "Expected synergy_hint when picked augment pairs with candidate"
    print(f"      OK: Picked synergy hint -> {ev_syn.synergy_hint} | {ev_syn.paired_items_hint}")

    slots_3 = default_augment_slots()
    slots_4 = default_augment_slots_4()
    recognizer = AugmentRecognizer()
    recognizer.update_augments(client.augments)

    print("[2/5] Testing adaptive OCR on 3-card mock screen...")
    augs_3 = [
        detail.recommended_augments[0],
        detail.recommended_augments[15],
        detail.recommended_augments[45],
    ]
    img3 = make_synthetic_augment_screen([a.name for a in augs_3], slots_3)
    t0 = time.perf_counter()
    res3 = recognizer.recognize_adaptive(img3, slots_3, slots_4)
    t1 = time.perf_counter()
    print(f"      3-card layout={res3.layout_count}, latency={(t1-t0)*1000:.0f} ms")
    assert res3.layout_count == 3, f"Expected 3-card layout, got {res3.layout_count}"
    for i, (exp, m) in enumerate(zip(augs_3, res3.matches)):
        assert m.augment_id == exp.id, f"3-card slot {i+1}: expected {exp.name}, got {m.augment_id} ({m.raw_lines})"
    print("      OK: 3/3 cards auto-detected & matched with 100% accuracy!")

    print("[3/5] Testing adaptive OCR on 4-card mock screen...")
    augs_4 = [
        detail.recommended_augments[0],
        detail.recommended_augments[10],
        detail.recommended_augments[25],
        detail.recommended_augments[50],
    ]
    img4 = make_synthetic_augment_screen([a.name for a in augs_4], slots_4)
    t2 = time.perf_counter()
    res4 = recognizer.recognize_adaptive(img4, slots_3, slots_4)
    t3 = time.perf_counter()
    print(f"      4-card layout={res4.layout_count}, warm latency={(t3-t2)*1000:.0f} ms")
    assert res4.layout_count == 4, f"Expected 4-card layout, got {res4.layout_count}"
    for i, (exp, m) in enumerate(zip(augs_4, res4.matches)):
        print(f"      Slot {i+1}: target={exp.name} -> OCR={m.raw_lines} (score={m.score:.2f})")
        assert m.augment_id == exp.id, f"4-card slot {i+1}: expected {exp.name}, got {m.augment_id} ({m.raw_lines})"
    print("      OK: 4/4 cards auto-detected & matched with 100% accuracy!")
    recognizer.close()

    print("[4/5] Testing LoL safe detector polling...")
    det = LolDetector()
    st = det.poll()
    print(f"      OK: connected={st.connected}, phase={st.phase}")
    det.close()

    print("[5/5] Testing upgraded PySide6 UI widgets (always-visible builds, combos, 4-card overlay)...")
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication
    from resg_helper.hotkeys import GlobalHotkeyManager
    from resg_helper.ui.main_window import MainWindow
    from resg_helper.ui.overlay_window import AugmentOverlayWindow
    from resg_helper.ui.roi_calibrator import RoiCalibratorOverlay
    from resg_helper.ui.sidebar_window import QuickSidebarWindow, SidebarEdgeHandle
    from resg_helper.ui.theme import HEXTECH_QSS

    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(HEXTECH_QSS)

    # Verify hotkey manager (Win32 primary + pynput fallback if conflicted)
    hk = GlobalHotkeyManager()
    assert hk.register("F7", lambda: None)
    assert hk.register("F8", lambda: None)
    assert hk.register("F6", lambda: None)
    assert hk.register("Alt+R", lambda: None)
    print(f"      OK: Hotkey manager modes = {hk.status_log}")
    hk.unregister_all()

    cfg = AppConfig.load()
    assert cfg.hotkey_toggle_sidebar == "F7", f"Expected F7 default, got {cfg.hotkey_toggle_sidebar}"
    main_win = MainWindow(cfg)
    main_win._on_base_loaded(ver)
    main_win._on_champ_loaded(detail)
    assert main_win.tbl_combos.rowCount() > 0, "Main window combo tab should be populated"
    # Test edge handle click -> pulls out sidebar
    assert not main_win.sidebar.isVisible()
    main_win.edge_handle.clicked.emit()
    assert main_win.sidebar.isVisible(), "Edge handle click should open sidebar"
    assert main_win.edge_handle._expanded is True
    main_win.edge_handle.clicked.emit()
    assert not main_win.sidebar.isVisible(), "Second click should tuck sidebar away"
    main_win._cleanup()

    sidebar = QuickSidebarWindow()
    sidebar.set_icon_cache_dir(client.icon_cache)
    sidebar.set_base_data(ver, list(client.champions.values()), list(client.augments.values()))
    sidebar.set_champion_detail(detail)
    assert sidebar.build_card.isVisible() or not sidebar._build_collapsed
    assert "核心两件套" in sidebar.lbl_core_combos.text()
    assert sidebar.tbl_combos.rowCount() > 0
    sidebar.toggle_picked_augment(picked_id)
    assert sidebar.get_picked_augment_ids() == [picked_id]
    assert sidebar.lbl_synergy_build.text() != ""

    overlay = AugmentOverlayWindow()
    evals4 = [client.evaluate_augment(a.id, detail, picked_augment_ids=[picked_id]) for a in augs_4]
    overlay.display_results(evals4, slots_4, (0, 0, 1920, 1080), auto_hide=False)
    assert overlay.isVisible()
    assert sum(1 for c in overlay._cards if c.isVisible()) == 4, "All 4 overlay cards should be visible"
    overlay.hide_overlay()

    cal = RoiCalibratorOverlay(slots_3, slots_4, QRect(0, 0, 1920, 1080), initial_mode=4)
    assert len(cal._rects) == 4
    cal.close()

    client.close()
    print("      OK: All UI windows (3/4-card overlay, always-visible builds sidebar, combos) passed!")
    print("\nALL E2E TESTS PASSED!")


if __name__ == "__main__":
    run_tests()
