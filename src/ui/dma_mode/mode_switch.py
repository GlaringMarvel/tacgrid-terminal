"""数据链模式开关：主窗口顶部昵称行里的自绘轨道式拨动开关。

职责:
    提供一个只表示“普通模式 / 数据链模式”两态的轨道式开关控件 DmaSwitch。
    关闭 = 灰轨道 + 圆点在左；打开 = 琥珀色轨道 + 圆点在右。
    控件本身不带文字，用途靠 tooltip 与无障碍名说明。
输入输出:
    构造入参 parent(可空)；状态用 Qt 标准的 setChecked()/isChecked()/toggled 信号，
    与普通 QAbstractButton 一致。调用方（controller.py）通过 toggled 信号落盘并显隐按钮行。
被谁调用:
    src/ui/dma_mode/controller.py 创建，放在原“点赞与反馈”按钮的位置；
    其余界面不直接引用本控件。
注意:
    * 颜色全部取 src/ui/theme.py 的色板常量，不写死色值，换主题时自动跟随。
    * 尺寸默认 46×22；改大小改下面的 _PREFERRED_SIZE 即可（绘制按控件实际尺寸算）。
    * 这是“轨道式”开关，默认不带独立图标。想给开关加/换图标时，
      只需在 _paint_icon() 里用传入的 QPainter 画图形（该函数已有示例说明）。
    * 本功能只做中文界面，文案直接写中文，不走 i18n.tr()。
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QSizePolicy

from .. import theme

# 控件建议尺寸（宽, 高）；改大小只改这一处
_PREFERRED_SIZE = (46, 22)
# 轨道高度与圆点直径：圆点直径 = 轨道高度 - 2 * _KNOB_MARGIN
_TRACK_HEIGHT = 18
_KNOB_MARGIN = 2


class DmaSwitch(QAbstractButton):
    """两态轨道开关：checked = 数据链模式开启，unchecked = 普通模式。

    为什么用 QAbstractButton 而不是 QCheckBox/QPushButton:
        QCheckBox 的指示器在全局 QSS 里已有样式，叠一层自绘容易互相干扰；
        QAbstractButton 只提供 checkable/键盘空格/toggled 语义，外观完全由本类绘制。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(False)                      # 默认关闭 = 普通模式
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 显式给键盘焦点（空格键切态由 QAbstractButton 自带逻辑处理）
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedSize(*_PREFERRED_SIZE)
        self._sync_tooltip()
        self.toggled.connect(self._sync_tooltip)

    # ---------------------------------------------------------------- 基础接口
    def sizeHint(self) -> QSize:
        """布局按这个尺寸给位置；控件本身是 Fixed，通常以 setFixedSize 为准。"""
        return QSize(*_PREFERRED_SIZE)

    def _sync_tooltip(self, *_args) -> None:
        """状态一变就更新悬停提示与无障碍名（读屏软件会读 accessibleName）。"""
        if self.isChecked():
            text = "数据链模式：已开启（点击关闭，回到普通模式）"
        else:
            text = "数据链模式：已关闭（点击开启）"
        self.setToolTip(text)
        self.setAccessibleName(text)

    # ---------------------------------------------------------------- 鼠标/悬停
    def enterEvent(self, event) -> None:
        """悬停时重绘一次，让轨道边框有高亮反馈。"""
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)

    # ---------------------------------------------------------------- 绘制
    def paintEvent(self, event) -> None:
        """自绘轨道 + 圆点 + 焦点圈；不调用基类绘制（基类会画按钮底/文字）。"""
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        checked = self.isChecked()

        # 轨道: 左右各留 1px，垂直居中
        track = QRectF(1.0, (self.height() - _TRACK_HEIGHT) / 2.0,
                       self.width() - 2.0, _TRACK_HEIGHT)
        radius = _TRACK_HEIGHT / 2.0
        if checked:
            track_fill = theme.ACCENT if enabled else theme.BORDER
            track_border = track_fill
        else:
            track_fill = theme.RAISED if enabled else theme.PANEL
            track_border = theme.ACCENT if (enabled and self.underMouse()) else theme.BORDER
        p.setPen(QPen(QColor(track_border), 1.0))
        p.setBrush(QColor(track_fill))
        p.drawRoundedRect(track, radius, radius)

        # 圆点: 开=右，关=左；开启时用深底圆点在琥珀轨道上更醒目
        diameter = _TRACK_HEIGHT - 2 * _KNOB_MARGIN
        center_y = track.center().y()
        if checked:
            center_x = track.right() - _KNOB_MARGIN - diameter / 2.0
            knob_color = theme.BG
        else:
            center_x = track.left() + _KNOB_MARGIN + diameter / 2.0
            knob_color = theme.DIM if enabled else theme.BORDER
        knob = QRectF(center_x - diameter / 2.0, center_y - diameter / 2.0,
                      diameter, diameter)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(knob_color))
        p.drawEllipse(knob)

        # 可选的开关图标：默认什么都不画；加图标改 _paint_icon 即可
        self._paint_icon(p, knob)

        # 键盘焦点圈：虚线，不抢视觉
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT), 1.0, Qt.PenStyle.DotLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        p.end()

    def _paint_icon(self, painter: QPainter, knob: QRectF) -> None:
        """开关图标绘制入口（默认不画图标）。

        用户当前选择的是“轨道式开关”，所以这里留空。以后想加/换图标时，在这里画即可，
        坐标系就是控件像素坐标，圆点矩形 knob 拿来居中很方便。示例（画一条简单的链节）:

            from PySide6.QtGui import QPainterPath
            pen = QPen(QColor(theme.ACCENT), 1.2)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(knob.adjusted(4, 4, -4, -4))

        也可以把图标画在轨道左侧（坐标用 track 相关值），改动只影响本控件外观。
        """
        return
