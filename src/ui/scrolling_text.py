"""单行名称超出可用宽度时滚动，两端各停留一秒。

职责: 计算"停 1 秒 → 匀速滚到头 → 再停 1 秒 → 循环"的横向偏移, 并提供一帧的裁剪绘制。
输入/输出: scroll_offset(overflow 像素, elapsed 秒) → 像素偏移; draw_scrolling_text() 画一帧并返回是否在滚。
被谁调用: ScrollingLabel 的 paintEvent, 以及 roster_panel 自绘列表行时复用同一套偏移逻辑。
注意: 时间基准由调用方给(monotonic 秒), 重绘不重置位置; 只有 setText()/showEvent() 才从头开始。
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPainter, QPalette
from PySide6.QtWidgets import QFrame, QLabel


FRAME_MS = 33                               # 约 30fps: 只用于滚动位移, 再高没有意义还费电
_PIXELS_PER_SECOND = 52
_PAUSE_SECONDS = 1


def scroll_offset(overflow: int, elapsed: float) -> int:
    """溢出 overflow 像素时的横向偏移(整数像素); 周期 = 滚动耗时 + 两端各 1 秒。"""
    if overflow <= 0:
        return 0
    travel = overflow / _PIXELS_PER_SECOND
    phase = elapsed % (travel + 2 * _PAUSE_SECONDS)
    return round(min(overflow, max(0, phase - _PAUSE_SECONDS) * _PIXELS_PER_SECOND))


def draw_scrolling_text(painter, area, text: str, width: int, started: float) -> bool:
    """在 area 内裁剪绘制滚动文本, started 是滚动起点(monotonic 秒)。

    返回 True = 文字超宽、确实在滚动(调用方据此决定是否继续定时刷新)。
    """
    if area.isEmpty():
        return False
    overflow = width - area.width()
    offset = scroll_offset(overflow, time.monotonic() - started)
    painter.save()
    painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
    painter.drawText(area.adjusted(-offset, 0, max(0, overflow) - offset, 0),
                     Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
    painter.restore()
    return overflow > 0


class ScrollingLabel(QLabel):
    def __init__(self, parent=None, *, fixed_prefix: str = ""):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._fixed_prefix = fixed_prefix
        self._started = time.monotonic()
        self._timer = QTimer(self, singleShot=True, interval=FRAME_MS)
        self._timer.timeout.connect(self.update)

    def setText(self, text: str) -> None:
        if text != self.text():
            # 文字变了就从头滚, 否则新名称会从上一段文字的半截位置开始
            self._started = time.monotonic()
        super().setText(text)

    def showEvent(self, event) -> None:
        self._started = time.monotonic()
        super().showEvent(event)

    def paintEvent(self, event) -> None:
        area = self.contentsRect().adjusted(self.margin(), 0, -self.margin(), 0)
        text = self.text()
        width = self.fontMetrics().horizontalAdvance(text)
        if area.isEmpty() or width <= area.width():
            super().paintEvent(event)
            return
        # 背景用 QFrame 的画法: 若调 QLabel.paintEvent 会把静态文字也画一遍, 与滚动文字重影
        QFrame.paintEvent(self, event)
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        if self._fixed_prefix and text.startswith(self._fixed_prefix):
            # 固定前缀(如"我：")不滚动: 单独画在左边, 再把滚动区右移
            prefix_width = self.fontMetrics().horizontalAdvance(self._fixed_prefix)
            painter.save()
            painter.setClipRect(area, Qt.ClipOperation.IntersectClip)
            painter.drawText(area, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._fixed_prefix)
            painter.restore()
            area.setLeft(area.left() + prefix_width)
            text = text[len(self._fixed_prefix):]
            width = self.fontMetrics().horizontalAdvance(text)
        draw_scrolling_text(painter, area, text, width, self._started)
        painter.end()
        if not self._timer.isActive():
            # 只有超宽分支才走到这里: 文字短时永远不启动 30fps 定时器
            self._timer.start()
