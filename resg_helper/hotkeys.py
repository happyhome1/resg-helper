from __future__ import annotations

import ctypes
import logging
from ctypes import wintypes
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QAbstractNativeEventFilter, QObject, Signal

logger = logging.getLogger("resg_helper.hotkeys")

user32 = ctypes.windll.user32
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.RegisterHotKey.restype = wintypes.BOOL
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_SPECIAL_VKS = {
    "SPACE": 0x20,
    "TAB": 0x09,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "HOME": 0x24,
    "END": 0x23,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "TILDE": 0xC0,
    "`": 0xC0,
}


def parse_hotkey(spec: str) -> Tuple[int, int]:
    """Parse hotkey string like 'F7', 'Alt+R', 'Ctrl+Shift+Q' -> (modifiers, vk)."""
    parts = [p.strip().upper() for p in spec.split("+") if p.strip()]
    mods = MOD_NOREPEAT
    vk = 0
    for p in parts:
        if p == "ALT":
            mods |= MOD_ALT
        elif p in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif p == "SHIFT":
            mods |= MOD_SHIFT
        elif p in ("WIN", "META", "SUPER"):
            mods |= MOD_WIN
        elif p.startswith("F") and p[1:].isdigit():
            fnum = int(p[1:])
            if 1 <= fnum <= 24:
                vk = 0x70 + (fnum - 1)
        elif p in _SPECIAL_VKS:
            vk = _SPECIAL_VKS[p]
        elif len(p) == 1 and p.isalnum():
            vk = ord(p)
    return mods, vk


_PYNPUT_ALIASES = {
    "alt": "<alt>",
    "ctrl": "<ctrl>",
    "control": "<ctrl>",
    "shift": "<shift>",
    "win": "<cmd>",
    "meta": "<cmd>",
    "super": "<cmd>",
    "cmd": "<cmd>",
    "space": "<space>",
    "tab": "<tab>",
    "esc": "<esc>",
    "escape": "<esc>",
    "enter": "<enter>",
    "return": "<enter>",
    "home": "<home>",
    "end": "<end>",
    "insert": "<insert>",
    "delete": "<delete>",
    "tilde": "`",
}


def _to_pynput_spec(spec: str) -> str:
    """Convert 'Alt+R' / 'F7' / 'Ctrl+Shift+R' into pynput GlobalHotKeys syntax."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    out = []
    for p in parts:
        if p in _PYNPUT_ALIASES:
            out.append(_PYNPUT_ALIASES[p])
        elif p.startswith("f") and p[1:].isdigit() and 1 <= int(p[1:]) <= 24:
            out.append(f"<{p}>")
        elif len(p) == 1:
            out.append(p)
        else:
            return ""
    return "+".join(out)


class _HotkeyDispatcher(QObject):
    """Thread-safe bridge from pynput background thread to Qt GUI thread."""

    triggered = Signal(int)


class GlobalHotkeyManager(QAbstractNativeEventFilter):
    """
    Reliable global hotkey manager:
      1. Registers via Win32 RegisterHotKey (fast, native, works over borderless games).
      2. If another app (e.g. NVIDIA Overlay) already claimed that hotkey (Error 1409),
         automatically falls back to a low-level pynput GlobalHotKeys hook bridged to the Qt main thread!
    """

    def __init__(self) -> None:
        super().__init__()
        self._callbacks: Dict[int, Callable[[], None]] = {}
        self._win32_ids: List[int] = []
        self._pynput_bindings: Dict[str, Callable[[], None]] = {}
        self._pynput_listener = None
        self._dispatcher = _HotkeyDispatcher()
        self._dispatcher.triggered.connect(self._on_dispatched)
        self._next_id = 1001
        self.status_log: Dict[str, str] = {}

    def _on_dispatched(self, hk_id: int) -> None:
        cb = self._callbacks.get(hk_id)
        if cb:
            cb()

    def register(self, spec: str, callback: Callable[[], None]) -> bool:
        mods, vk = parse_hotkey(spec)
        if vk == 0:
            self.status_log[spec] = "invalid"
            return False

        hk_id = self._next_id
        self._next_id += 1
        self._callbacks[hk_id] = callback

        ok = bool(user32.RegisterHotKey(None, hk_id, mods, vk))
        if ok:
            self._win32_ids.append(hk_id)
            self.status_log[spec] = "win32"
            return True

        # Fallback: queue for pynput low-level hook (works even on Error 1409 hotkey conflicts)
        pynput_key = _to_pynput_spec(spec)
        if pynput_key:
            prev_cb = self._pynput_bindings.get(pynput_key)
            self._pynput_bindings[pynput_key] = lambda i=hk_id: self._dispatcher.triggered.emit(i)
            if self._restart_pynput():
                self.status_log[spec] = "hook"
                return True
            # Roll back bad binding so existing fallback hotkeys keep working
            if prev_cb is None:
                self._pynput_bindings.pop(pynput_key, None)
            else:
                self._pynput_bindings[pynput_key] = prev_cb
            if self._pynput_bindings:
                self._restart_pynput()

        self._callbacks.pop(hk_id, None)
        self.status_log[spec] = "failed"
        return False

    def _restart_pynput(self) -> bool:
        if self._pynput_listener is not None:
            try:
                self._pynput_listener.stop()
            except Exception:
                pass
            self._pynput_listener = None

        if not self._pynput_bindings:
            return True
        try:
            from pynput import keyboard

            self._pynput_listener = keyboard.GlobalHotKeys(dict(self._pynput_bindings))
            self._pynput_listener.daemon = True
            self._pynput_listener.start()
            return True
        except Exception as exc:
            logger.warning("pynput fallback hotkey registration failed: %s", exc)
            self._pynput_listener = None
            return False

    def unregister_all(self) -> None:
        for hk_id in list(self._win32_ids):
            try:
                user32.UnregisterHotKey(None, hk_id)
            except Exception:
                pass
        self._win32_ids.clear()
        self._pynput_bindings.clear()
        if self._pynput_listener is not None:
            try:
                self._pynput_listener.stop()
            except Exception:
                pass
            self._pynput_listener = None
        self._callbacks.clear()

    def nativeEventFilter(self, event_type, message):
        if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    cb = self._callbacks.get(int(msg.wParam))
                    if cb:
                        cb()
                        return True, 0
            except Exception:
                pass
        return False, 0
