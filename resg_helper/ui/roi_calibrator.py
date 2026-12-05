from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from ..config import SlotRect, default_augment_slots, default_augment_slots_4


from .theme import pin_window_topmost


class RoiCalibratorOverlay(QWidget):
    """
    Full-screen interactive overlay allowing users to calibrate BOTH 3-card and 4-card
    augment capture regions for any resolution / aspect ratio / UI scaling.
    """

    saved = Signal(list, list)  # (slots_3, slots_4)

    def __init__(
        self,
        slots_3: List[SlotRect],
        slots_4: List[SlotRect],
        screen_geom: QRect,
        initial_mode: int = 3,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setGeometry(screen_geom)
        self._screen_w = max(1, screen_geom.width())
        self._screen_h = max(1, screen_geom.height())

        s3_src = list(slots_3[:3])
        if len(s3_src) < 3:
            s3_src = default_augment_slots()
        s4_src = list(slots_4[:4])
        if len(s4_src) < 4:
            s4_src = default_augment_slots_4()
        self._rects_3: List[QRect] = [self._norm_to_rect(s) for s in s3_src]
        self._rects_4: List[QRect] = [self._norm_to_rect(s) for s in s4_src]
        self._mode_count: int = 4 if initial_mode == 4 else 3
        self._active_idx: int = -1
        self._drag_mode: str = ""  # "move" | "resize"
        self._drag_offset = QPoint()

        bar = QWidget(self)
        bar.setStyleSheet(
            "background-color: rgba(11, 20, 36, 242); border: 1px solid #C89B3C; border-radius: 8px;"
        )
        hl = QHBoxLayout(bar)
        hl.setContentsMargins(14, 8, 14, 8)
        hl.setSpacing(8)

        hint = QLabel("拖动金框对齐局内海克斯卡牌，右下角缩放（ESC 取消）")
        hint.setStyleSheet("color: #F0E6D2; font-weight: 700; border: none; background: transparent;")
        hl.addWidget(hint)

        self.btn_mode_3 = QPushButton("3张卡位")
        self.btn_mode_3.setCheckable(True)
        self.btn_mode_3.clicked.connect(lambda: self._switch_mode(3))
        hl.addWidget(self.btn_mode_3)

        self.btn_mode_4 = QPushButton("4张卡位")
        self.btn_mode_4.setCheckable(True)
        self.btn_mode_4.clicked.connect(lambda: self._switch_mode(4))
        hl.addWidget(self.btn_mode_4)

        btn_reset = QPushButton("恢复当前默认 16:9")
        btn_reset.clicked.connect(self._reset_defaults)
        hl.addWidget(btn_reset)

        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.close)
        hl.addWidget(btn_cancel)

        btn_save = QPushButton("保存全部校准")
        btn_save.setObjectName("GoldPrimaryBtn")
        btn_save.clicked.connect(self._save_and_close)
        hl.addWidget(btn_save)

        bar.adjustSize()
        bar.move((self._screen_w - bar.width()) // 2, 22)
        self._bar = bar
        self._sync_mode_buttons()

    @property
    def _rects(self) -> List[QRect]:
        return self._rects_4 if self._mode_count == 4 else self._rects_3

    def _switch_mode(self, count: int) -> None:
        self._mode_count = 4 if count == 4 else 3
        self._active_idx = -1
        self._sync_mode_buttons()
        self.update()

    def _sync_mode_buttons(self) -> None:
        self.btn_mode_3.setChecked(self._mode_count == 3)
        self.btn_mode_4.setChecked(self._mode_count == 4)

    def _norm_to_rect(self, s: SlotRect) -> QRect:
        return QRect(
            int(s.x * self._screen_w),
            int(s.y * self._screen_h),
            max(110, int(s.w * self._screen_w)),
            max(100, int(s.h * self._screen_h)),
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        pin_window_topmost(self, no_activate=False)

    def _rect_to_norm(self, r: QRect) -> SlotRect:
        x = max(0.0, min(0.95, r.x() / self._screen_w))
        y = max(0.0, min(0.95, r.y() / self._screen_h))
        w = max(0.05, min(1.0 - x, r.width() / self._screen_w))
        h = max(0.05, min(1.0 - y, r.height() / self._screen_h))
        return SlotRect(
            x=round(x, 4),
            y=round(y, 4),
            w=round(w, 4),
            h=round(h, 4),
        )

    def _reset_defaults(self) -> None:
        if self._mode_count == 4:
            self._rects_4 = [self._norm_to_rect(s) for s in default_augment_slots_4()]
        else:
            self._rects_3 = [self._norm_to_rect(s) for s in default_augment_slots()]
        self.update()

    def _save_and_close(self) -> None:
        s3 = [self._rect_to_norm(r) for r in self._rects_3]
        s4 = [self._rect_to_norm(r) for r in self._rects_4]
        self.saved.emit(s3, s4)
        self.close()

    def _handle_rect(self, r: QRect) -> QRect:
        return QRect(r.right() - 18, r.bottom() - 18, 20, 20)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(6, 12, 22, 135))

        rects = self._rects
        for i, r in enumerate(rects):
            p.fillRect(r, QColor(200, 155, 60, 38))
            pen = QPen(QColor("#F0C75E"), 2.5)
            p.setPen(pen)
            p.drawRect(r)

            band_top = r.top() + int(r.height() * 0.12)
            band_bot = r.top() + int(r.height() * 0.72)
            dash_pen = QPen(QColor(89, 199, 255, 190), 1.5, Qt.DashLine)
            p.setPen(dash_pen)
            p.drawRect(QRect(r.left() + 4, band_top, r.width() - 8, band_bot - band_top))

            p.setPen(QColor("#FFF3D0"))
            p.setFont(QFont("Microsoft YaHei UI", 13, QFont.Bold))
            p.drawText(
                r.adjusted(8, 10, -8, -10),
                Qt.AlignTop | Qt.AlignHCenter,
                f"{self._mode_count}卡模式 · 卡位 {i + 1}",
            )
            p.setFont(QFont("Microsoft YaHei UI", 10))
            p.setPen(QColor("#A9D8FF"))
            p.drawText(
                r.adjusted(8, 36, -8, -10),
                Qt.AlignTop | Qt.AlignHCenter,
                "虚线区优先识别标题文字",
            )

            hr = self._handle_rect(r)
            p.fillRect(hr, QColor("#F0C75E"))
            p.setPen(QColor("#09111E"))
            p.drawRect(hr)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        pos = event.position().toPoint()
        rects = self._rects
        for i in range(len(rects) - 1, -1, -1):
            r = rects[i]
            if self._handle_rect(r).contains(pos):
                self._active_idx = i
                self._drag_mode = "resize"
                return
            if r.contains(pos):
                self._active_idx = i
                self._drag_mode = "move"
                self._drag_offset = pos - r.topLeft()
                return

    def mouseMoveEvent(self, event) -> None:
        if self._active_idx < 0:
            return
        pos = event.position().toPoint()
        rects = self._rects
        r = QRect(rects[self._active_idx])
        if self._drag_mode == "move":
            nx = max(0, min(self._screen_w - r.width(), pos.x() - self._drag_offset.x()))
            ny = max(0, min(self._screen_h - r.height(), pos.y() - self._drag_offset.y()))
            r.moveTopLeft(QPoint(nx, ny))
        elif self._drag_mode == "resize":
            nw = max(110, min(self._screen_w - r.x(), pos.x() - r.x()))
            nh = max(100, min(self._screen_h - r.y(), pos.y() - r.y()))
            r.setSize(QRect(0, 0, nw, nh).size())
        rects[self._active_idx] = r
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        self._active_idx = -1
        self._drag_mode = ""

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.close()
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self._save_and_close()
