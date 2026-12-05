from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from typing import List, Optional, Tuple

from PySide6.QtGui import QGuiApplication, QScreen
from PySide6.QtWidgets import QWidget

logger = logging.getLogger("resg_helper.ui.theme")

_user32 = ctypes.windll.user32
_IS_64BIT = ctypes.sizeof(ctypes.c_void_p) == 8
_LONG_PTR = ctypes.c_ssize_t

if _IS_64BIT and hasattr(_user32, "GetWindowLongPtrW") and hasattr(_user32, "SetWindowLongPtrW"):
    _GetWindowLongPtrW = _user32.GetWindowLongPtrW
    _SetWindowLongPtrW = _user32.SetWindowLongPtrW
else:
    _GetWindowLongPtrW = _user32.GetWindowLongW
    _SetWindowLongPtrW = _user32.SetWindowLongW

_GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_GetWindowLongPtrW.restype = _LONG_PTR
_SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, _LONG_PTR]
_SetWindowLongPtrW.restype = _LONG_PTR

_SetWindowPos = _user32.SetWindowPos
_SetWindowPos.argtypes = [
    wintypes.HWND,
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
_SetWindowPos.restype = wintypes.BOOL

_HWND_TOPMOST = wintypes.HWND(-1)

GRADE_STYLES = {
    "S+": ("#FF8EFB", "#3A1447", "#FF6AE8"),
    "S": ("#FFD15C", "#3A2B0E", "#F0B83C"),
    "A": ("#FF6B6B", "#3B1519", "#E95353"),
    "B": ("#59C7FF", "#102B3D", "#3BB2F6"),
    "C": ("#7AD99E", "#133122", "#4EB97B"),
    "D": ("#9BA7B8", "#1E2530", "#6B7688"),
}

QUALITY_BORDER = {
    1: ("#9FB3C8", "rgba(159, 179, 200, 0.25)", "白银"),
    2: ("#E6B84C", "rgba(230, 184, 76, 0.28)", "黄金"),
    3: ("#D97BFF", "rgba(217, 123, 255, 0.32)", "棱彩"),
}


def grade_colors(grade: str) -> Tuple[str, str, str]:
    """Return (text_color, bg_color, border_color) for a grade badge."""
    return GRADE_STYLES.get(grade, GRADE_STYLES["B"])


def quality_style(quality: int) -> Tuple[str, str, str]:
    """Return (border_color, glow_bg, label) for augment quality."""
    return QUALITY_BORDER.get(quality, QUALITY_BORDER[1])


def ordered_screens() -> List[QScreen]:
    """Return screens ordered with primary screen first (matches mss 1-based monitor_index)."""
    screens = list(QGuiApplication.screens())
    primary = QGuiApplication.primaryScreen()
    if primary is not None and primary in screens:
        screens.remove(primary)
        screens.insert(0, primary)
    return screens


def get_screen_for_monitor(
    monitor_index: int = 1,
    phys_geom: Optional[Tuple[int, int, int, int]] = None,
) -> Optional[QScreen]:
    """
    Resolve an mss 1-based monitor_index (and optional physical pixel rect) to its
    corresponding Qt QScreen so overlays and sidebars use accurate logical DIP coordinates
    at any Windows DPI scaling (100% / 125% / 150% / 200%).
    """
    screens = ordered_screens()
    if not screens:
        return QGuiApplication.primaryScreen()

    if phys_geom is not None:
        p_left, p_top, p_w, p_h = phys_geom
        best_screen: Optional[QScreen] = None
        best_dist = 10**9
        for s in screens:
            g = s.geometry()
            dpr = float(s.devicePixelRatio() or 1.0)
            sw = int(round(g.width() * dpr))
            sh = int(round(g.height() * dpr))
            if abs(sw - p_w) <= 6 and abs(sh - p_h) <= 6:
                d_raw = abs(g.left() - p_left) + abs(g.top() - p_top)
                d_scaled = abs(int(round(g.left() * dpr)) - p_left) + abs(int(round(g.top() * dpr)) - p_top)
                dist = min(d_raw, d_scaled)
                if dist < best_dist:
                    best_dist = dist
                    best_screen = s
        if best_screen is not None:
            return best_screen

    idx = max(0, monitor_index - 1)
    if 0 <= idx < len(screens):
        return screens[idx]
    return screens[0]


def get_logical_monitor_geom(
    monitor_index: int = 1,
    phys_geom: Optional[Tuple[int, int, int, int]] = None,
) -> Tuple[int, int, int, int]:
    """Return (left, top, width, height) in Qt logical DIPs for the target monitor."""
    screen = get_screen_for_monitor(monitor_index=monitor_index, phys_geom=phys_geom)
    if screen is not None:
        geo = screen.geometry()
        return (geo.left(), geo.top(), geo.width(), geo.height())
    if phys_geom is not None:
        return phys_geom
    return (0, 0, 1920, 1080)


def make_window_click_through(widget: QWidget) -> None:
    """Apply Win32 WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE (64-bit safe)."""
    try:
        hwnd = wintypes.HWND(int(widget.winId()))
        GWL_EXSTYLE = -20
        WS_EX_LAYERED = 0x00080000
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_NOACTIVATE = 0x08000000
        WS_EX_TOOLWINDOW = 0x00000080
        style = int(_GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        _SetWindowLongPtrW(
            hwnd,
            GWL_EXSTYLE,
            style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
        )
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        SWP_FRAMECHANGED = 0x0020
        _SetWindowPos(
            hwnd,
            _HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception as exc:
        logger.warning("make_window_click_through failed: %s", exc)


def pin_window_topmost(widget: QWidget, no_activate: bool = False) -> None:
    """Force a floating Qt window to stay HWND_TOPMOST (above borderless games) without taskbar clutter."""
    try:
        hwnd = wintypes.HWND(int(widget.winId()))
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOACTIVATE = 0x08000000
        style = int(_GetWindowLongPtrW(hwnd, GWL_EXSTYLE))
        new_style = style | WS_EX_TOOLWINDOW
        if no_activate:
            new_style |= WS_EX_NOACTIVATE
        _SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new_style)

        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_SHOWWINDOW = 0x0040
        SWP_NOACTIVATE = 0x0010
        flags = SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW
        if no_activate:
            flags |= SWP_NOACTIVATE
        _SetWindowPos(hwnd, _HWND_TOPMOST, 0, 0, 0, 0, flags)
    except Exception as exc:
        logger.warning("pin_window_topmost failed: %s", exc)


HEXTECH_QSS = """
QWidget {
    background-color: #09111E;
    color: #E6EDF7;
    font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
    font-size: 13px;
}

QMainWindow, QDialog {
    background-color: #09111E;
}

QFrame#CardPanel {
    background-color: #0F1A2C;
    border: 1px solid #2A3C58;
    border-radius: 10px;
}

QFrame#HeroBanner {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #111F36, stop:0.6 #0E1B30, stop:1 #16243D);
    border: 1px solid #C89B3C;
    border-radius: 10px;
}

QLabel#TitleBrand {
    color: #F0E6D2;
    font-size: 18px;
    font-weight: 700;
    letter-spacing: 1px;
}

QLabel#SubtleText {
    color: #8EA2BF;
    font-size: 12px;
}

QPushButton {
    background-color: #16253C;
    color: #E6EDF7;
    border: 1px solid #354D70;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #1F3352;
    border-color: #C89B3C;
}

QPushButton:pressed {
    background-color: #122036;
}

QPushButton#GoldPrimaryBtn {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #C89B3C, stop:1 #8D6821);
    color: #09111E;
    border: 1px solid #F0D284;
    font-weight: 700;
    font-size: 14px;
    padding: 9px 18px;
}

QPushButton#GoldPrimaryBtn:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #DEB152, stop:1 #A47B2A);
}

QPushButton#GoldPrimaryBtn[running="false"] {
    background: #1C2B42;
    color: #CBD7E8;
    border: 1px solid #4A6388;
}

QPushButton#CyanActionBtn {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #15536E, stop:1 #0E374B);
    color: #DDF6FF;
    border: 1px solid #3BA7CE;
    font-weight: 700;
}

QPushButton#CyanActionBtn:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 #1C6C8F, stop:1 #134A63);
}

QLineEdit, QComboBox {
    background-color: #0C1626;
    color: #F0E6D2;
    border: 1px solid #304564;
    border-radius: 6px;
    padding: 6px 10px;
}

QLineEdit:focus, QComboBox:focus {
    border-color: #C89B3C;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #0E192B;
    color: #F0E6D2;
    border: 1px solid #C89B3C;
    selection-background-color: #213757;
}

QTabWidget::pane {
    border: 1px solid #263854;
    border-radius: 8px;
    background-color: #0D1727;
    top: -1px;
}

QTabBar::tab {
    background-color: #0F1A2C;
    color: #8FA4C2;
    padding: 8px 16px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    border: 1px solid #22324B;
    border-bottom: none;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #162640;
    color: #F0D284;
    border-color: #C89B3C;
}

QTableWidget {
    background-color: #0C1524;
    alternate-background-color: #101C30;
    gridline-color: #1D2C45;
    border: none;
    selection-background-color: #1D3557;
    selection-color: #FFF4D6;
}

QHeaderView::section {
    background-color: #111F36;
    color: #C8A65B;
    padding: 6px 8px;
    border: none;
    border-bottom: 1px solid #2B3F5E;
    font-weight: 700;
}

QScrollBar:vertical {
    background: #0A1220;
    width: 8px;
    margin: 0px;
}

QScrollBar::handle:vertical {
    background: #2C4163;
    border-radius: 4px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background: #C89B3C;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QCheckBox {
    spacing: 8px;
    color: #D7E2F0;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #4A6388;
    background: #0C1626;
}

QCheckBox::indicator:checked {
    background: #C89B3C;
    border-color: #F0D284;
}
"""
