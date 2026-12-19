"""Directional links shared by the tactical map and the import preview.

职责: 把方案里的 PathLink 画成带方向的箭标/路线图元; 双向连接合成一对外观同步的 item。
输入/输出: 输入两端点(场景像素坐标)与两端标点类型; 输出 QGraphicsPathItem, layout(zoom) 时重排箭标。
被谁调用: map_view._redraw_paths() 画地图连线; share_scheme 的导入预览画同一套连线。
注意: 字形按**屏幕像素**设计, 再按 1/zoom 缩放进场景; 缩放后必须重新 layout(), 否则粗细/长度失真。
"""
import math
from collections import defaultdict, deque

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import QGraphicsPathItem

from ..i18n import tr
from ..store.models import MARKER_TYPES


# ---- 区块：连线配对 ----
def visible_link_pairs(links):
    """Pair enabled opposite directions without changing the stored links.

    返回 [[正向链接, 反向链接或 None], ...]; 只决定怎么画, 不改 models 里存的数据。
    """
    groups = []
    pending = defaultdict(deque)
    for link in links:
        if not link.enabled:
            continue
        opposite = (link.to_id, link.from_id)
        # 反向链接已在等待就并成一对; 否则先挂起, 等它的反向链接来配
        if link.from_id != link.to_id and pending[opposite]:
            pending[opposite].popleft()[1] = link
        else:
            group = [link, None]
            groups.append(group)
            pending[(link.from_id, link.to_id)].append(group)
    return groups


# ---- 区块：连线图元 ----
class SchemePathItem(QGraphicsPathItem):
    def __init__(self, link, start, end, source_type, target_type, reverse_link=None):
        """构造单向图元; reverse_link 非空时递归建成对向 item 并挂在本 item 下面。"""
        super().__init__()
        self._link = link
        self._start = start
        self._end = end
        self._bounds = (min(start.x(), end.x()), min(start.y(), end.y()),
                        max(start.x(), end.x()), max(start.y(), end.y()))
        self._fill_opacity = 1.0
        self.reverse_item = None
        if reverse_link is not None:
            self.reverse_item = SchemePathItem(reverse_link, end, start, target_type, source_type)
            # 挂成子 item: 删除/移动父 item 时子项自动跟随, 不用两处维护
            self.reverse_item.setParentItem(self)
            self.reverse_item._pair_item = self
            self.setToolTip(tr("双向连接"))
            self.reverse_item.setToolTip(tr("双向连接"))
        # 任一端是"行走/行进"型标点 → 整条线用路线样式, 优先级高于攻击箭头
        if "walk" in (source_type, target_type):
            self._style = "route"
            self.setBrush(QColor(MARKER_TYPES["walk"][1]))
        # 狙击位指向交战/激烈点 = 攻击方向, 用大箭头强调
        elif source_type == "sniper" and target_type in {"engage", "intense"}:
            self._style = "attack"
            self.setBrush(QColor(MARKER_TYPES["sniper"][1]))
        else:
            self._style = "standard"
            self.setBrush(QColor("#111111"))

    def distance_to(self, point, *, max_distance=math.inf):
        """Distance to the continuous link, including the gaps between glyphs.

        距离按 start→end 的线段算(字形间隙也算命中), 超出 max_distance 直接返回 inf 省计算。
        """
        left, top, right, bottom = self._bounds
        if (not left - max_distance <= point.x() <= right + max_distance
                or not top - max_distance <= point.y() <= bottom + max_distance):
            return math.inf
        # 还没 layout 过的图元没有路径, 不参与点击命中(否则会命中一条看不见的线)
        if self.path().isEmpty() and (self.reverse_item is None or self.reverse_item.path().isEmpty()):
            return math.inf
        delta = self._end - self._start
        offset = point - self._start
        length_squared = QPointF.dotProduct(delta, delta)
        if not length_squared:
            return math.inf
        fraction = max(0.0, min(1.0, QPointF.dotProduct(offset, delta) / length_squared))
        nearest = self._start + delta * fraction
        return math.hypot(point.x() - nearest.x(), point.y() - nearest.y())

    def set_fill_opacity(self, opacity):
        """整体透明度; 双向连线要同步改, 否则两段会一明一暗。"""
        if opacity == self._fill_opacity:
            return
        self._fill_opacity = opacity
        self.update()
        if self.reverse_item is not None:
            self.reverse_item.set_fill_opacity(opacity)

    def itemChange(self, change, value):
        """选中态变化时刷新反向图元, 让双向连线的高亮同时出现/消失。"""
        if change == self.GraphicsItemChange.ItemSelectedHasChanged and self.reverse_item is not None:
            self.reverse_item.update()
        return super().itemChange(change, value)

    def paint(self, painter, option, widget=None):
        """选中或半透明时才自绘; 平时直接交给基类, 省掉一次重设笔刷的开销。"""
        pair = getattr(self, "_pair_item", self)
        selected = pair.isSelected()
        if not selected and self._fill_opacity == 1.0:
            super().paint(painter, option, widget)
            return
        pen = self.pen()
        if selected:
            pen.setColor(QColor("#57e9ff"))
        brush = self.brush()
        color = brush.color()
        color.setAlphaF(color.alphaF() * self._fill_opacity)
        brush.setColor(color)
        painter.save()
        painter.setPen(pen)
        painter.setBrush(brush)
        painter.drawPath(self.path())
        painter.restore()

    def layout(self, zoom, marker_radius):
        """Lay out the glyphs in screen pixels, then map them onto the scene.

        zoom 是视图缩放, marker_radius 是标点半径(场景单位); 缩放/标点尺寸变化后必须重调。
        """
        if self.reverse_item is None:
            self._layout_direction(self._start, self._end, zoom, marker_radius, False)
        else:
            midpoint = (self._start + self._end) / 2
            self._layout_direction(midpoint, self._end, zoom, marker_radius, True)
            self.reverse_item._layout_direction(midpoint, self._start, zoom, marker_radius, True)

    def _layout_direction(self, start, end, zoom, marker_radius, from_middle):
        """从 start 向 end 铺箭标; 屏幕长度不足 2px 时清空路径, 免得画出翻折的怪箭头。"""
        dx = end.x() - start.x()
        dy = end.y() - start.y()
        # 双向连线从中点起画, 不再留标点半径的空隙; 单向线两端都让开标点
        gap = 0 if from_middle else marker_radius + 2
        length = math.hypot(dx, dy) * zoom - gap - (marker_radius + 2)
        if length < 2:
            self.setPath(QPainterPath())
            return

        if self._style == "route":
            outline = QColor("#142029")
            path = _chevrons(length)
        else:
            outline = QColor("#fff8ef")
            path = _attack_arrow(length) if self._style == "attack" else _small_arrow(length)

        outline_width = 1.35 if self._style == "standard" else 1.7
        # 线宽除以 zoom: 抵消下面 scale(1/zoom) 的缩放, 屏幕上保持固定粗细
        pen = QPen(outline, outline_width / zoom)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        self.setPen(pen)
        transform = QTransform()
        transform.translate(start.x(), start.y())
        transform.rotate(math.degrees(math.atan2(dy, dx)))
        transform.scale(1 / zoom, 1 / zoom)
        transform.translate(gap, 0)
        self.setPath(transform.map(path))


