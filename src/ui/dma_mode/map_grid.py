"""当前桌面底图的 8111 网格。几何以原始游戏网格左上角为基准。"""

from math import ceil, floor, isfinite, log10

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsRectItem

from ...agent.live_maps import map_geometry
from ..overlay import hud_item_rects


def scale_bar(metres_per_pixel, width):
    """在可用宽度内选取接近 100 逻辑像素的整刻度，返回米数和屏幕长度。"""
    limit = min(150, width * 0.4)
    target = min(limit, 100) * metres_per_pixel
    if limit < 40 or not isfinite(target) or target <= 0:
        return None
    base = 10.0 ** floor(log10(target))
    choices = [n * base for n in (1, 2, 5, 10) if n * base <= limit * metres_per_pixel]
    if not choices:
        return None
    distance = min(choices, key=lambda n: abs(n - target))
    return distance, distance / metres_per_pixel


def cells(start, end, origin, step, spacing):
    """只遍历可见格，密集时按真实行列号等间隔抽取。"""
    if not isfinite(step) or step < 1e-6:
        return
    first, last = (start - origin) / step, (end - origin) / step
    if not isfinite(first) or not isfinite(last):
        return
    stride = max(1, ceil(spacing / step))
    first = max(0, floor(first))
    for index in range(first + (-first % stride), ceil(last), stride):
        edge = origin + index * step
        yield index, edge, (max(start, edge) + min(end, edge + step)) / 2


class MapGrid(QGraphicsRectItem):
    def __init__(self, maps):
        super().__init__()
        self.m = maps
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setZValue(0.5)
        self.hide()
        maps.v.scene().addItem(self)

    def sync(self):
        """只使用已与当前底图配对的实时信息。临时世界边界没有网格。"""
        m = self.m
        w, v = m.w, m.v
        target = w._desktop_live_map
        info = v._radio_info
        visible = (m.active and m.timer.isActive() and m.ready and m.layer.opt["show_grid"]
                   and getattr(w, "_online", False) and v._base is not None
                   and target is not None and target.scene == m.scene and target.info == info
                   and w._game_image_info == w._map_info and self.configure(info))
        self.setVisible(visible)
        v.viewport().update()

    def configure(self, info):
        geometry = map_geometry(info)
        if (not geometry or not all(map(isfinite, info.grid_zero))
                or not all(isfinite(n) and n > 0 for n in (*info.grid_size, *info.grid_steps))):
            return False
        left, top, width, height = geometry
        iw, ih = self.m.v._img_w, self.m.v._img_h
        ox = (info.grid_zero[0] - left) / width * iw
        oy = (top - info.grid_zero[1]) / height * ih
        gw, gh = info.grid_size[0] / width * iw, info.grid_size[1] / height * ih
        dx, dy = info.grid_steps[0] / width * iw, info.grid_steps[1] / height * ih
        if not all(map(isfinite, (ox, oy, ox + gw, oy + gh, dx, dy))):
            return False
        area = QRectF(ox, oy, gw, gh).intersected(QRectF(0, 0, iw, ih))
        if area.isEmpty() or dx <= 0 or dy <= 0:
            return False
        self.setRect(area)
        self.origin = QPointF(ox, oy)
        self.step = dx, dy
        self.metres_per_pixel = width / iw
        return True

    def paint(self, painter, option, widget=None):
        transform = painter.worldTransform()
        area = transform.mapRect(self.rect())
        visible = area.intersected(QRectF(self.m.v.viewport().rect()))
        if visible.isEmpty():
            return
        origin = transform.map(self.origin)
        painter.save()
        painter.resetTransform()
        painter.setClipRect(visible, Qt.IntersectClip)
        painter.setPen(QPen(QColor(11, 16, 23, 142), 1))
        painter.drawRect(area)
        for _, x, _ in cells(visible.left(), visible.right(), origin.x(), self.step[0] * transform.m11(), 4):
            if x > area.left():
                painter.drawLine(QPointF(x, visible.top()), QPointF(x, visible.bottom()))
        for _, y, _ in cells(visible.top(), visible.bottom(), origin.y(), self.step[1] * transform.m22(), 4):
            if y > area.top():
                painter.drawLine(QPointF(visible.left(), y), QPointF(visible.right(), y))
        painter.restore()

    def paint_labels(self, painter, font):
        """格号按可见格段居中。文字和比例尺用视口逻辑像素绘制。"""
        v = self.m.v
        tr = painter.worldTransform()
        area = tr.mapRect(QRectF(0, 0, v._img_w, v._img_h)).intersected(QRectF(v.viewport().rect()))
        if area.isEmpty():
            return
        visible = tr.mapRect(self.rect()).intersected(area)
        origin = tr.map(self.origin)
        labels = QPainterPath()
        painter.save()
        painter.resetTransform()
        painter.setClipRect(area, Qt.IntersectClip)
        outline = QColor(247, 249, 252, 205)
        ink = QColor(15, 20, 26)

        def label(text, x, y):
            path = QPainterPath()
            path.addText(QPointF(), font, text)
            bounds = path.boundingRect()
            labels.addPath(path.translated(QPointF(x, y) - bounds.center()))

        if visible.width() >= 24 and visible.height() >= 24:
            left, right = visible.left(), visible.right()
            top, bottom = visible.top(), visible.bottom()
            last = left - 24
            for i, _, x in cells(left, right, origin.x(), self.step[0] * tr.m11(), 32):
                x = min(right - 11, max(left + 11, x))
                if x - last >= 24:
                    label(str(i + 1), x, top + 11)
                    last = x
            last = top + 7
            for j, _, y in cells(top, bottom, origin.y(), self.step[1] * tr.m22(), 24):
                y = min(bottom - 9, y)
                if j < 26 and y - last >= 17:
                    label(chr(97 + j), left + 10, y)
                    last = y

        bar = scale_bar(self.metres_per_pixel / tr.m11(), area.width())
        if bar and area.height() >= 64:
            distance, length = bar
            box = self._bar_box(area, length)
            if box is not None:
                label(f"{distance:g} m", box.center().x(), box.top() + 10)
                y = box.bottom() - 3
                a = QPointF(box.center().x() - length / 2, y)
                b = QPointF(a.x() + length, y)
                for color, size in ((outline, 4), (ink, 2)):
                    painter.setPen(QPen(color, size, Qt.SolidLine, Qt.FlatCap))
                    painter.drawLine(a, b)
        painter.strokePath(labels, QPen(outline, 2))
        painter.fillPath(labels, ink)
        painter.restore()

    def _bar_box(self, area, length):
        """优先靠右下，遇到仪表或切图按钮则向上让位。"""
        v = self.m.v
        hud = v.overlay
        obstacles = []
        if hud.flight_active:
            obstacles.extend(hud_item_rects(hud.width(), hud.height(), v.hud_strip_height(),
                                            hud.items, hud.size_px).values())
        if self.m.button.isVisible():
            obstacles.append(self.m.button.geometry())
        box = QRectF(0, 0, max(70, length + 4), 26)
        box.moveBottomRight(area.bottomRight() - QPointF(10, 8))
        for rect in sorted(obstacles, key=lambda r: r.top(), reverse=True):
            if box.intersects(QRectF(rect)):
                box.moveBottom(rect.top() - 6)
        if box.top() >= area.top() + 24:
            return box
