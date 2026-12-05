from __future__ import annotations

from typing import List, Optional, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ..config import SlotRect
from ..resg_api import AugmentEval
from .theme import grade_colors, make_window_click_through, quality_style


class AugmentOverlayCard(QFrame):
    """Single Hextech rating badge rendered over an augment card slot (supports synergy & build hints)."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 8)
        layout.setSpacing(3)

        top_row = QHBoxLayout()
        top_row.setSpacing(5)
        self.lbl_tag = QLabel("")
        self.lbl_tag.setStyleSheet("font-size: 11px; font-weight: 700; padding: 2px 6px; border-radius: 4px;")
        self.lbl_best = QLabel("★ 最佳")
        self.lbl_best.setStyleSheet(
            "background: #C89B3C; color: #09111E; font-size: 11px; font-weight: 800; "
            "padding: 2px 6px; border-radius: 4px;"
        )
        self.lbl_best.hide()
        top_row.addWidget(self.lbl_tag)
        top_row.addStretch(1)
        top_row.addWidget(self.lbl_best)
        layout.addLayout(top_row)

        self.lbl_name = QLabel("")
        self.lbl_name.setAlignment(Qt.AlignCenter)
        self.lbl_name.setStyleSheet("color: #F6EFE2; font-size: 14px; font-weight: 800; background: transparent;")
        layout.addWidget(self.lbl_name)

        self.lbl_grade = QLabel("")
        self.lbl_grade.setAlignment(Qt.AlignCenter)
        self.lbl_grade.setFont(QFont("Microsoft YaHei UI", 22, QFont.Black))
        layout.addWidget(self.lbl_grade)

        self.lbl_stats = QLabel("")
        self.lbl_stats.setAlignment(Qt.AlignCenter)
        self.lbl_stats.setStyleSheet("color: #D7E5F7; font-size: 12px; font-weight: 600; background: transparent;")
        layout.addWidget(self.lbl_stats)

        self.lbl_synergy = QLabel("")
        self.lbl_synergy.setAlignment(Qt.AlignCenter)
        self.lbl_synergy.setWordWrap(True)
        self.lbl_synergy.setStyleSheet(
            "color: #F7D479; font-size: 11px; font-weight: 700; "
            "background: rgba(200, 155, 60, 0.14); border-radius: 4px; padding: 2px 5px;"
        )
        self.lbl_synergy.hide()
        layout.addWidget(self.lbl_synergy)

        self.lbl_items = QLabel("")
        self.lbl_items.setAlignment(Qt.AlignCenter)
        self.lbl_items.setWordWrap(True)
        self.lbl_items.setStyleSheet("color: #9BD8FF; font-size: 11px; background: transparent;")
        self.lbl_items.hide()
        layout.addWidget(self.lbl_items)

    def set_eval(self, ev: AugmentEval, is_best: bool = False) -> None:
        g_fg, g_bg, g_border = grade_colors(ev.grade)
        q_border, _q_glow, q_label = quality_style(ev.quality)

        border_col = "#FFD15C" if is_best else q_border
        border_w = "2px" if is_best else "1.5px"
        self.setStyleSheet(
            f"AugmentOverlayCard {{"
            f"  background-color: rgba(10, 18, 32, 236);"
            f"  border: {border_w} solid {border_col};"
            f"  border-radius: 10px;"
            f"}}"
        )

        self.lbl_tag.setText(f"{q_label} · {ev.tier_label}")
        self.lbl_tag.setStyleSheet(
            f"background-color: {g_bg}; color: {g_fg}; border: 1px solid {g_border};"
            f"font-size: 11px; font-weight: 700; padding: 2px 6px; border-radius: 4px;"
        )
        self.lbl_best.setVisible(is_best)

        self.lbl_name.setText(ev.name)
        self.lbl_grade.setText(f"‹ {ev.grade} ›")
        self.lbl_grade.setStyleSheet(f"color: {g_fg}; background: transparent; letter-spacing: 2px;")

        wr_pct = ev.win_rate * 100.0
        pr_pct = ev.pick_rate * 100.0
        if ev.delta_wr is not None:
            sign = "+" if ev.delta_wr >= 0 else ""
            dl_pct = ev.delta_wr * 100.0
            dl_color = "#6EF0A6" if ev.delta_wr >= 0 else "#FF7D7D"
            self.lbl_stats.setText(
                f"胜率 <b>{wr_pct:.1f}%</b> "
                f"<span style='color:{dl_color}'>({sign}{dl_pct:.1f}%)</span> · 选 {pr_pct:.1f}%"
            )
        else:
            self.lbl_stats.setText(f"胜率 <b>{wr_pct:.1f}%</b> · 选取 {pr_pct:.1f}%")

        if ev.synergy_hint:
            self.lbl_synergy.setText(f"🔗 {ev.synergy_hint}")
            self.lbl_synergy.show()
        else:
            self.lbl_synergy.hide()

        if ev.paired_items_hint:
            self.lbl_items.setText(ev.paired_items_hint)
            self.lbl_items.show()
        else:
            self.lbl_items.hide()


class AugmentOverlayWindow(QWidget):
    """
    Full-monitor frameless click-through transparent overlay.
    Dynamically renders 1 to 4 Hextech rating banners above the active augment cards.
    """

    def __init__(self, opacity: float = 0.94, auto_hide_seconds: int = 12) -> None:
        super().__init__(None)
        self._auto_hide_ms = max(3, auto_hide_seconds) * 1000
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
            | Qt.WindowTransparentForInput
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowOpacity(opacity)

        # Support up to 4 augment cards simultaneously
        self._cards = [AugmentOverlayCard(self) for _ in range(4)]
        for c in self._cards:
            c.hide()

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide_overlay)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        make_window_click_through(self)

    def set_opacity_value(self, opacity: float) -> None:
        self.setWindowOpacity(max(0.35, min(1.0, opacity)))

    def set_auto_hide_seconds(self, seconds: int) -> None:
        self._auto_hide_ms = max(3, seconds) * 1000

    def display_results(
        self,
        evals: List[Optional[AugmentEval]],
        slots: List[SlotRect],
        monitor_geom: Tuple[int, int, int, int],
        auto_hide: bool = True,
    ) -> None:
        mon_left, mon_top, mon_w, mon_h = monitor_geom
        self.setGeometry(mon_left, mon_top, mon_w, mon_h)

        count = min(4, len(slots))
        best_idx = -1
        best_metric = -999.0
        for i in range(count):
            ev = evals[i] if i < len(evals) else None
            if ev is None:
                continue
            metric = ev.delta_wr if ev.delta_wr is not None else (ev.win_rate - 0.5)
            if metric > best_metric:
                best_metric = metric
                best_idx = i

        any_shown = False
        for i in range(4):
            card = self._cards[i]
            ev = evals[i] if i < len(evals) and i < count else None
            if ev is None:
                card.hide()
                continue

            slot = slots[i]
            sx = int(slot.x * mon_w)
            sy = int(slot.y * mon_h)
            max_card_w = max(160, int(mon_w / max(count, 1)) - 12)
            min_card_w = min(210, max_card_w)
            sw = max(min_card_w, min(max_card_w, int(slot.w * mon_w)))
            sh = int(slot.h * mon_h)

            has_extra = bool(ev.synergy_hint or ev.paired_items_hint)
            card_h = 166 if (ev.synergy_hint and ev.paired_items_hint) else (148 if has_extra else 128)

            # Center overlay card horizontally over the slot when width was clamped
            cx = sx + (int(slot.w * mon_w) - sw) // 2
            cx = max(8, min(mon_w - sw - 8, cx))
            cy = sy - card_h - 10
            if cy < 12:
                cy = min(mon_h - card_h - 12, sy + sh + 10)

            card.set_eval(ev, is_best=(i == best_idx))
            card.setGeometry(cx, cy, sw, card_h)
            card.show()
            any_shown = True

        if any_shown:
            self.show()
            self.raise_()
            make_window_click_through(self)
            if auto_hide:
                self._hide_timer.start(self._auto_hide_ms)
            else:
                self._hide_timer.stop()
        else:
            self.hide_overlay()

    def hide_overlay(self) -> None:
        self._hide_timer.stop()
        for c in self._cards:
            c.hide()
        self.hide()