def _chevrons(length):
    """沿 length 像素铺双 V 形笔画, 作为"路线/行进"样式。"""
    path = QPainterPath()
    # 步距约 27px, 数量封顶 80: 超长连线不生成海量路径点
    count = min(80, max(1, math.floor(length / 27)))
    step = length / count
    scale = min(1, step / 21)
    # A pair of angled strokes reads as a double chevron along the route.
    for index in range(count):
        center = step * (index + 0.5)
        for offset in (-4.0, 4.0):
            x = center + offset * scale
            _polygon(path, ((x - 4.2 * scale, -5 * scale), (x - 1 * scale, -5 * scale),
                            (x + 3.5 * scale, 0), (x - 1 * scale, 5 * scale),
                            (x - 4.2 * scale, 5 * scale), (x + .2 * scale, 0)))
    return path


def _attack_arrow(length):
    """狙击位 → 交战点的大攻击箭头, 按可用长度等比缩放。"""
    path = QPainterPath()
    size = min(1, length / 28)
    shoulder = length - 16 * size
    path.moveTo(0, -2.3 * size)
    path.cubicTo(shoulder * .45, -2.6 * size, shoulder * .74, -4.8 * size, shoulder, -5.1 * size)
    path.lineTo(shoulder - 3 * size, -10.5 * size)
    path.lineTo(length, 0)
    path.lineTo(shoulder - 3 * size, 10.5 * size)
    path.lineTo(shoulder, 5.1 * size)
    path.cubicTo(shoulder * .74, 4.8 * size, shoulder * .45, 2.6 * size, 0, 2.3 * size)
    path.closeSubpath()
    return path


def _small_arrow(length):
    path = QPainterPath()
    size = min(1, length / 14)
    shoulder = length - 8 * size
    _polygon(path, ((0, -1.7 * size), (shoulder, -1.7 * size), (shoulder, -4 * size),
                    (length, 0), (shoulder, 4 * size), (shoulder, 1.7 * size), (0, 1.7 * size)))
    return path


def _polygon(path, points):
    path.moveTo(*points[0])
    for x, y in points[1:]:
        path.lineTo(x, y)
    path.closeSubpath()
