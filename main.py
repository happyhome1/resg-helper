from __future__ import annotations

import ctypes
import sys
import traceback
from ctypes import wintypes

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from resg_helper.config import AppConfig
from resg_helper.hotkeys import GlobalHotkeyManager
from resg_helper.logging_setup import LOG_FILE, setup_logging
from resg_helper.ui.main_window import MainWindow
from resg_helper.ui.theme import HEXTECH_QSS

_ERROR_ALREADY_EXISTS = 183


def _acquire_single_instance_mutex(name: str = "Global\\RESG_Helper_SingleInstance_Mutex"):
    """Acquire a named Win32 mutex so double-launching doesn't spawn duplicate tray/hotkey instances."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    handle = kernel32.CreateMutexW(None, False, name)
    if handle and ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        return None
    return handle


def main() -> int:
    logger = setup_logging()

    def _excepthook(exc_type, exc_value, exc_tb) -> None:
        logger.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))
        if getattr(sys, "frozen", False):
            try:
                QMessageBox.critical(
                    None,
                    "RESG 海克斯大乱斗助手 - 运行异常",
                    f"程序发生未预期错误：\n{exc_value}\n\n详细日志已保存至：\n{LOG_FILE}",
                )
            except Exception:
                pass
        else:
            traceback.print_exception(exc_type, exc_value, exc_tb)

    sys.excepthook = _excepthook

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("RESG 海克斯大乱斗助手")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(HEXTECH_QSS)

    mutex_handle = _acquire_single_instance_mutex()
    if mutex_handle is None:
        QMessageBox.information(
            None,
            "RESG 海克斯大乱斗助手",
            "RESG 助手已在后台运行中（请查看右下角系统托盘图标或点击屏幕最右侧「◀ 出装栏」拉手）。",
        )
        return 0

    config = AppConfig.load()
    win = MainWindow(config)

    # Global Win32 hotkeys with automatic pynput fallback (works even if another app claimed a key)
    hotkeys = GlobalHotkeyManager()
    app.installNativeEventFilter(hotkeys)
    hotkeys.register(config.hotkey_toggle_sidebar, win.toggle_sidebar)
    hotkeys.register(config.hotkey_scan_now, lambda: win.trigger_scan(manual=True))
    hotkeys.register(config.hotkey_toggle_overlay, win.toggle_overlay_hide)

    def _on_quit() -> None:
        hotkeys.unregister_all()
        if mutex_handle:
            try:
                ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(mutex_handle))
            except Exception:
                pass

    app.aboutToQuit.connect(_on_quit)

    modes = "  ".join(f"{k}[{v}]" for k, v in hotkeys.status_log.items())
    logger.info("RESG Helper started; hotkeys=%s", hotkeys.status_log)
    if any(v == "failed" for v in hotkeys.status_log.values()):
        win.statusBar().showMessage(
            f"部分快捷键注册失败: {modes}  |  可直接点击屏幕最右侧「◀ 出装栏」拉手"
        )
    else:
        win.statusBar().showMessage(f"快捷键已就绪: {modes}  |  或直接点击屏幕最右侧「◀ 出装栏」拉手")

    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
