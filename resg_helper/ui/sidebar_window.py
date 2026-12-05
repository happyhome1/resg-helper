from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..resg_api import AugmentInfo, ChampionDetail, ChampionInfo
from .theme import get_screen_for_monitor, grade_colors, pin_window_topmost, quality_style


class SidebarEdgeHandle(QWidget):
    """
    Sleek always-on-top pull-tab docked to the right edge of the target monitor.
    - Click (or pull left) to slide open / tuck away the QuickSidebarWindow.
    - Drag vertically to reposition along the right edge.
    """

    clicked = Signal()
    y_ratio_changed = Signal(float)

    def __init__(self, y_ratio: float = 0.42, monitor_index: int = 1) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFixedSize(28, 108)
        self.setCursor(Qt.PointingHandCursor)

        self._monitor_index = monitor_index
        self._y_ratio = max(0.08, min(0.85, y_ratio))
        self._expanded = False
        self._press_global: Optional[QPoint] = None
        self._press_win_y: int = 0
        self._dragged = False
        self._vertical_dragged = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._btn_frame = QFrame(self)
        self._btn_frame.setStyleSheet(
            "QFrame {"
            "  background-color: rgba(12, 22, 38, 228);"
            "  border: 1.5px solid #C89B3C;"
            "  border-right: none;"
            "  border-top-left-radius: 10px;"
            "  border-bottom-left-radius: 10px;"
            "}"
        )
        fl = QVBoxLayout(self._btn_frame)
        fl.setContentsMargins(2, 6, 2, 6)
        fl.setSpacing(2)

        self._lbl_arrow = QLabel("◀")
        self._lbl_arrow.setAlignment(Qt.AlignCenter)
        self._lbl_arrow.setStyleSheet("color: #FFD15C; font-size: 12px; font-weight: 900; border: none; background: transparent;")
        fl.addWidget(self._lbl_arrow)

        self._lbl_text = QLabel("出\n装\n栏")
        self._lbl_text.setAlignment(Qt.AlignCenter)
        self._lbl_text.setStyleSheet("color: #F0E6D2; font-size: 11px; font-weight: 800; border: none; background: transparent;")
        fl.addWidget(self._lbl_text)

        layout.addWidget(self._btn_frame)
        self.setToolTip("点击拉出 / 收起 RESG 出装与海克斯侧边栏（也可上下拖动调整位置）")
        self.snap_position(sidebar_width=0)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        pin_window_topmost(self, no_activate=True)

    def set_expanded_state(self, expanded: bool, sidebar_width: int = 0) -> None:
        self._expanded = expanded
        if expanded:
            self._lbl_arrow.setText("▶")
            self._lbl_text.setText("收\n起")
        else:
            self._lbl_arrow.setText("◀")
            self._lbl_text.setText("出\n装\n栏")
        self.snap_position(sidebar_width=sidebar_width if expanded else 0)
        if self.isVisible():
            pin_window_topmost(self, no_activate=True)

    def set_monitor_index(self, monitor_index: int, sidebar_width: int = 0) -> None:
        self._monitor_index = max(1, monitor_index)
        self.snap_position(sidebar_width=sidebar_width if self._expanded else 0)

    def snap_position(self, sidebar_width: int = 0) -> None:
        screen = get_screen_for_monitor(self._monitor_index)
        if not screen:
            return
        geo = screen.geometry()
        x = geo.left() + geo.width() - self.width() - sidebar_width
        y = geo.top() + int(geo.height() * self._y_ratio)
        y = max(geo.top() + 24, min(geo.bottom() - self.height() - 24, y))
        self.move(x, y)

    def attach_to_sidebar_left(self, sidebar_x: int, sidebar_y: int, sidebar_h: int) -> None:
        """Keep the pull-tab attached to the left edge of the sidebar when the user drags it."""
        screen = get_screen_for_monitor(self._monitor_index)
        x = sidebar_x - self.width()
        y = self.y()
        if screen:
            geo = screen.geometry()
            x = max(geo.left(), min(geo.right() - self.width(), x))
            y = max(geo.top() + 24, min(geo.bottom() - self.height() - 24, y))
        self.move(x, y)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._press_win_y = self.y()
            self._dragged = False
            self._vertical_dragged = False

    def mouseMoveEvent(self, event) -> None:
        if self._press_global is None:
            return
        cur = event.globalPosition().toPoint()
        dy = cur.y() - self._press_global.y()
        dx = cur.x() - self._press_global.x()
        # Horizontal pull left/right triggers toggle immediately
        if not self._dragged and abs(dx) >= 18 and abs(dx) > abs(dy):
            self._dragged = True
            self._vertical_dragged = False
            self._press_global = None
            self.clicked.emit()
            return
        if abs(dy) >= 6:
            self._dragged = True
            self._vertical_dragged = True
            screen = get_screen_for_monitor(self._monitor_index)
            if screen:
                geo = screen.geometry()
                ny = max(geo.top() + 24, min(geo.bottom() - self.height() - 24, self._press_win_y + dy))
                self.move(self.x(), ny)
                self._y_ratio = (ny - geo.top()) / max(1, geo.height())

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            if not self._dragged:
                self.clicked.emit()
            elif self._vertical_dragged:
                self.y_ratio_changed.emit(round(self._y_ratio, 3))
            self._press_global = None
            self._dragged = False
            self._vertical_dragged = False


