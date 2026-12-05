from __future__ import annotations

import logging
import threading
import time
import webbrowser
from typing import List, Optional, Tuple

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QPainter, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
    QSpinBox,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..config import AppConfig, SlotRect
from ..lol_detector import GameState, LolDetector
from ..resg_api import AugmentEval, ChampionDetail, ChampionInfo, ResgClient
from ..vision import AugmentRecognizer
from .overlay_window import AugmentOverlayWindow
from .roi_calibrator import RoiCalibratorOverlay
from .sidebar_window import QuickSidebarWindow, SidebarEdgeHandle
from .theme import (
    get_logical_monitor_geom,
    get_screen_for_monitor,
    grade_colors,
    ordered_screens,
    pin_window_topmost,
    quality_style,
)

logger = logging.getLogger("resg_helper.ui.main_window")


class ShowcaseAugmentCard(QFrame):
    """Hextech card widget inside the main dashboard (supports 3 or 4 cards)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._augment_id: Optional[int] = None
        self._icon_rel_path: str = ""
        self.setMinimumSize(145, 210)
        vl = QVBoxLayout(self)
        vl.setContentsMargins(10, 10, 10, 10)
        vl.setSpacing(5)

        self.lbl_quality = QLabel("强化符文")
        self.lbl_quality.setAlignment(Qt.AlignCenter)
        vl.addWidget(self.lbl_quality)

        self.lbl_icon = QLabel()
        self.lbl_icon.setFixedSize(44, 44)
        self.lbl_icon.setAlignment(Qt.AlignCenter)
        self.lbl_icon.setStyleSheet(
            "background: #0A1424; border: 1px solid #395074; border-radius: 8px;"
        )
        icon_wrap = QHBoxLayout()
        icon_wrap.addStretch(1)
        icon_wrap.addWidget(self.lbl_icon)
        icon_wrap.addStretch(1)
        vl.addLayout(icon_wrap)

        self.lbl_name = QLabel("等待数据...")
        self.lbl_name.setAlignment(Qt.AlignCenter)
        self.lbl_name.setWordWrap(True)
        self.lbl_name.setStyleSheet("color: #F3EAD8; font-size: 13px; font-weight: 800; background: transparent;")
        vl.addWidget(self.lbl_name)

        self.lbl_grade = QLabel("‹ -- ›")
        self.lbl_grade.setAlignment(Qt.AlignCenter)
        self.lbl_grade.setFont(QFont("Microsoft YaHei UI", 20, QFont.Black))
        vl.addWidget(self.lbl_grade)

        self.lbl_stats = QLabel("胜率 --  |  选取 --")
        self.lbl_stats.setAlignment(Qt.AlignCenter)
        self.lbl_stats.setStyleSheet("color: #A9BDD8; font-size: 11px; background: transparent;")
        vl.addWidget(self.lbl_stats)

        self.lbl_delta = QLabel("")
        self.lbl_delta.setAlignment(Qt.AlignCenter)
        self.lbl_delta.setWordWrap(True)
        self.lbl_delta.setStyleSheet("color: #6EF0A6; font-size: 11px; font-weight: 700; background: transparent;")
        vl.addWidget(self.lbl_delta)

    def set_card(self, ev: AugmentEval, icon_path: Optional[str] = None, highlight: bool = False) -> None:
        self._augment_id = ev.augment_id
        self._icon_rel_path = ev.icon_rel_path or ""
        g_fg, g_bg, g_border = grade_colors(ev.grade)
        q_border, _q_glow, q_label = quality_style(ev.quality)

        border = "#FFD15C" if highlight else q_border
        self.setStyleSheet(
            f"ShowcaseAugmentCard {{"
            f"  background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #15243D, stop:1 #0B1526);"
            f"  border: {'2px' if highlight else '1.5px'} solid {border};"
            f"  border-radius: 10px;"
            f"}}"
        )
        self.lbl_quality.setText(f"{q_label} · {ev.tier_label}")
        self.lbl_quality.setStyleSheet(
            f"background: {g_bg}; color: {g_fg}; border: 1px solid {g_border}; "
            f"border-radius: 4px; padding: 2px 5px; font-size: 10px; font-weight: 700;"
        )
        self.lbl_name.setText(ev.name)
        self.lbl_grade.setText(f"‹ {ev.grade} ›")
        self.lbl_grade.setStyleSheet(f"color: {g_fg}; background: transparent;")
        self.lbl_stats.setText(f"胜率 {ev.win_rate*100:.1f}% · 选 {ev.pick_rate*100:.1f}%")
        if ev.synergy_hint:
            self.lbl_delta.setText(f"🔗 {ev.synergy_hint}")
            self.lbl_delta.setStyleSheet("color: #F7D479; font-size: 10px; font-weight: 700; background: transparent;")
        elif ev.delta_wr is not None:
            sign = "+" if ev.delta_wr >= 0 else ""
            col = "#6EF0A6" if ev.delta_wr >= 0 else "#FF7D7D"
            self.lbl_delta.setText(f"英雄胜率提升 {sign}{ev.delta_wr*100:.1f}%")
            self.lbl_delta.setStyleSheet(f"color: {col}; font-size: 11px; font-weight: 700; background: transparent;")
        else:
            self.lbl_delta.setText(f"样本量 {ev.matches:,} 场")
            self.lbl_delta.setStyleSheet("color: #8EA2BF; font-size: 11px; background: transparent;")

        loaded = False
        if icon_path:
            pix = QPixmap(icon_path)
            if not pix.isNull():
                self.lbl_icon.setPixmap(pix.scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                loaded = True
        if not loaded:
            self.lbl_icon.clear()


class WorkerSignals(QObject):
    base_loaded = Signal(str)
    base_failed = Signal(str)
    champ_loaded = Signal(object, int)  # ChampionDetail, req_seq
    champ_failed = Signal(str, int)  # err_msg, req_seq
    game_state_updated = Signal(object)  # GameState
    scan_finished = Signal(list, list, tuple, bool)  # evals, active_slots, monitor_geom, manual
    icon_ready = Signal(str, str)  # rel_path, local_path


class MainWindow(QMainWindow):
    """RESG 海克斯大乱斗助手主控台."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self.config = config
        self.client = ResgClient()
        self.detector = LolDetector()
        self.recognizer = AugmentRecognizer()
        self.signals = WorkerSignals()

        self.sidebar = QuickSidebarWindow(
            opacity=config.sidebar_opacity,
            toggle_hotkey=config.hotkey_toggle_sidebar,
            scan_hotkey=config.hotkey_scan_now,
            monitor_index=config.monitor_index,
        )
        self.sidebar.set_icon_cache_dir(self.client.icon_cache)
        self.edge_handle = SidebarEdgeHandle(
            y_ratio=config.edge_handle_y_ratio,
            monitor_index=config.monitor_index,
        )
        self.overlay = AugmentOverlayWindow(
            opacity=config.overlay_opacity,
            auto_hide_seconds=config.overlay_auto_hide_seconds,
        )
        self._calibrator: Optional[RoiCalibratorOverlay] = None

        self._current_detail: Optional[ChampionDetail] = None
        self._last_game_state = GameState()
        self._was_in_game = False
        self._last_detected_champ_key: Optional[str] = None
        self._champ_req_seq = 0
        self._scan_busy = False
        self._lol_busy = False
        self._updating_champ_combo = False
        self._empty_scan_streak = 0
        self._closing = False
        self._preview_until: float = 0.0
        self._last_overlay_ids: Tuple[Optional[int], ...] = ()
        self._last_overlay_slots: List[SlotRect] = []
        self._last_overlay_geom: Optional[Tuple[int, int, int, int]] = None
        self._last_showcase_title: str = ""
        self._last_showcase_ids: List[Optional[int]] = []

        self.setWindowTitle("RESG | 海克斯大乱斗助手")
        self.setMinimumSize(860, 580)
        screen = get_screen_for_monitor(config.monitor_index)
        avail_h = screen.availableGeometry().height() if screen else 768
        self.resize(1020, min(720, max(580, avail_h - 48)))

        self._build_ui()
        self._setup_tray()
        self._connect_signals()
        self._start_timers()

        if self.config.edge_handle_enabled:
            self.edge_handle.show()

        self.reload_resg_data(force=False)

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        # ── Top Header Bar ──
        top_bar = QHBoxLayout()
        top_bar.setSpacing(10)

        brand = QLabel("RESG  |  海克斯大乱斗助手")
        brand.setObjectName("TitleBrand")
        top_bar.addWidget(brand)

        self.lbl_data_badge = QLabel("正在同步 RESG 数据...")
        self.lbl_data_badge.setStyleSheet(
            "background: #132238; color: #F0D284; border: 1px solid #3A5072; "
            "border-radius: 6px; padding: 3px 10px; font-size: 12px; font-weight: 700;"
        )
        top_bar.addWidget(self.lbl_data_badge)
        top_bar.addStretch(1)

        lbl_v = QLabel("版本:")
        lbl_v.setObjectName("SubtleText")
        top_bar.addWidget(lbl_v)

        self.combo_version = QComboBox()
        self.combo_version.setFixedWidth(100)
        self.combo_version.currentIndexChanged.connect(self._on_version_changed)
        top_bar.addWidget(self.combo_version)

        btn_refresh = QPushButton("刷新数据")
        btn_refresh.clicked.connect(lambda: self.reload_resg_data(force=True))
        top_bar.addWidget(btn_refresh)

        btn_web = QPushButton("打开 RESG 官网")
        btn_web.clicked.connect(lambda: webbrowser.open("https://www.resg.top/"))
        top_bar.addWidget(btn_web)

        root.addLayout(top_bar)

        # ── Hero Banner + 3/4-Card Showcase ──
        hero = QFrame()
        hero.setObjectName("HeroBanner")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(14, 14, 14, 14)
        hero_layout.setSpacing(14)

        left_col = QVBoxLayout()
        left_col.setSpacing(8)

        self.lbl_game_status = QLabel("● 正在监听英雄联盟客户端（LCU + 局内官方接口）")
        self.lbl_game_status.setStyleSheet("color: #7ED4FF; font-weight: 700; background: transparent;")
        left_col.addWidget(self.lbl_game_status)

        champ_info_row = QHBoxLayout()
        champ_info_row.setSpacing(10)

        self.lbl_champ_icon = QLabel()
        self.lbl_champ_icon.setFixedSize(56, 56)
        self.lbl_champ_icon.setAlignment(Qt.AlignCenter)
        self.lbl_champ_icon.setStyleSheet(
            "background: #0A1322; border: 2px solid #C89B3C; border-radius: 10px;"
        )
        champ_info_row.addWidget(self.lbl_champ_icon)

        champ_text_col = QVBoxLayout()
        champ_text_col.setSpacing(3)
        self.lbl_champ_name = QLabel("当前英雄：等待选人 / 手动选择")
        self.lbl_champ_name.setStyleSheet("color: #F6EFE2; font-size: 16px; font-weight: 800; background: transparent;")
        champ_text_col.addWidget(self.lbl_champ_name)

        self.lbl_champ_stats = QLabel("进入选人或对局后将自动切换专属海克斯评级、搭配与出装")
        self.lbl_champ_stats.setStyleSheet("color: #9BB0CD; font-size: 12px; background: transparent;")
        champ_text_col.addWidget(self.lbl_champ_stats)
        champ_info_row.addLayout(champ_text_col, 1)
        left_col.addLayout(champ_info_row)

        manual_row = QHBoxLayout()
        manual_row.setSpacing(6)
        lbl_m = QLabel("手动切换英雄:")
        lbl_m.setStyleSheet("color: #8EA2BF; background: transparent;")
        manual_row.addWidget(lbl_m)
        self.combo_champ = QComboBox()
        self.combo_champ.setEditable(True)
        self.combo_champ.setInsertPolicy(QComboBox.NoInsert)
        if self.combo_champ.completer():
            self.combo_champ.completer().setFilterMode(Qt.MatchContains)
            self.combo_champ.completer().setCaseSensitivity(Qt.CaseInsensitive)
        self.combo_champ.currentIndexChanged.connect(self._on_main_champ_changed)
        manual_row.addWidget(self.combo_champ, 1)
        left_col.addLayout(manual_row)

        left_col.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_toggle_running = QPushButton("工具运行中 · 自动识别3/4卡")
        self.btn_toggle_running.setObjectName("GoldPrimaryBtn")
        self.btn_toggle_running.setProperty("running", "true" if self.config.auto_scan_enabled else "false")
        self.btn_toggle_running.clicked.connect(self._toggle_auto_scan)
        btn_row.addWidget(self.btn_toggle_running, 2)

        btn_scan_now = QPushButton(f"立即识别 ({self.config.hotkey_scan_now})")
        btn_scan_now.setObjectName("CyanActionBtn")
        btn_scan_now.clicked.connect(lambda: self.trigger_scan(manual=True))
        btn_row.addWidget(btn_scan_now, 1)
        left_col.addLayout(btn_row)

        btn_row2 = QHBoxLayout()
        btn_row2.setSpacing(6)
        btn_sidebar = QPushButton(f"拉出侧栏 ({self.config.hotkey_toggle_sidebar})")
        btn_sidebar.clicked.connect(self.toggle_sidebar)
        btn_row2.addWidget(btn_sidebar)

        btn_cal = QPushButton("校准 3/4 卡区域")
        btn_cal.clicked.connect(self.open_roi_calibrator)
        btn_row2.addWidget(btn_cal)

        btn_preview3 = QPushButton("预览3卡")
        btn_preview3.clicked.connect(lambda: self.preview_overlay_demo(count=3))
        btn_row2.addWidget(btn_preview3)

        btn_preview4 = QPushButton("预览4卡")
        btn_preview4.clicked.connect(lambda: self.preview_overlay_demo(count=4))
        btn_row2.addWidget(btn_preview4)
        left_col.addLayout(btn_row2)

        hero_layout.addLayout(left_col, 4)

        # Right column: 3 or 4 Showcase Augment Cards
        right_col = QVBoxLayout()
        right_col.setSpacing(6)
        self.lbl_showcase_title = QLabel("海克斯强度评级预览（自动适配 3卡 / 4卡 回合）")
        self.lbl_showcase_title.setAlignment(Qt.AlignCenter)
        self.lbl_showcase_title.setStyleSheet("color: #F0D284; font-weight: 700; font-size: 13px; background: transparent;")
        right_col.addWidget(self.lbl_showcase_title)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(8)
        self.showcase_cards = [ShowcaseAugmentCard() for _ in range(4)]
        for idx, c in enumerate(self.showcase_cards):
            cards_row.addWidget(c)
            if idx == 3:
                c.hide()
        right_col.addLayout(cards_row)
        hero_layout.addLayout(right_col, 6)

        root.addWidget(hero)

        # ── Lower Tabs ──
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # Tab 1: Champion Augments
        t1 = QWidget()
        t1_l = QVBoxLayout(t1)
        t1_l.setContentsMargins(10, 10, 10, 10)
        t1_bar = QHBoxLayout()
        self.edit_champ_aug_search = QLineEdit()
        self.edit_champ_aug_search.setPlaceholderText("筛选当前英雄海克斯（名称或效果关键词）...")
        self.edit_champ_aug_search.textChanged.connect(self._refresh_champ_aug_table)
        t1_bar.addWidget(self.edit_champ_aug_search, 1)
        self.combo_champ_aug_q = QComboBox()
        self.combo_champ_aug_q.addItem("全部品质", 0)
        self.combo_champ_aug_q.addItem("棱彩", 3)
        self.combo_champ_aug_q.addItem("黄金", 2)
        self.combo_champ_aug_q.addItem("白银", 1)
        self.combo_champ_aug_q.currentIndexChanged.connect(self._refresh_champ_aug_table)
        t1_bar.addWidget(self.combo_champ_aug_q)
        t1_l.addLayout(t1_bar)

        self.tbl_champ_augs = self._create_table(["海克斯名称", "品质", "评级", "胜率", "胜率提升", "选取率", "绝配拍档", "效果说明"])
        t1_l.addWidget(self.tbl_champ_augs)
        self.tabs.addTab(t1, "当前英雄专属海克斯")

        # Tab 2: Augment Combos (.ac.js)
        t_combo = QWidget()
        tc_l = QVBoxLayout(t_combo)
        tc_l.setContentsMargins(10, 10, 10, 10)
        self.edit_combo_search = QLineEdit()
        self.edit_combo_search.setPlaceholderText("搜索海克斯双卡黄金搭配（如：珠光、针插垫、弹跳蜜蜂）...")
        self.edit_combo_search.textChanged.connect(self._refresh_combos_table)
        tc_l.addWidget(self.edit_combo_search)
        self.tbl_combos = self._create_table(["海克斯黄金组合", "组合胜率", "胜率提升", "样本场次", "推荐配套三件套出装"])
        tc_l.addWidget(self.tbl_combos)
        self.tabs.addTab(t_combo, "海克斯搭配 (Combo)")

        # Tab 3: Champion Builds
        t2 = QWidget()
        t2_l = QVBoxLayout(t2)
        t2_l.setContentsMargins(10, 10, 10, 10)
        self.lbl_builds_summary = QLabel("请先选择或等待自动识别英雄...")
        self.lbl_builds_summary.setWordWrap(True)
        self.lbl_builds_summary.setStyleSheet("color: #DDE7F5; font-size: 13px; line-height: 1.5;")
        t2_l.addWidget(self.lbl_builds_summary)
        self.tbl_items = self._create_table(["核心装备", "胜率", "登场率", "样本场次"])
        t2_l.addWidget(self.tbl_items)
        self.tabs.addTab(t2, "推荐出装与技能")

        # Tab 4: All Global Augments
        t3 = QWidget()
        t3_l = QVBoxLayout(t3)
        t3_l.setContentsMargins(10, 10, 10, 10)
        self.edit_all_aug_search = QLineEdit()
        self.edit_all_aug_search.setPlaceholderText("搜索 RESG 全部海克斯强化符文...")
        self.edit_all_aug_search.textChanged.connect(self._refresh_all_augs_table)
        t3_l.addWidget(self.edit_all_aug_search)
        self.tbl_all_augs = self._create_table(["海克斯名称", "品质", "全局梯队", "胜率", "选取率", "样本场次", "效果说明"])
        t3_l.addWidget(self.tbl_all_augs)
        self.tabs.addTab(t3, "全英雄海克斯数据")

        # Tab 5: Settings & Guide
        t4 = QWidget()
        t4_l = QVBoxLayout(t4)
        t4_l.setContentsMargins(16, 14, 16, 14)
        t4_l.setSpacing(10)

        self.chk_edge_handle = QCheckBox("在屏幕最右侧常驻「◀ 出装栏」小拉手（鼠标点击或向左轻拉即可展开侧边栏）")
        self.chk_edge_handle.setChecked(self.config.edge_handle_enabled)
        self.chk_edge_handle.toggled.connect(self._on_settings_changed)
        t4_l.addWidget(self.chk_edge_handle)

        self.chk_auto_scan = QCheckBox("开启局内自动识别（自动兼容 3张 / 4张 海克斯卡牌，弹出透明评级与搭配浮层）")
        self.chk_auto_scan.setChecked(self.config.auto_scan_enabled)
        self.chk_auto_scan.toggled.connect(self._on_settings_changed)
        t4_l.addWidget(self.chk_auto_scan)

        self.chk_lol_detect = QCheckBox("开启英雄联盟客户端与局内英雄自动检测（使用官方 LCU 与 Live Client Data 本地接口，零注入防封号）")
        self.chk_lol_detect.setChecked(self.config.lol_detect_enabled)
        self.chk_lol_detect.toggled.connect(self._on_settings_changed)
        t4_l.addWidget(self.chk_lol_detect)

        row_interval = QHBoxLayout()
        row_interval.addWidget(QLabel("自动识别轮询间隔 (毫秒):"))
        self.spin_interval = QSpinBox()
        self.spin_interval.setRange(600, 5000)
        self.spin_interval.setSingleStep(200)
        self.spin_interval.setValue(self.config.scan_interval_ms)
        self.spin_interval.valueChanged.connect(self._on_settings_changed)
        row_interval.addWidget(self.spin_interval)

        row_interval.addSpacing(20)
        row_interval.addWidget(QLabel("浮层自动隐藏时间 (秒):"))
        self.spin_hide = QSpinBox()
        self.spin_hide.setRange(4, 30)
        self.spin_hide.setValue(self.config.overlay_auto_hide_seconds)
        self.spin_hide.valueChanged.connect(self._on_settings_changed)
        row_interval.addWidget(self.spin_hide)

        row_interval.addSpacing(20)
        row_interval.addWidget(QLabel("游戏显示器:"))
        self.combo_monitor = QComboBox()
        screens = ordered_screens()
        for idx, scr in enumerate(screens, start=1):
            g = scr.geometry()
            dpr = scr.devicePixelRatio() or 1.0
            pw, ph = int(round(g.width() * dpr)), int(round(g.height() * dpr))
            tag = "主屏" if idx == 1 else f"副屏 {idx}"
            self.combo_monitor.addItem(f"{tag} ({pw}×{ph}, {int(round(dpr * 100))}%)", idx)
        if self.combo_monitor.count() == 0:
            self.combo_monitor.addItem("主屏 (1)", 1)
        m_idx = self.combo_monitor.findData(self.config.monitor_index)
        self.combo_monitor.setCurrentIndex(m_idx if m_idx >= 0 else 0)
        self.combo_monitor.currentIndexChanged.connect(self._on_settings_changed)
        row_interval.addWidget(self.combo_monitor)

        row_interval.addStretch(1)
        t4_l.addLayout(row_interval)

        hk_s = self.config.hotkey_toggle_sidebar
        hk_q = self.config.hotkey_scan_now
        hk_h = self.config.hotkey_toggle_overlay
        guide = QLabel(
            "<b>使用说明 & 新特性：</b><br>"
            "1. <b>3卡 / 4卡自动识别</b>：采用单遍宽幅坐标 OCR，无论当前回合弹出 3 张还是 4 张海克斯卡牌，都会自动判定卡位数量并精准悬浮对应数量的评级卡。<br>"
            f"2. <b>侧边栏直显出装 + 右侧小拉手</b>：点击屏幕最右侧的金色<b>「◀ 出装栏」</b>拉手，或按 <b>{hk_s}</b>，即可随时展开/收起置顶侧边栏；顶部直接展示核心装备图标+名称、两件套、出门装、鞋子与加点；双击已选海克斯自动高亮<b>黄金搭配与专属配装</b>。<br>"
            f"3. <b>全局快捷键</b>（已避开 NVIDIA 快捷键冲突，并内置底层 Hook 自动回退）：<b>{hk_s}</b> 侧边栏  |  <b>{hk_q}</b> 立即识别  |  <b>{hk_h}</b> 隐藏浮层。<br>"
            "4. <b>防封号安全</b>：仅通过 Windows 截屏 + 原生中文 OCR 识别画面，并通过拳头官方本地只读接口同步英雄，绝不读内存或注入进程。游戏视频请设为<b>「无边框」</b>模式。"
        )
        guide.setWordWrap(True)
        guide.setStyleSheet(
            "background: #0D192B; border: 1px solid #263B5A; border-radius: 8px; padding: 12px; color: #C9D8EC;"
        )
        t4_l.addWidget(guide)
        t4_l.addStretch(1)
        self.tabs.addTab(t4, "设置与使用说明")

        self.statusBar().showMessage(
            f"就绪 | 右侧边缘「◀ 出装栏」或按 {hk_s} 拉出侧边栏  |  {hk_q} 立即识别  |  {hk_h} 隐藏浮层"
        )

    def _create_table(self, headers: List[str]) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.verticalHeader().setVisible(False)
        tbl.setAlternatingRowColors(True)
        tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        tbl.setSelectionBehavior(QTableWidget.SelectRows)
        hdr = tbl.horizontalHeader()
        for idx in range(len(headers)):
            mode = QHeaderView.Stretch if idx in (0, len(headers) - 1) else QHeaderView.ResizeToContents
            hdr.setSectionResizeMode(idx, mode)
        return tbl

    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(self)
        pix = QPixmap(32, 32)
        pix.fill(QColor("#09111E"))
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(QColor("#C89B3C"))
        p.setPen(QPen(QColor("#F7DF9C"), 2))
        p.drawPolygon(QPolygon([QPoint(16, 3), QPoint(29, 16), QPoint(16, 29), QPoint(3, 16)]))
        p.end()
        icon = QIcon(pix)
        self.setWindowIcon(icon)
        self.tray.setIcon(icon)
        self.tray.setToolTip("RESG 海克斯大乱斗助手")

        menu = QMenu()
        act_show = QAction("打开主界面", self)
        act_show.triggered.connect(self._restore_from_tray)
        act_side = QAction(f"呼出侧边栏 ({self.config.hotkey_toggle_sidebar})", self)
        act_side.triggered.connect(self.toggle_sidebar)
        act_scan = QAction(f"立即识别 ({self.config.hotkey_scan_now})", self)
        act_scan.triggered.connect(lambda: self.trigger_scan(manual=True))
        act_quit = QAction("退出助手", self)
        act_quit.triggered.connect(self._quit_app)
        menu.addAction(act_show)
        menu.addAction(act_side)
        menu.addAction(act_scan)
        menu.addSeparator()
        menu.addAction(act_quit)

        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self._restore_from_tray()
            if reason == QSystemTrayIcon.DoubleClick
            else None
        )
        self.tray.show()

    def _connect_signals(self) -> None:
        self.signals.base_loaded.connect(self._on_base_loaded)
        self.signals.base_failed.connect(self._on_base_failed)
        self.signals.champ_loaded.connect(self._on_champ_loaded)
        self.signals.champ_failed.connect(self._on_champ_failed)
        self.signals.game_state_updated.connect(self._on_game_state_updated)
        self.signals.scan_finished.connect(self._on_scan_finished)
        self.signals.icon_ready.connect(self._on_icon_ready)

        self.sidebar.champion_selected.connect(self.select_champion)
        self.sidebar.scan_requested.connect(lambda: self.trigger_scan(manual=True))
        self.sidebar.visibility_changed.connect(self._on_sidebar_visibility_changed)
        self.sidebar.picked_augments_changed.connect(self._on_picked_augments_changed)
        self.sidebar.position_changed.connect(self._on_sidebar_moved)
        self.edge_handle.clicked.connect(self.toggle_sidebar)
        self.edge_handle.y_ratio_changed.connect(self._on_edge_handle_moved)

    def _start_timers(self) -> None:
        self._lol_timer = QTimer(self)
        self._lol_timer.timeout.connect(self._poll_lol_async)
        self._lol_timer.start(self.config.lol_poll_interval_ms)

        self._scan_timer = QTimer(self)
        self._scan_timer.timeout.connect(self._auto_scan_tick)
        self._scan_timer.start(self.config.scan_interval_ms)

    # ── RESG Data Sync ──
    def reload_resg_data(self, force: bool = False) -> None:
        self.lbl_data_badge.setText("正在同步 RESG 数据...")
        preferred = self.config.version

        def work():
            try:
                ver = self.client.load_base_data(preferred_version=preferred, force=force)
                self.recognizer.update_augments(self.client.augments)
                self.signals.base_loaded.emit(ver)
            except Exception as exc:
                self.signals.base_failed.emit(str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _on_base_loaded(self, ver: str) -> None:
        self.lbl_data_badge.setText(
            f"RESG v{ver}  ·  {len(self.client.champions)} 英雄 / {len(self.client.augments)} 海克斯"
        )
        self.combo_version.blockSignals(True)
        self.combo_version.clear()
        for v in self.client.versions:
            self.combo_version.addItem(v["version"], v["version"])
        idx = self.combo_version.findData(ver)
        if idx >= 0:
            self.combo_version.setCurrentIndex(idx)
        self.combo_version.blockSignals(False)

        champs = sorted(self.client.champions.values(), key=lambda c: c.win_rate, reverse=True)
        augs = list(self.client.augments.values())

        self._updating_champ_combo = True
        self.combo_champ.clear()
        for c in champs:
            self.combo_champ.addItem(f"{c.display_name} ({c.alias})  [{c.tier}]", c.id)
        self._updating_champ_combo = False

        self.sidebar.set_base_data(ver, champs, augs)
        self._refresh_main_tables()

        if self._current_detail is None and champs:
            self.select_champion(champs[0].id)

    def _on_base_failed(self, err: str) -> None:
        self.lbl_data_badge.setText("RESG 数据同步失败（请检查网络）")
        self.statusBar().showMessage(f"数据加载错误: {err}")

    def _on_version_changed(self, idx: int) -> None:
        ver = self.combo_version.itemData(idx)
        if isinstance(ver, str) and ver != self.client.active_version:
            self.config.version = ver
            self.config.save()
            self.reload_resg_data(force=False)

    def select_champion(self, champion_id: int) -> None:
        if self._closing or champion_id not in self.client.champions:
            return
        self._champ_req_seq += 1
        req_seq = self._champ_req_seq
        champ_display = self.client.champions[champion_id].display_name
        self.statusBar().showMessage(f"正在加载 {champ_display} 专属海克斯、搭配与出装...")

        def work():
            try:
                detail = self.client.get_champion_detail(champion_id)
                if self._closing:
                    return
                if detail:
                    self.signals.champ_loaded.emit(detail, req_seq)
                    paths = (
                        [detail.champion.icon_rel_path]
                        + [a.icon_rel_path for a in detail.recommended_augments[:4]]
                        + [it.icon_rel_path for it in detail.top_items[:6]]
                    )
                    for rel in paths:
                        if self._closing:
                            return
                        lp = self.client.get_icon_path(rel)
                        if lp and not self._closing:
                            self.signals.icon_ready.emit(rel, str(lp))
                else:
                    self.signals.champ_failed.emit(f"未找到 {champ_display} 的详细数据", req_seq)
            except Exception as exc:
                logger.warning("Failed to load champion %s: %s", champion_id, exc)
                if not self._closing:
                    self.signals.champ_failed.emit(f"加载 {champ_display} 失败: {exc}", req_seq)

        threading.Thread(target=work, daemon=True).start()

    def _on_main_champ_changed(self, idx: int) -> None:
        if self._updating_champ_combo or idx < 0:
            return
        cid = self.combo_champ.itemData(idx)
        if isinstance(cid, int):
            self.select_champion(cid)

    def _on_champ_failed(self, err: str, req_seq: int) -> None:
        if req_seq != self._champ_req_seq:
            return
        self.statusBar().showMessage(err)

    def _on_champ_loaded(self, detail: ChampionDetail, req_seq: Optional[int] = None) -> None:
        # Discard stale out-of-order responses when user switched champions rapidly
        if req_seq is not None and req_seq != self._champ_req_seq:
            return
        self._current_detail = detail
        c = detail.champion

        self._updating_champ_combo = True
        idx = self.combo_champ.findData(c.id)
        if idx >= 0:
            self.combo_champ.setCurrentIndex(idx)
        self._updating_champ_combo = False

        # Immediately show cached champion icon or clear previous champion's icon
        lp = self.client.get_icon_local_path(c.icon_rel_path)
        if lp is not None and lp.exists():
            pix = QPixmap(str(lp))
            if not pix.isNull():
                self.lbl_champ_icon.setPixmap(pix.scaled(52, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            else:
                self.lbl_champ_icon.clear()
        else:
            self.lbl_champ_icon.clear()

        self.lbl_champ_name.setText(f"{c.display_name}  [{c.tier}]")
        self.lbl_champ_stats.setText(
            f"胜率 {c.win_rate*100:.1f}%  ·  {len(detail.recommended_augments)} 专属海克斯  ·  {len(detail.augment_combos)} 组海克斯搭配"
        )
        self.sidebar.set_champion_detail(detail)
        self._refresh_champ_aug_table()
        self._refresh_combos_table()
        self._refresh_builds_tab()

        top3: List[AugmentEval] = []
        picked = self.sidebar.get_picked_augment_ids()
        for a in detail.recommended_augments[:3]:
            ev = self.client.evaluate_augment(a.id, detail, picked_augment_ids=picked)
            if ev:
                top3.append(ev)
        self._update_showcase_cards(top3, title=f"{c.title or c.name} · RESG 最强海克斯推荐 Top 3")
        self.statusBar().showMessage(f"已加载 {c.display_name} 专属海克斯、搭配与出装数据")

    def _fetch_icons_async(self, rel_paths: List[str]) -> None:
        missing = []
        for rel in rel_paths:
            if not rel:
                continue
            lp = self.client.get_icon_local_path(rel)
            if lp is not None and not lp.exists():
                missing.append(rel)
        if not missing or self._closing:
            return

        def work():
            for rel in missing:
                if self._closing:
                    return
                lp = self.client.get_icon_path(rel)
                if lp and not self._closing:
                    self.signals.icon_ready.emit(rel, str(lp))

        threading.Thread(target=work, daemon=True).start()

    def _on_icon_ready(self, rel_path: str, local_path: str) -> None:
        if self._closing:
            return
        if self._current_detail and self._current_detail.champion.icon_rel_path == rel_path:
            pix = QPixmap(local_path)
            if not pix.isNull():
                self.lbl_champ_icon.setPixmap(pix.scaled(52, 52, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        for card in self.showcase_cards:
            if card._icon_rel_path == rel_path:
                pix = QPixmap(local_path)
                if not pix.isNull():
                    card.lbl_icon.setPixmap(
                        pix.scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                    )
        if self._current_detail and "item-icons" in rel_path:
            self.sidebar.refresh_item_icons()

    def _update_showcase_cards(self, evals: List[Optional[AugmentEval]], title: str) -> None:
        self._last_showcase_title = title
        self._last_showcase_ids = [ev.augment_id if ev is not None else None for ev in evals]
        self.lbl_showcase_title.setText(title)
        count = 4 if len(evals) >= 4 else 3

        best_i = -1
        best_score = -999.0
        for i, ev in enumerate(evals[:count]):
            if ev is None:
                continue
            sc = ev.delta_wr if ev.delta_wr is not None else (ev.win_rate - 0.5)
            if sc > best_score:
                best_score = sc
                best_i = i

        missing_icons: List[str] = []
        for i in range(4):
            card = self.showcase_cards[i]
            if i >= count:
                card.hide()
                continue
            card.show()
            ev = evals[i] if i < len(evals) else None
            if ev is not None:
                lp = self.client.get_icon_local_path(ev.icon_rel_path)
                has_local = lp is not None and lp.exists()
                if not has_local and ev.icon_rel_path:
                    missing_icons.append(ev.icon_rel_path)
                card.set_card(
                    ev,
                    icon_path=str(lp) if has_local else None,
                    highlight=(i == best_i),
                )
        if missing_icons:
            self._fetch_icons_async(missing_icons)

    def _on_picked_augments_changed(self, picked_ids: List[int]) -> None:
        """Re-evaluate showcase cards and any visible overlay when user toggles picked augments."""
        if self._last_showcase_ids:
            re_evals = [
                self.client.evaluate_augment(
                    aid,
                    champion_detail=self._current_detail,
                    picked_augment_ids=picked_ids,
                )
                if aid is not None
                else None
                for aid in self._last_showcase_ids
            ]
            self._update_showcase_cards(re_evals, title=self._last_showcase_title)

        if self.overlay.isVisible() and self._last_overlay_ids and self._last_overlay_slots and self._last_overlay_geom:
            ov_evals = [
                self.client.evaluate_augment(
                    aid,
                    champion_detail=self._current_detail,
                    picked_augment_ids=picked_ids,
                )
                if aid is not None
                else None
                for aid in self._last_overlay_ids
            ]
            self.overlay.display_results(ov_evals, self._last_overlay_slots, self._last_overlay_geom, auto_hide=True)

    def _refresh_main_tables(self) -> None:
        self._refresh_champ_aug_table()
        self._refresh_combos_table()
        self._refresh_all_augs_table()

    def _refresh_champ_aug_table(self) -> None:
        q1 = self.edit_champ_aug_search.text().strip().lower()
        qf = int(self.combo_champ_aug_q.currentData() or 0)
        rows1 = []
        if self._current_detail:
            for a in self._current_detail.recommended_augments:
                if qf and a.quality != qf:
                    continue
                if q1 and q1 not in a.name.lower() and q1 not in a.description.lower():
                    continue
                rows1.append(a)

        self.tbl_champ_augs.setUpdatesEnabled(False)
        try:
            self.tbl_champ_augs.setRowCount(len(rows1))
            for r, a in enumerate(rows1):
                g_fg, _, _ = grade_colors(a.grade)
                q_col, _, q_lab = quality_style(a.quality)
                sign = "+" if a.delta_wr >= 0 else ""

                partner_txt = "--"
                if self._current_detail:
                    syns = self._current_detail.get_synergies_for(a.id, limit=1)
                    if syns:
                        c0 = syns[0]
                        pn = next((n for aid, n in zip(c0.augment_ids, c0.augment_names) if aid != a.id), "")
                        if pn:
                            partner_txt = f"{pn} ({c0.win_rate*100:.1f}%)"

                vals = [
                    QTableWidgetItem(a.name),
                    QTableWidgetItem(q_lab),
                    QTableWidgetItem(a.grade),
                    QTableWidgetItem(f"{a.win_rate*100:.1f}%"),
                    QTableWidgetItem(f"{sign}{a.delta_wr*100:.1f}%"),
                    QTableWidgetItem(f"{a.pick_rate*100:.1f}%"),
                    QTableWidgetItem(partner_txt),
                    QTableWidgetItem(a.description.replace("\n", " ")),
                ]
                vals[1].setForeground(QColor(q_col))
                vals[2].setForeground(QColor(g_fg))
                vals[4].setForeground(QColor("#6EF0A6" if a.delta_wr >= 0 else "#FF7D7D"))
                vals[6].setForeground(QColor("#F0D284"))
                for c_idx, it in enumerate(vals):
                    if c_idx in (1, 2, 3, 4, 5):
                        it.setTextAlignment(Qt.AlignCenter)
                    self.tbl_champ_augs.setItem(r, c_idx, it)
        finally:
            self.tbl_champ_augs.setUpdatesEnabled(True)

    def _refresh_combos_table(self) -> None:
        qc = self.edit_combo_search.text().strip().lower()
        combos_rows = []
        if self._current_detail:
            for combo in self._current_detail.augment_combos:
                label = " + ".join(combo.augment_names)
                if qc and qc not in label.lower():
                    continue
                combos_rows.append(combo)
        combos_rows = combos_rows[:150]
        self.tbl_combos.setUpdatesEnabled(False)
        try:
            self.tbl_combos.setRowCount(len(combos_rows))
            for r, combo in enumerate(combos_rows):
                sign = "+" if combo.delta_wr >= 0 else ""
                build_str = " + ".join(combo.builds[0].item_names[:3]) if combo.builds else "--"
                if combo.builds:
                    build_str += f"  ({combo.builds[0].win_rate*100:.1f}%)"
                vals = [
                    QTableWidgetItem(" + ".join(combo.augment_names)),
                    QTableWidgetItem(f"{combo.win_rate*100:.1f}%"),
                    QTableWidgetItem(f"{sign}{combo.delta_wr*100:.1f}%"),
                    QTableWidgetItem(f"{combo.matches:,}"),
                    QTableWidgetItem(build_str),
                ]
                vals[0].setForeground(QColor("#F7D479"))
                vals[2].setForeground(QColor("#6EF0A6" if combo.delta_wr >= 0 else "#FF7D7D"))
                vals[4].setForeground(QColor("#A9D8FF"))
                for c_idx, it in enumerate(vals):
                    if c_idx in (1, 2, 3):
                        it.setTextAlignment(Qt.AlignCenter)
                    self.tbl_combos.setItem(r, c_idx, it)
        finally:
            self.tbl_combos.setUpdatesEnabled(True)

    def _refresh_all_augs_table(self) -> None:
        q2 = self.edit_all_aug_search.text().strip().lower()
        all_augs = sorted(self.client.augments.values(), key=lambda x: x.win_rate, reverse=True)
        rows2 = [a for a in all_augs if not q2 or q2 in a.name.lower() or q2 in a.clean_desc.lower()]
        self.tbl_all_augs.setUpdatesEnabled(False)
        try:
            self.tbl_all_augs.setRowCount(len(rows2))
            for r, a in enumerate(rows2):
                g_fg, _, _ = grade_colors(a.grade)
                q_col, _, q_lab = quality_style(a.quality)
                vals = [
                    QTableWidgetItem(a.name),
                    QTableWidgetItem(q_lab),
                    QTableWidgetItem(f"{a.grade} ({a.tier})"),
                    QTableWidgetItem(f"{a.win_rate*100:.1f}%"),
                    QTableWidgetItem(f"{a.pick_rate*100:.1f}%"),
                    QTableWidgetItem(f"{a.matches:,}"),
                    QTableWidgetItem(a.clean_desc.replace("\n", " ")),
                ]
                vals[1].setForeground(QColor(q_col))
                vals[2].setForeground(QColor(g_fg))
                for c_idx, it in enumerate(vals):
                    if c_idx in (1, 2, 3, 4, 5):
                        it.setTextAlignment(Qt.AlignCenter)
                    self.tbl_all_augs.setItem(r, c_idx, it)
        finally:
            self.tbl_all_augs.setUpdatesEnabled(True)

    def _refresh_builds_tab(self) -> None:
        d = self._current_detail
        if not d:
            return
        lines = []
        if d.spells:
            s0 = d.spells[0]
            lines.append(f"<b>推荐召唤师技能：</b> {' + '.join(s0.labels)}（胜率 {s0.win_rate*100:.1f}%，选取 {s0.pick_rate*100:.1f}%）")
        if d.skill_orders:
            k0 = d.skill_orders[0]
            lines.append(f"<b>推荐主副加点：</b> 主 {k0.labels[0]} 副 {k0.labels[1] if len(k0.labels)>1 else ''}（胜率 {k0.win_rate*100:.1f}%）")
        if d.starting_items:
            st = d.starting_items[0]
            lines.append(f"<b>热门出门装：</b> {' + '.join(st.labels)}（胜率 {st.win_rate*100:.1f}%）")
        if d.boots:
            bt = d.boots[0]
            lines.append(f"<b>首选鞋子：</b> {' / '.join(bt.labels)}（胜率 {bt.win_rate*100:.1f}%）")
        if d.two_item_combos:
            cb = d.two_item_combos[0]
            lines.append(f"<b>核心两件套：</b> {' + '.join(cb.labels)}（胜率 {cb.win_rate*100:.1f}%）")
        self.lbl_builds_summary.setText("<br>".join(lines) or "暂无出装统计")

        self.tbl_items.setRowCount(len(d.top_items))
        for r, it in enumerate(d.top_items):
            vals = [
                QTableWidgetItem(it.name),
                QTableWidgetItem(f"{it.win_rate*100:.1f}%"),
                QTableWidgetItem(f"{it.pick_rate*100:.1f}%"),
                QTableWidgetItem(f"{it.matches:,}"),
            ]
            for c_idx, cell in enumerate(vals):
                if c_idx > 0:
                    cell.setTextAlignment(Qt.AlignCenter)
                self.tbl_items.setItem(r, c_idx, cell)

    # ── LoL Auto-Detection ──
    def _poll_lol_async(self) -> None:
        if self._closing or not self.config.lol_detect_enabled or self._lol_busy or not self.client.champions:
            return
        self._lol_busy = True

        def work():
            try:
                state = self.detector.poll()
                if not self._closing:
                    self.signals.game_state_updated.emit(state)
            finally:
                self._lol_busy = False

        threading.Thread(target=work, daemon=True).start()

    def _on_game_state_updated(self, state: GameState) -> None:
        if self._closing:
            return
        prev_in_game = self._was_in_game
        self._last_game_state = state
        self._was_in_game = state.in_game

        if state.connected:
            self.lbl_game_status.setText(f"● 已连接 [{state.source}]：{state.phase_label}")
            self.lbl_game_status.setStyleSheet("color: #6EF0A6; font-weight: 700; background: transparent;")
        elif state.lcu_permission_denied:
            self.lbl_game_status.setText(
                "▲ 检测到英雄联盟客户端但权限不足（建议右键以管理员身份运行本助手，或进入局内自动连接）"
            )
            self.lbl_game_status.setStyleSheet("color: #FFD15C; font-weight: 700; background: transparent;")
        else:
            self.lbl_game_status.setText("○ 未检测到英雄联盟运行（支持选人/局内自动连接，也可手动查英雄）")
            self.lbl_game_status.setStyleSheet("color: #8EA2BF; font-weight: 600; background: transparent;")

        # Reset detection key when returning to lobby / post-game so next match re-syncs cleanly
        if not state.connected or state.phase in (
            "None",
            "Lobby",
            "Matchmaking",
            "EndOfGame",
            "PreEndOfGame",
            "WaitingForStats",
        ):
            self._last_detected_champ_key = None

        # Clear picked augments on entering a new match even if playing the same champion consecutively
        if state.in_game and not prev_in_game:
            self.sidebar.clear_picked_augments()

        champ: Optional[ChampionInfo] = None
        if state.champion_id and state.champion_id in self.client.champions:
            champ = self.client.champions[state.champion_id]
        elif state.champion_hint:
            champ = self.client.get_champion_by_name_or_alias(state.champion_hint)

        if champ is not None:
            key = f"{state.phase}:{champ.id}"
            if key != self._last_detected_champ_key:
                self._last_detected_champ_key = key
                self.select_champion(champ.id)

    # ── Auto-Adaptive 3/4-Card Scanning & Overlay ──
    def _auto_scan_tick(self) -> None:
        if self._closing or not self.config.auto_scan_enabled:
            return
        if time.monotonic() < self._preview_until:
            return
        if self.config.lol_detect_enabled:
            if not self._last_game_state.in_game:
                return
            if self._last_game_state.game_mode == "CLASSIC":
                return
        self.trigger_scan(manual=False)

    def trigger_scan(self, manual: bool = False) -> None:
        if self._closing or self._scan_busy or not self.client.augments:
            return
        self._scan_busy = True
        if manual:
            self._preview_until = 0.0
            self.statusBar().showMessage("正在截屏识别海克斯（自动兼容 3卡 / 4卡 回合）...")

        slots_3 = list(self.config.augment_slots)
        slots_4 = list(self.config.augment_slots_4)
        mon_idx = self.config.monitor_index
        detail = self._current_detail
        picked_ids = self.sidebar.get_picked_augment_ids()

        def work():
            try:
                scan_res, phys_geom = self.recognizer.scan_screen_adaptive(
                    slots_3=slots_3,
                    slots_4=slots_4,
                    monitor_index=mon_idx,
                )
                if self._closing:
                    return
                evals: List[Optional[AugmentEval]] = []
                for m in scan_res.matches:
                    if m.augment_id is not None:
                        ev = self.client.evaluate_augment(
                            m.augment_id,
                            champion_detail=detail,
                            match_score=m.score,
                            source=m.source,
                            picked_augment_ids=picked_ids,
                        )
                        evals.append(ev)
                    else:
                        evals.append(None)
                self.signals.scan_finished.emit(evals, scan_res.active_slots, phys_geom, manual)
            except Exception as exc:
                logger.warning("Scan worker failed: %s", exc)
            finally:
                self._scan_busy = False

        threading.Thread(target=work, daemon=True).start()

    def _on_scan_finished(
        self,
        evals: List[Optional[AugmentEval]],
        active_slots: List[SlotRect],
        monitor_geom: Tuple[int, int, int, int],
        manual: bool,
    ) -> None:
        if self._closing:
            return
        found = [e for e in evals if e is not None]
        min_needed = 1 if manual else 2

        if len(found) >= min_needed:
            self._empty_scan_streak = 0
            # Convert mss physical pixel rect into Qt logical DIP geometry for accurate DPI placement
            logical_geom = get_logical_monitor_geom(
                monitor_index=self.config.monitor_index,
                phys_geom=monitor_geom,
            )
            cur_ids = tuple(e.augment_id if e is not None else None for e in evals)
            already_showing_same = (
                not manual
                and self.overlay.isVisible()
                and cur_ids == self._last_overlay_ids
                and len(active_slots) == len(self._last_overlay_slots)
            )
            self._last_overlay_ids = cur_ids
            self._last_overlay_slots = list(active_slots)
            self._last_overlay_geom = logical_geom

            if already_showing_same:
                # Keep overlay alive without unnecessary redraw flicker
                self.overlay._hide_timer.start(self.overlay._auto_hide_ms)
            else:
                self.overlay.display_results(evals, active_slots, logical_geom, auto_hide=True)
                self._update_showcase_cards(
                    evals,
                    title=f"实时识别到的局内海克斯评级（{len(active_slots)}卡模式）",
                )
            names = " / ".join(e.name for e in found)
            self.statusBar().showMessage(f"识别成功（{len(active_slots)}卡）：{names}")
        else:
            if manual:
                self.statusBar().showMessage("未在校准区域识别到海克斯名称，请确认处于无边框模式或点击「校准 3/4 卡区域」")
            else:
                self._empty_scan_streak += 1
                if (
                    self._empty_scan_streak >= 2
                    and self.overlay.isVisible()
                    and time.monotonic() >= self._preview_until
                ):
                    self.overlay.hide_overlay()
                    self._last_overlay_ids = ()

    def preview_overlay_demo(self, count: int = 3) -> None:
        """Show a 6-second live preview of 3-card or 4-card click-through overlay."""
        geom = get_logical_monitor_geom(self.config.monitor_index)

        slots = self.config.augment_slots_4 if count == 4 else self.config.augment_slots
        picked = self.sidebar.get_picked_augment_ids()
        evals: List[Optional[AugmentEval]] = []

        if self._current_detail and len(self._current_detail.recommended_augments) >= count:
            augs = self._current_detail.recommended_augments
            idxs = [0, 12, 35, 68][:count] if len(augs) > 70 else list(range(count))
            picks = [augs[min(i, len(augs) - 1)] for i in idxs]
            evals = [
                self.client.evaluate_augment(a.id, self._current_detail, picked_augment_ids=picked)
                for a in picks
            ]
        else:
            augs_all = sorted(self.client.augments.values(), key=lambda x: x.win_rate, reverse=True)
            if len(augs_all) >= count:
                step = max(1, len(augs_all) // count)
                picks = [augs_all[i * step] for i in range(count)]
                evals = [self.client.evaluate_augment(a.id, None) for a in picks]

        if evals:
            self._preview_until = time.monotonic() + 6.0
            self._last_overlay_ids = tuple(e.augment_id if e is not None else None for e in evals)
            self._last_overlay_slots = list(slots)
            self._last_overlay_geom = geom
            self.overlay.set_auto_hide_seconds(6)
            self.overlay.display_results(evals, slots, geom, auto_hide=True)
            self.overlay.set_auto_hide_seconds(self.config.overlay_auto_hide_seconds)
            self._update_showcase_cards(evals, title=f"悬浮窗预览（{count}卡模式 · 含搭配与配装提示）")
            self.statusBar().showMessage(
                f"已弹出 6 秒【{count}卡模式】透明穿透悬浮窗预览（按 {self.config.hotkey_toggle_overlay} 可提前隐藏）"
            )

    # ── Interactive Actions ──
    def _toggle_auto_scan(self) -> None:
        self.config.auto_scan_enabled = not self.config.auto_scan_enabled
        self.chk_auto_scan.setChecked(self.config.auto_scan_enabled)
        self._sync_running_button()
        self.config.save()

    def _sync_running_button(self) -> None:
        running = self.config.auto_scan_enabled
        self.btn_toggle_running.setText("工具运行中 · 自动识别3/4卡" if running else "自动识别已暂停（点击开启）")
        self.btn_toggle_running.setProperty("running", "true" if running else "false")
        self.btn_toggle_running.style().unpolish(self.btn_toggle_running)
        self.btn_toggle_running.style().polish(self.btn_toggle_running)

    def _on_settings_changed(self) -> None:
        self.config.edge_handle_enabled = self.chk_edge_handle.isChecked()
        self.config.auto_scan_enabled = self.chk_auto_scan.isChecked()
        self.config.lol_detect_enabled = self.chk_lol_detect.isChecked()
        self.config.scan_interval_ms = self.spin_interval.value()
        self.config.overlay_auto_hide_seconds = self.spin_hide.value()
        mon_data = self.combo_monitor.currentData()
        if isinstance(mon_data, int) and mon_data >= 1:
            self.config.monitor_index = mon_data
            self.sidebar.set_monitor_index(mon_data)
            self.edge_handle.set_monitor_index(mon_data, self.sidebar.width())
        self._scan_timer.setInterval(self.config.scan_interval_ms)
        self.overlay.set_auto_hide_seconds(self.config.overlay_auto_hide_seconds)
        if self.config.edge_handle_enabled:
            self.edge_handle.show()
            self.edge_handle.set_expanded_state(self.sidebar.isVisible(), self.sidebar.width())
        else:
            self.edge_handle.hide()
        self._sync_running_button()
        self.config.save()

    def _on_edge_handle_moved(self, y_ratio: float) -> None:
        self.config.edge_handle_y_ratio = y_ratio
        self.config.save()

    def _on_sidebar_moved(self, x: int, y: int, h: int) -> None:
        if self.config.edge_handle_enabled and self.sidebar.isVisible():
            self.edge_handle.attach_to_sidebar_left(x, y, h)

    def _on_sidebar_visibility_changed(self, visible: bool) -> None:
        if self.config.edge_handle_enabled:
            self.edge_handle.set_expanded_state(visible, self.sidebar.width() if visible else 0)
            if not self.edge_handle.isVisible():
                self.edge_handle.show()

    def toggle_sidebar(self) -> None:
        if self.sidebar.isVisible():
            self.sidebar.hide()
        else:
            self.sidebar.dock_right()
            self.sidebar.showNormal()
            self.sidebar.raise_()
            pin_window_topmost(self.sidebar, no_activate=False)
            self.sidebar.activateWindow()

    def toggle_overlay_hide(self) -> None:
        self._preview_until = 0.0
        self._last_overlay_ids = ()
        if self.overlay.isVisible():
            self.overlay.hide_overlay()

    def open_roi_calibrator(self) -> None:
        screen = get_screen_for_monitor(self.config.monitor_index)
        if not screen:
            return
        if self._calibrator is not None:
            try:
                self._calibrator.close()
            except Exception:
                pass
            self._calibrator = None
        cal = RoiCalibratorOverlay(
            self.config.augment_slots,
            self.config.augment_slots_4,
            screen.geometry(),
        )
        cal.saved.connect(self._on_roi_saved)
        cal.destroyed.connect(lambda _=None: setattr(self, "_calibrator", None))
        self._calibrator = cal
        cal.show()
        cal.raise_()
        cal.activateWindow()

    def _on_roi_saved(self, slots_3: List[SlotRect], slots_4: List[SlotRect]) -> None:
        self.config.augment_slots = slots_3
        self.config.augment_slots_4 = slots_4
        self.config.save()
        self.statusBar().showMessage("3卡与4卡识别区域校准已全部保存！")

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        if self.tray.isVisible():
            self.hide()
            self.tray.showMessage(
                "RESG 海克斯大乱斗助手",
                f"已最小化到系统托盘继续运行（{self.config.hotkey_toggle_sidebar} 呼出侧边栏，{self.config.hotkey_scan_now} 立即识别）",
                QSystemTrayIcon.Information,
                2500,
            )
            event.ignore()
        else:
            self._cleanup()
            event.accept()

    def _quit_app(self) -> None:
        self.tray.hide()
        self._cleanup()
        QApplication.quit()

    def _cleanup(self) -> None:
        self._closing = True
        self._lol_timer.stop()
        self._scan_timer.stop()
        if self._calibrator is not None:
            try:
                self._calibrator.close()
            except Exception:
                pass
            self._calibrator = None
        self.overlay.hide_overlay()
        self.sidebar.hide()
        self.edge_handle.hide()
        self.recognizer.close()
        self.detector.close()
        self.client.close()
