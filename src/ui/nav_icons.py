"""侧栏入口的手绘线性图标：直接用矢量路径绘制，随 DPI 缩放。

职责: NavButton(QPushButton) 在 paintEvent 里按 symbol 字符串画 24×24 线性图标, 并可叠一个状态圆点。
输入/输出: 构造入参 (symbol, label); symbol 是固定枚举(panels/map/vehicle/library/phone/back/like), 无返回值。
被谁调用: MainWindow 建侧栏导航、返回与点赞按钮; 本文件只管外观, 点击行为由调用方 connect()。
注意: 图标坐标固定按 24×24 画再平移到按钮中心, 不随按钮尺寸拉伸; symbol 拼错只会不画图标, 不报错。
"""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QPushButton, QSizePolicy

from . import theme


class NavButton(QPushButton):
    """侧栏导航按钮: 自绘矢量图标, 按钮上没有文字; 圆形指示点表示该入口有状态(如手机镜像在运行)。"""

    def __init__(self, symbol: str, label: str, parent=None):
        super().__init__(parent)
        self.symbol = symbol
        self.indicator = False
        self.setProperty("sidebarNav", True)
        self.setCheckable(True)
        self.setFixedHeight(40)
        self.setMinimumWidth(38)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_label(label)

    def sizeHint(self):
        return QSize(46, 40)

    def set_label(self, label):
        """按钮不显示文字, label 只进无障碍名和 tooltip(供读屏/悬停识别)。"""
        self.setAccessibleName(label)
        self.setToolTip(label)

    def set_indicator(self, on):
        """开关右上角指示圆点; 值没变就不重绘。"""
        if self.indicator != bool(on):
            self.indicator = bool(on)
            self.update()

    def paintEvent(self, event):
        """先让 QPushButton 画背景/焦点, 再叠自绘图标; 选中用 ACCENT、禁用用 DIM, 其余正文色。"""
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = theme.DIM if not self.isEnabled() else theme.ACCENT if self.isChecked() else theme.TEXT
        p.setPen(QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        # 下面所有坐标都按 24×24 画布写, 这里只做居中平移, 不缩放
        p.translate(self.width() / 2 - 12, self.height() / 2 - 12)
        if self.symbol == "panels":
            p.drawRoundedRect(QRectF(3, 3, 18, 18), 2, 2)
            p.drawLine(14, 3, 14, 21)
            p.drawLine(14, 9, 21, 9)
            p.drawLine(14, 15, 21, 15)
        elif self.symbol == "map":
            p.drawPolyline(QPolygonF([QPointF(3, 5), QPointF(9, 3), QPointF(15, 6),
                                      QPointF(21, 3), QPointF(21, 19), QPointF(15, 22),
                                      QPointF(9, 19), QPointF(3, 21), QPointF(3, 5)]))
            p.drawLine(9, 3, 9, 19)
            p.drawLine(15, 6, 15, 22)
        elif self.symbol == "vehicle":
            p.drawEllipse(QRectF(3, 3, 18, 18))
            p.drawLine(6, 8, 8, 9)
            p.drawLine(12, 5, 12, 7)
            p.drawLine(18, 8, 16, 9)
            p.drawLine(12, 13, 16, 9)
            p.drawEllipse(QRectF(11, 12, 2, 2))
            p.drawLine(8, 17, 16, 17)
        elif self.symbol == "library":
            p.drawRoundedRect(QRectF(3, 3, 16, 15), 2, 2)
            p.drawPolyline(QPolygonF([QPointF(7, 21), QPointF(22, 21), QPointF(22, 7)]))
            p.drawPolyline(QPolygonF([QPointF(5, 15), QPointF(9, 10), QPointF(12, 13),
                                      QPointF(15, 9), QPointF(17, 12)]))
            p.drawEllipse(QRectF(6, 6, 2, 2))
        elif self.symbol == "phone":
            p.drawRoundedRect(QRectF(6, 2, 12, 20), 2, 2)
            p.drawLine(10, 5, 14, 5)
            p.drawLine(11, 19, 13, 19)
        elif self.symbol == "back":
            p.drawLine(5, 12, 20, 12)
            p.drawPolyline(QPolygonF([QPointF(11, 6), QPointF(5, 12), QPointF(11, 18)]))
        elif self.symbol == "like":
            p.drawRoundedRect(QRectF(3, 10, 4, 10), 1, 1)
            thumb = QPainterPath(QPointF(7, 11))
            thumb.lineTo(11, 5)
            thumb.cubicTo(13, 2, 16, 4, 15, 7)
            thumb.lineTo(14, 10)
            thumb.lineTo(19, 10)
            thumb.quadTo(21, 10, 21, 12)
            thumb.lineTo(20, 18)
            thumb.quadTo(19.5, 20, 17.5, 20)
            thumb.lineTo(9, 20)
            thumb.lineTo(7, 19)
            p.drawPath(thumb)
        if self.indicator:
            # 青绿小点画在右上角(18,1)处, 与图标同坐标系; 只有调用方 set_indicator(True) 才出现
            p.setPen(QPen(QColor(theme.PANEL), 1.5))
            p.setBrush(QColor(theme.OK))
            p.drawEllipse(QRectF(18, 1, 6, 6))
        p.end()