class QuickSidebarWindow(QWidget):
    """
    Frameless always-on-top docked sidebar (pulled out via right-edge handle or F7 hotkey).
    Features:
      - Always-visible recommended builds strip (spells, skill order, boots, core item icons+names & combos)
      - Interactive "picked augments" tracker that dynamically surfaces RESG augment synergies & paired builds
      - Champion augments, RESG Augment Combos (.ac.js), and global augment search tabs
    """

    champion_selected = Signal(int)
    scan_requested = Signal()
    picked_augments_changed = Signal(list)  # List[int]
    visibility_changed = Signal(bool)
    position_changed = Signal(int, int, int)  # x, y, height

    def __init__(
        self,
        opacity: float = 0.95,
        toggle_hotkey: str = "F7",
        scan_hotkey: str = "F8",
        monitor_index: int = 1,
    ) -> None:
        super().__init__(None)
        # Use Qt.Window (not Qt.Tool!) + Win32 WS_EX_TOOLWINDOW & HWND_TOPMOST
        # so the sidebar NEVER auto-hides when MainWindow minimizes to tray or game focuses.
        self.setWindowFlags(
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
        )
        self.setWindowOpacity(opacity)
        self.setMinimumSize(440, 560)
        self.resize(490, 780)
        self._monitor_index = max(1, monitor_index)
        self._drag_pos: Optional[QPoint] = None
        self._toggle_hotkey = toggle_hotkey
        self._scan_hotkey = scan_hotkey

        self._champions: List[ChampionInfo] = []
        self._all_augments: List[AugmentInfo] = []
        self._detail: Optional[ChampionDetail] = None
        self._icon_cache_dir: Optional[Path] = None
        self._quality_filter: int = 0
        self._updating_combo = False
        self._picked_aug_ids: List[int] = []
        self._build_collapsed = False

        self._build_ui()
        self.dock_right()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        pin_window_topmost(self, no_activate=False)
        self.visibility_changed.emit(True)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self.visibility_changed.emit(False)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        frame = QFrame(self)
        frame.setStyleSheet(
            "QFrame { background-color: #09111E; border: 1.5px solid #C89B3C; border-radius: 10px; }"
        )
        outer.addWidget(frame)

        root = QVBoxLayout(frame)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(7)

        # ── Header bar (draggable) ──
        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        title = QLabel("RESG 出装与海克斯侧边栏")
        title.setStyleSheet("color: #F0D284; font-size: 15px; font-weight: 800; border: none;")
        hdr.addWidget(title)

        self.lbl_version = QLabel("")
        self.lbl_version.setStyleSheet("color: #8EA2BF; font-size: 11px; border: none;")
        hdr.addWidget(self.lbl_version)
        hdr.addStretch(1)

        self.btn_scan = QPushButton(f"识别 ({self._scan_hotkey})")
        self.btn_scan.setObjectName("CyanActionBtn")
        self.btn_scan.setFixedHeight(28)
        self.btn_scan.clicked.connect(self.scan_requested.emit)
        hdr.addWidget(self.btn_scan)

        btn_close = QPushButton("×")
        btn_close.setFixedSize(28, 28)
        btn_close.clicked.connect(self.hide)
        hdr.addWidget(btn_close)
        root.addLayout(hdr)

        # ── Champion selector row ──
        champ_row = QHBoxLayout()
        champ_row.setSpacing(6)
        lbl_c = QLabel("英雄:")
        lbl_c.setStyleSheet("color: #B4C4DA; font-weight: 700; border: none;")
        champ_row.addWidget(lbl_c)

        self.combo_champ = QComboBox()
        self.combo_champ.setEditable(True)
        self.combo_champ.setInsertPolicy(QComboBox.NoInsert)
        if self.combo_champ.completer():
            self.combo_champ.completer().setFilterMode(Qt.MatchContains)
            self.combo_champ.completer().setCaseSensitivity(Qt.CaseInsensitive)
        self.combo_champ.currentIndexChanged.connect(self._on_combo_changed)
        champ_row.addWidget(self.combo_champ, 1)

        self.btn_toggle_builds = QPushButton("收起出装")
        self.btn_toggle_builds.setFixedHeight(28)
        self.btn_toggle_builds.clicked.connect(self._toggle_builds_panel)
        champ_row.addWidget(self.btn_toggle_builds)
        root.addLayout(champ_row)

        self.lbl_champ_meta = QLabel("自动检测英雄中，或手动选择上方英雄")
        self.lbl_champ_meta.setStyleSheet("color: #8FA4C2; font-size: 11px; border: none;")
        root.addWidget(self.lbl_champ_meta)

        # ── Always-Visible Recommended Builds Card ──
        self.build_card = QFrame()
        self.build_card.setStyleSheet(
            "QFrame { background-color: #0E1A2D; border: 1px solid #C89B3C; border-radius: 8px; }"
        )
        bc_l = QVBoxLayout(self.build_card)
        bc_l.setContentsMargins(10, 8, 10, 8)
        bc_l.setSpacing(6)

        bc_hdr = QHBoxLayout()
        lbl_bt = QLabel("⚔ 推荐出装与技能")
        lbl_bt.setStyleSheet("color: #F0D284; font-size: 13px; font-weight: 800; border: none;")
        bc_hdr.addWidget(lbl_bt)
        bc_hdr.addStretch(1)
        self.lbl_spells_skills = QLabel("")
        self.lbl_spells_skills.setStyleSheet("color: #8FD6FF; font-size: 11px; font-weight: 700; border: none;")
        bc_hdr.addWidget(self.lbl_spells_skills)
        bc_l.addLayout(bc_hdr)

        self.lbl_start_boots = QLabel("出门 / 鞋子：等待加载...")
        self.lbl_start_boots.setWordWrap(True)
        self.lbl_start_boots.setStyleSheet("color: #C7D7EC; font-size: 11px; border: none;")
        bc_l.addWidget(self.lbl_start_boots)

        # Core 6 items: 40x40 icon + short item name + win rate
        self.item_icons_row = QHBoxLayout()
        self.item_icons_row.setSpacing(6)
        self._item_icon_widgets: List[tuple[QLabel, QLabel, QLabel]] = []
        for _ in range(6):
            slot_w = QWidget()
            slot_w.setFixedWidth(70)
            slot_w.setStyleSheet("border: none; background: transparent;")
            sv = QVBoxLayout(slot_w)
            sv.setContentsMargins(0, 0, 0, 0)
            sv.setSpacing(2)

            ic = QLabel()
            ic.setFixedSize(40, 40)
            ic.setAlignment(Qt.AlignCenter)
            ic.setStyleSheet(
                "background: #0A1424; border: 1px solid #4A658E; border-radius: 6px; font-size: 10px; color: #8EA2BF;"
            )
            name_l = QLabel("")
            name_l.setAlignment(Qt.AlignCenter)
            name_l.setStyleSheet("color: #E2EBF8; font-size: 10px; border: none;")
            wr_l = QLabel("")
            wr_l.setAlignment(Qt.AlignCenter)
            wr_l.setStyleSheet("color: #6EF0A6; font-size: 10px; font-weight: 700; border: none;")

            sv.addWidget(ic, 0, Qt.AlignCenter)
            sv.addWidget(name_l, 0, Qt.AlignCenter)
            sv.addWidget(wr_l, 0, Qt.AlignCenter)
            self.item_icons_row.addWidget(slot_w)
            self._item_icon_widgets.append((ic, name_l, wr_l))
        self.item_icons_row.addStretch(1)
        bc_l.addLayout(self.item_icons_row)

        self.lbl_core_combos = QLabel("核心两件套：--")
        self.lbl_core_combos.setWordWrap(True)
        self.lbl_core_combos.setStyleSheet("color: #E7EEF8; font-size: 11px; border: none;")
        bc_l.addWidget(self.lbl_core_combos)

        self.lbl_synergy_build = QLabel("")
        self.lbl_synergy_build.setWordWrap(True)
        self.lbl_synergy_build.setStyleSheet(
            "color: #F7D479; font-size: 11px; font-weight: 700; "
            "background: rgba(200, 155, 60, 0.16); border: none; border-radius: 4px; padding: 4px 6px;"
        )
        self.lbl_synergy_build.hide()
        bc_l.addWidget(self.lbl_synergy_build)

        root.addWidget(self.build_card)

        # ── Picked Augments Bar ──
        picked_box = QFrame()
        picked_box.setStyleSheet(
            "QFrame { background-color: #0C1627; border: 1px solid #243856; border-radius: 7px; }"
        )
        pb_l = QHBoxLayout(picked_box)
        pb_l.setContentsMargins(8, 5, 8, 5)
        pb_l.setSpacing(6)

        lbl_pk = QLabel("本局已选:")
        lbl_pk.setStyleSheet("color: #C8A65B; font-size: 11px; font-weight: 700; border: none;")
        pb_l.addWidget(lbl_pk)

        self.picked_chips_layout = QHBoxLayout()
        self.picked_chips_layout.setSpacing(4)
        pb_l.addLayout(self.picked_chips_layout, 1)

        btn_clear_pk = QPushButton("清空")
        btn_clear_pk.setFixedHeight(22)
        btn_clear_pk.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        btn_clear_pk.clicked.connect(self.clear_picked_augments)
        pb_l.addWidget(btn_clear_pk)
        root.addWidget(picked_box)
        self._render_picked_chips()

        # ── Search + Quality Filter Row ──
        filter_row = QHBoxLayout()
        filter_row.setSpacing(5)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜海克斯 / 搭配（双击下方条目可标记本局已选）...")
        self.search_input.textChanged.connect(self._refresh_tables)
        filter_row.addWidget(self.search_input, 1)

        self._q_btns: Dict[int, QPushButton] = {}
        for q_val, q_text in [(0, "全部"), (3, "棱彩"), (2, "黄金"), (1, "白银")]:
            btn = QPushButton(q_text)
            btn.setCheckable(True)
            btn.setChecked(q_val == 0)
            btn.setFixedHeight(28)
            btn.setStyleSheet("padding: 3px 8px; font-size: 12px;")
            btn.clicked.connect(lambda checked, v=q_val: self._set_quality_filter(v))
            filter_row.addWidget(btn)
            self._q_btns[q_val] = btn
        root.addLayout(filter_row)

        # ── Lower Tabs ──
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self.tbl_champ_augs = self._make_table(["海克斯(双击标记)", "品质", "评级", "胜率", "提升", "绝配"])
        self.tbl_champ_augs.cellDoubleClicked.connect(self._on_champ_aug_double_clicked)
        self.tabs.addTab(self.tbl_champ_augs, "专属海克斯")

        self.tbl_combos = self._make_table(["海克斯搭配", "胜率", "提升", "推荐配装"])
        self.tbl_combos.cellDoubleClicked.connect(self._on_combo_row_double_clicked)
        self.tabs.addTab(self.tbl_combos, "海克斯搭配")

        self.tbl_all_augs = self._make_table(["海克斯", "品质", "评级", "胜率", "选取"])
        self.tabs.addTab(self.tbl_all_augs, "全局海克斯")

        self.lbl_footer = QLabel(
            f"{self._toggle_hotkey} 或点右侧拉手展开/收起  |  {self._scan_hotkey} 立即识别 3/4 卡  |  双击海克斯标记已选"
        )
        self.lbl_footer.setStyleSheet("color: #6F85A3; font-size: 11px; border: none;")
        self.lbl_footer.setAlignment(Qt.AlignCenter)
        root.addWidget(self.lbl_footer)

    def _make_table(self, headers: List[str]) -> QTableWidget:
        tbl = QTableWidget(0, len(headers))
        tbl.setHorizontalHeaderLabels(headers)
        tbl.verticalHeader().setVisible(False)
        tbl.setAlternatingRowColors(True)
        tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        tbl.setSelectionBehavior(QTableWidget.SelectRows)
        hdr = tbl.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, len(headers)):
            mode = (
                QHeaderView.Stretch
                if col == len(headers) - 1 and headers[col] in ("绝配", "推荐配装")
                else QHeaderView.ResizeToContents
            )
            hdr.setSectionResizeMode(col, mode)
        return tbl

    def _toggle_builds_panel(self) -> None:
        self._build_collapsed = not self._build_collapsed
        self.build_card.setVisible(not self._build_collapsed)
        self.btn_toggle_builds.setText("展开出装" if self._build_collapsed else "收起出装")

    def set_monitor_index(self, monitor_index: int) -> None:
        self._monitor_index = max(1, monitor_index)
        self.dock_right()

    def dock_right(self) -> None:
        screen = get_screen_for_monitor(self._monitor_index)
        if not screen:
            return
        geo = screen.geometry()
        max_h = max(self.minimumHeight(), geo.height() - 48)
        target_h = min(max(self.height(), 760), max_h)
        target_h = min(target_h, geo.height() - 24) if geo.height() > 600 else target_h
        self.resize(self.width(), max(self.minimumHeight(), target_h))
        x = geo.left() + geo.width() - self.width()
        y = geo.top() + max(12, (geo.height() - self.height()) // 2)
        self.move(x, y)

    def set_icon_cache_dir(self, path: Path) -> None:
        self._icon_cache_dir = path

    def _set_quality_filter(self, q_val: int) -> None:
        self._quality_filter = q_val
        for k, b in self._q_btns.items():
            b.setChecked(k == q_val)
        self._refresh_tables()

    def set_base_data(
        self,
        version: str,
        champions: List[ChampionInfo],
        augments: List[AugmentInfo],
    ) -> None:
        self.lbl_version.setText(f"v{version}")
        self._champions = sorted(champions, key=lambda c: c.win_rate, reverse=True)
        self._all_augments = sorted(augments, key=lambda a: a.win_rate, reverse=True)

        self._updating_combo = True
        self.combo_champ.clear()
        for c in self._champions:
            self.combo_champ.addItem(f"{c.display_name} ({c.alias}) [{c.tier}]", c.id)
        self._updating_combo = False
        self._refresh_tables()

    def set_champion_detail(self, detail: Optional[ChampionDetail]) -> None:
        changed_champ = (
            self._detail is None
            or detail is None
            or self._detail.champion.id != detail.champion.id
        )
        self._detail = detail
        if changed_champ:
            self._picked_aug_ids.clear()
            self._render_picked_chips()
            self.picked_augments_changed.emit([])

        if detail is not None:
            c = detail.champion
            self._updating_combo = True
            idx = self.combo_champ.findData(c.id)
            if idx >= 0:
                self.combo_champ.setCurrentIndex(idx)
            self._updating_combo = False
            self.lbl_champ_meta.setText(
                f"{c.display_name}  |  {c.tier}  |  胜率 {c.win_rate*100:.1f}%  |  {len(detail.augment_combos)} 组海克斯搭配"
            )
        else:
            self.lbl_champ_meta.setText("尚未选定英雄，当前可浏览全局海克斯排行")
        self._refresh_builds_strip()
        self._refresh_tables()

    def refresh_item_icons(self) -> None:
        self._refresh_builds_strip()

    def get_picked_augment_ids(self) -> List[int]:
        return list(self._picked_aug_ids)

    def toggle_picked_augment(self, aug_id: int) -> None:
        if aug_id in self._picked_aug_ids:
            self._picked_aug_ids.remove(aug_id)
        else:
            if len(self._picked_aug_ids) >= 3:
                self._picked_aug_ids.pop(0)
            self._picked_aug_ids.append(aug_id)
        self._render_picked_chips()
        self._refresh_builds_strip()
        self._refresh_tables()
        self.picked_augments_changed.emit(list(self._picked_aug_ids))

    def clear_picked_augments(self) -> None:
        if not self._picked_aug_ids:
            return
        self._picked_aug_ids.clear()
        self._render_picked_chips()
        self._refresh_builds_strip()
        self._refresh_tables()
        self.picked_augments_changed.emit([])

    def _render_picked_chips(self) -> None:
        while self.picked_chips_layout.count():
            item = self.picked_chips_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not self._picked_aug_ids:
            hint = QLabel("未标记（双击下方海克斯可加入，自动联动搭配与出装）")
            hint.setStyleSheet("color: #6E84A2; font-size: 11px; border: none;")
            self.picked_chips_layout.addWidget(hint)
            return

        for aid in self._picked_aug_ids:
            name = f"#{aid}"
            if self._detail and aid in self._detail.augment_by_id:
                name = self._detail.augment_by_id[aid].name
            else:
                found = next((a.name for a in self._all_augments if a.id == aid), None)
                if found:
                    name = found
            chip = QPushButton(f"{name} ×")
            chip.setFixedHeight(22)
            chip.setStyleSheet(
                "QPushButton { background: #2A2210; color: #F7D479; border: 1px solid #C89B3C; "
                "border-radius: 4px; padding: 1px 7px; font-size: 11px; font-weight: 700; }"
                "QPushButton:hover { background: #3D2E14; }"
            )
            chip.clicked.connect(lambda _=False, x=aid: self.toggle_picked_augment(x))
            self.picked_chips_layout.addWidget(chip)
        self.picked_chips_layout.addStretch(1)

    def _on_combo_changed(self, idx: int) -> None:
        if self._updating_combo or idx < 0:
            return
        cid = self.combo_champ.itemData(idx)
        if isinstance(cid, int):
            self.champion_selected.emit(cid)

    def _on_champ_aug_double_clicked(self, row: int, _col: int) -> None:
        it = self.tbl_champ_augs.item(row, 0)
        if it:
            aid = it.data(Qt.UserRole)
            if isinstance(aid, int):
                self.toggle_picked_augment(aid)

    def _on_combo_row_double_clicked(self, row: int, _col: int) -> None:
        it = self.tbl_combos.item(row, 0)
        if it:
            aids = it.data(Qt.UserRole)
            if isinstance(aids, list) and aids:
                for aid in aids:
                    if aid not in self._picked_aug_ids:
                        self.toggle_picked_augment(aid)
                        return

    def _refresh_builds_strip(self) -> None:
        d = self._detail
        if not d:
            self.lbl_spells_skills.setText("")
            self.lbl_start_boots.setText("等待自动检测英雄或手动选择上方英雄...")
            self.lbl_core_combos.setText("")
            self.lbl_synergy_build.hide()
            for ic, name_l, wr_l in self._item_icon_widgets:
                ic.clear()
                name_l.setText("")
                wr_l.setText("")
            return

        sp_txt = " + ".join(d.spells[0].labels) if d.spells else ""
        sk_txt = (
            f"主{d.skill_orders[0].labels[0]}副{d.skill_orders[0].labels[1]}"
            if d.skill_orders and len(d.skill_orders[0].labels) >= 2
            else ""
        )
        self.lbl_spells_skills.setText("  ·  ".join(x for x in (sp_txt, sk_txt) if x))

        parts = []
        if d.starting_items:
            parts.append(f"<b>出门：</b>{' + '.join(d.starting_items[0].labels)}")
        if d.boots:
            parts.append(f"<b>鞋子：</b>{d.boots[0].labels[0]} ({d.boots[0].win_rate*100:.0f}%)")
        self.lbl_start_boots.setText("   |   ".join(parts) or "暂无出门/鞋子统计")

        for idx, (ic, name_l, wr_l) in enumerate(self._item_icon_widgets):
            if idx < len(d.top_items):
                it = d.top_items[idx]
                ic.setToolTip(f"{it.name}\n胜率 {it.win_rate*100:.1f}%  |  登场 {it.pick_rate*100:.1f}%  |  {it.matches:,}场")
                short_name = it.name if len(it.name) <= 5 else (it.name[:4] + "…")
                name_l.setText(short_name)
                name_l.setToolTip(it.name)
                wr_l.setText(f"{it.win_rate*100:.1f}%")
                loaded = False
                if self._icon_cache_dir and it.icon_rel_path:
                    lp = self._icon_cache_dir / it.icon_rel_path.lstrip("/")
                    if lp.exists():
                        pix = QPixmap(str(lp))
                        if not pix.isNull():
                            ic.setPixmap(pix.scaled(38, 38, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                            loaded = True
                if not loaded:
                    ic.setPixmap(QPixmap())
                    ic.setText(it.name[:2])
            else:
                ic.clear()
                ic.setToolTip("")
                name_l.setText("")
                wr_l.setText("")

        if d.two_item_combos:
            top_c = [
                f"{' + '.join(r.labels)} <span style='color:#6EF0A6'>({r.win_rate*100:.1f}%)</span>"
                for r in d.two_item_combos[:2]
            ]
            self.lbl_core_combos.setText("<b>核心两件套：</b>" + "  /  ".join(top_c))
        else:
            self.lbl_core_combos.setText("")

        syn_text = ""
        if self._picked_aug_ids:
            if len(self._picked_aug_ids) >= 2:
                pset = set(self._picked_aug_ids)
                for combo in d.augment_combos:
                    if set(combo.augment_ids).issubset(pset) and combo.builds:
                        b0 = combo.builds[0]
                        syn_text = (
                            f"🔗 已选组合「{' + '.join(combo.augment_names)}」专属配装："
                            f"{' + '.join(b0.item_names[:3])} ({b0.win_rate*100:.1f}%)"
                        )
                        break
            if not syn_text:
                last_aid = self._picked_aug_ids[-1]
                b_list = d.single_aug_builds.get(last_aid)
                if b_list:
                    aname = d.augment_by_id[last_aid].name if last_aid in d.augment_by_id else f"#{last_aid}"
                    syn_text = (
                        f"🎯 「{aname}」专属推荐出装：{' + '.join(b_list[0].item_names[:2])} "
                        f"({b_list[0].win_rate*100:.1f}%)"
                    )

        if syn_text:
            self.lbl_synergy_build.setText(syn_text)
            self.lbl_synergy_build.show()
        else:
            self.lbl_synergy_build.hide()

    def _refresh_tables(self) -> None:
        q = self.search_input.text().strip().lower()
        qf = self._quality_filter

        rows_c = []
        if self._detail:
            for a in self._detail.recommended_augments:
                if qf and a.quality != qf:
                    continue
                if q and q not in a.name.lower() and q not in a.description.lower():
                    continue
                rows_c.append(a)

        self.tbl_champ_augs.setUpdatesEnabled(False)
        try:
            self.tbl_champ_augs.setRowCount(len(rows_c))
            for r, a in enumerate(rows_c):
                g_fg, _, _ = grade_colors(a.grade)
                q_col, _, q_lab = quality_style(a.quality)
                sign = "+" if a.delta_wr >= 0 else ""

                picked_mark = "✓ " if a.id in self._picked_aug_ids else ""
                it_name = QTableWidgetItem(f"{picked_mark}{a.name}")
                it_name.setData(Qt.UserRole, a.id)
                it_name.setToolTip(a.description)
                if picked_mark:
                    it_name.setForeground(QColor("#F7D479"))

                it_q = QTableWidgetItem(q_lab)
                it_q.setForeground(QColor(q_col))
                it_g = QTableWidgetItem(a.grade)
                it_g.setForeground(QColor(g_fg))
                it_wr = QTableWidgetItem(f"{a.win_rate*100:.1f}%")
                it_dl = QTableWidgetItem(f"{sign}{a.delta_wr*100:.1f}%")
                it_dl.setForeground(QColor("#6EF0A6" if a.delta_wr >= 0 else "#FF7D7D"))

                partner_txt = "--"
                if self._detail:
                    syns = self._detail.get_synergies_for(a.id, limit=1)
                    if syns:
                        c0 = syns[0]
                        p_name = next((n for aid, n in zip(c0.augment_ids, c0.augment_names) if aid != a.id), "")
                        if p_name:
                            partner_txt = f"{p_name} ({c0.win_rate*100:.0f}%)"
                it_partner = QTableWidgetItem(partner_txt)
                it_partner.setForeground(QColor("#F0D284"))

                for col, item in enumerate([it_name, it_q, it_g, it_wr, it_dl, it_partner]):
                    if col in (1, 2, 3, 4):
                        item.setTextAlignment(Qt.AlignCenter)
                    self.tbl_champ_augs.setItem(r, col, item)
        finally:
            self.tbl_champ_augs.setUpdatesEnabled(True)

        rows_combo = []
        if self._detail:
            picked_set = set(self._picked_aug_ids)
            for combo in self._detail.augment_combos:
                if qf and qf not in combo.qualities:
                    continue
                combo_label = " + ".join(combo.augment_names)
                if q and q not in combo_label.lower():
                    continue
                matches_picked = bool(picked_set and any(aid in picked_set for aid in combo.augment_ids))
                rows_combo.append((matches_picked, combo))
            rows_combo.sort(
                key=lambda x: (x[0], x[1].matches >= 250, x[1].delta_wr, x[1].win_rate),
                reverse=True,
            )

        rows_combo = rows_combo[:120]
        self.tbl_combos.setUpdatesEnabled(False)
        try:
            self.tbl_combos.setRowCount(len(rows_combo))
            for r, (is_match, combo) in enumerate(rows_combo):
                prefix = "🔗 " if is_match else ""
                it_pair = QTableWidgetItem(f"{prefix}{' + '.join(combo.augment_names)}")
                it_pair.setData(Qt.UserRole, combo.augment_ids)
                if is_match:
                    it_pair.setForeground(QColor("#FFD15C"))

                it_wr = QTableWidgetItem(f"{combo.win_rate*100:.1f}%")
                sign = "+" if combo.delta_wr >= 0 else ""
                it_dl = QTableWidgetItem(f"{sign}{combo.delta_wr*100:.1f}%")
                it_dl.setForeground(QColor("#6EF0A6" if combo.delta_wr >= 0 else "#FF7D7D"))

                build_txt = " + ".join(combo.builds[0].item_names[:3]) if combo.builds else "--"
                it_b = QTableWidgetItem(build_txt)
                it_b.setToolTip(f"样本 {combo.matches:,} 场 | 配套出装：{build_txt}")
                it_b.setForeground(QColor("#A9D8FF"))

                for col, item in enumerate([it_pair, it_wr, it_dl, it_b]):
                    if col in (1, 2):
                        item.setTextAlignment(Qt.AlignCenter)
                    self.tbl_combos.setItem(r, col, item)
        finally:
            self.tbl_combos.setUpdatesEnabled(True)

        rows_g = []
        for a in self._all_augments:
            if qf and a.quality != qf:
                continue
            if q and q not in a.name.lower() and q not in a.clean_desc.lower():
                continue
            rows_g.append(a)

        self.tbl_all_augs.setUpdatesEnabled(False)
        try:
            self.tbl_all_augs.setRowCount(len(rows_g))
            for r, a in enumerate(rows_g):
                g_fg, _, _ = grade_colors(a.grade)
                q_col, _, q_lab = quality_style(a.quality)

                it_name = QTableWidgetItem(a.name)
                it_name.setToolTip(a.clean_desc)
                it_q = QTableWidgetItem(q_lab)
                it_q.setForeground(QColor(q_col))
                it_g = QTableWidgetItem(f"{a.grade} ({a.tier})")
                it_g.setForeground(QColor(g_fg))
                it_wr = QTableWidgetItem(f"{a.win_rate*100:.1f}%")
                it_pr = QTableWidgetItem(f"{a.pick_rate*100:.1f}%")

                for col, item in enumerate([it_name, it_q, it_g, it_wr, it_pr]):
                    if col > 0:
                        item.setTextAlignment(Qt.AlignCenter)
                    self.tbl_all_augs.setItem(r, col, item)
        finally:
            self.tbl_all_augs.setUpdatesEnabled(True)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and event.position().y() <= 46:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None:
            pos = event.globalPosition().toPoint() - self._drag_pos
            self.move(pos)
            self.position_changed.emit(pos.x(), pos.y(), self.height())

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
