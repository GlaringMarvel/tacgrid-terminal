"""Shared drawing for tactical areas on the map and in share previews.

职责: 区域几何的唯一绘制口径: area_path() 把归一化几何转成场景路径, AreaItem 管地图上的图元与样式。
输入/输出: 输入 Area(归一化几何) + 底图像素尺寸; 输出可直接 addItem 的 QGraphicsPathItem。
被谁调用: map_view 重建/粘贴区域; share_scheme 的导入预览; area_editor 借 area_path/area_style 画草稿。
注意: 归一化坐标 (cx, cy) 乘底图宽高才是像素; 圆半径按短边归一化, 与 store.areas 一致。
"""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsItem, QGraphicsPathItem

from ..i18n import tr
from ..store.areas import AREA_TYPES
from ..store.models import MARKER_TYPES


def area_path(shape, geometry, width, height):
    """shape='circle' 时 geometry=(cx,cy,r), 否则是顶点序列; 少于 3 个顶点不闭合(用于绘制中的折线)。"""
    path = QPainterPath()
    if shape == "circle":
        x, y, radius = geometry
        # 半径以底图短边为基准, 与 Area 里 radius / image short side 的存储口径一致
        radius *= min(width, height)
        path.addEllipse(QPointF(x * width, y * height), radius, radius)
    elif geometry:
        x, y = geometry[0]
        path.moveTo(x * width, y * height)
        for x, y in geometry[1:]:
            path.lineTo(x * width, y * height)
        # 至少 3 点才闭合: 2 点是绘制中的折线, 不能当成面
        if len(geometry) >= 3:
            path.closeSubpath()
    return path


class AreaItem(QGraphicsPathItem):
    def __init__(self, area, width, height, *, selectable=False):
        """地图上的区域图元; 默认不可选, 编辑态由 map_view 传 selectable=True。"""
        super().__init__()
        self.area = area
        self.setZValue(1)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, selectable)
        self.setToolTip(tr(AREA_TYPES[area.type]))
        self.layout_on_map(width, height)

    def layout_on_map(self, width, height):
        """按底图尺寸重建完整轮廓, 显示路径裁到地图矩形内(圆可以画到图外)。"""
        self._map_rect = QRectF(0, 0, width, height)
        self._outline = area_path(self.area.shape, self.area.geometry, width, height)
        # 显示路径裁到地图内; _outline 保留完整轮廓供命中判定与边界重画用
        map_path = QPainterPath()
        map_path.addRect(self._map_rect)
        self.setPath(self._outline.intersected(map_path))

    def paint(self, painter, option, widget=None):
        self.paint_area(painter)

    def boundary_near(self, rect):
        """判断场景矩形(玩家附近的取景框)是否擦到区域边界; 用于"只重画身边边界"的优化。"""
        return (self._outline.controlPointRect().intersects(rect)
                and self._outline.intersects(rect) and not self._outline.contains(rect))

    def paint_area(self, painter, *, boundary_only=False):
        """画区域; boundary_only=True 时只描边不填充(近处边界覆盖层用)。"""
        painter.save()
        # 再裁一次: 完整轮廓可能伸出地图, 不能画到画布外
        painter.setClipRect(self._map_rect, Qt.ClipOperation.IntersectClip)
        pen, brush = area_style(self.area.type, highlighted=self.isSelected())
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush if boundary_only else brush)
        painter.drawPath(self._outline)
        painter.restore()


class AreaBoundaryOverlay(QGraphicsItem):
    """Redraw only the boundary strokes within the player's immediate screen area."""

    def __init__(self):
        super().__init__()
        self._rect = QRectF()
        self._areas = ()
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.hide()

    def show_boundaries(self, rect, areas):
        """更新近处边界层; 相同 rect/区域集合直接跳过, 避免每帧重绘。"""
        areas = tuple(areas)
        if not areas:
            self.hide()
            self._areas = ()
            return
        # 每帧都会调到这里: 位置和区域集合都没变就别重绘
        if rect == self._rect and areas == self._areas:
            return
        if rect != self._rect:
            # 改 boundingRect 前必须通知场景, 否则索引里会留着旧包围盒
            self.prepareGeometryChange()
            self._rect = rect
        self._areas = areas
        self.show()
        self.update()

    def boundingRect(self):
        return self._rect

    def shape(self):
        return QPainterPath()  # 装饰图层不拦截标注的点击、拖动或右键菜单。

    def paint(self, painter, option, widget=None):
        painter.save()
        painter.setClipRect(self._rect, Qt.ClipOperation.IntersectClip)
        for area in self._areas:
            area.paint_area(painter, boundary_only=True)
        painter.restore()


def area_style(kind, *, highlighted=False):
    """按区域类型取 MARKER_TYPES 主色: 出生区用虚线, 高亮时线更粗、填充更实。"""
    color = QColor(MARKER_TYPES[kind][1])
    # 出生区用虚线: 一眼区分"可绑定任务的出生区"和其他战术区
    pen = QPen(color, 3 if highlighted else 2,
               Qt.PenStyle.DashLine if kind == "rally" else Qt.PenStyle.SolidLine)
    pen.setCosmetic(True)
    color.setAlpha(66 if highlighted else 36)
    return pen, QBrush(color)
