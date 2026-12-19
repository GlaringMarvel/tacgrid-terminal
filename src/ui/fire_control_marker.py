"""火控指定点：固定屏幕尺寸的空心四角框。

职责: 判定 8111 的 SPI(point_of_interest) 并画空心四角框; 有火控点时由 map_view 每秒红/黑闪烁。
输入/输出: is_fire_control(MapObj) → bool; set_red() 只切描边颜色, 不重建图元。
被谁调用: ui/map_view.py 的对象分类、_add_fire_control() 与闪烁定时器 _blink_fire_control()。
注意: 几何按屏幕像素写且无视变换, 缩放地图大小不变; 黑底+彩色两层描边保证任何底图上都看得清。
"""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsItemGroup, QGraphicsPathItem


def is_fire_control(obj) -> bool:
    """8111 实测 SPI 的 type/icon 均为 point_of_interest。"""
    return not obj.is_segment and not obj.is_player and any(
        (value or "").strip().lower() == "point_of_interest"
        for value in (obj.type, obj.icon)
    )


class FireControlMarker(QGraphicsItemGroup):
    """固定屏幕像素的四角框; set_red() 只换彩色那层描边, 图元与几何都不动。"""
    def __init__(self, red: bool = True):
        super().__init__()
        self.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
        self.setData(0, "fire_control")
        path = QPainterPath()
        for x, y in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
            path.moveTo(x * 10, y * 18)
            path.lineTo(x * 18, y * 18)
            path.lineTo(x * 18, y * 10)
        for width in (3.0, 1.4):
            item = QGraphicsPathItem(path)
            pen = QPen(QColor("#101010"), width)
            pen.setCapStyle(Qt.FlatCap)
            pen.setJoinStyle(Qt.MiterJoin)
            item.setPen(pen)
            item.setBrush(Qt.NoBrush)
            self.addToGroup(item)
        self._ink = item
        self.set_red(red)

    def set_red(self, red: bool) -> None:
        pen = self._ink.pen()
        pen.setColor(QColor("#d93832" if red else "#101010"))
        self._ink.setPen(pen)
