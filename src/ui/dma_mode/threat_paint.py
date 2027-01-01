"""数据链告警的屏幕几何。所有尺寸均为逻辑像素，调用者提供同一帧的平滑位置。"""

from math import atan2, degrees, hypot, isfinite, sin, tau
from time import monotonic

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPen, QPolygonF

from .gun_threat import opacity
from .map_tracks import project

STYLES = {"solid": Qt.SolidLine, "dash": Qt.DashLine, "dot": Qt.DotLine}
CYAN = QColor("#42e8ff")
DARK = QColor("#101c2b")
RED = QColor("#ff4040")

# 准星、告警线和上标共用外缘尺寸（逻辑像素）。
RETICLE_PADDING = 5
RETICLE_TICK = 5
RETICLE_OUTLINE = 4
RING_PADDING = 3
RING_WIDTH = 2
GUN_TIP = 19
SOURCE_GAP = 5
PLAYER_GAP = 6
HEAD_LENGTH = 8
HEAD_WIDTH = 6
EDGE_LENGTH = 10


def reticle_extent(size):
    """从图标中心到准星最外侧刻线，包含方形笔帽。"""
    return size / 2 + RETICLE_PADDING + RETICLE_TICK + RETICLE_OUTLINE / 2


def draw_reticle(p, q, size, color="#FFD60A"):
    """玩家标记和导弹告警共用圆环及四向短刻线，玩家默认金色。"""
    p.save()
    p.translate(round(q.x()), round(q.y()))
    p.setBrush(Qt.NoBrush)
    r = size / 2 + RETICLE_PADDING
    for ink, width in (("#222222", RETICLE_OUTLINE), (color, 2)):
        p.setPen(QPen(QColor(ink), width))
        p.drawEllipse(QPointF(), r, r)
        for x, y in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            p.drawLine(QPointF(x * (r - 2), y * (r - 2)),
                       QPointF(x * (r + RETICLE_TICK), y * (r + RETICLE_TICK)))
    p.restore()


def _triangle(p, tip, direction, color, length, half, outline=False):
    p.save()
    p.translate(tip)
    p.rotate(degrees(atan2(direction.y(), direction.x())))
    polygon = QPolygonF([QPointF(), QPointF(-length, -half), QPointF(-length, half)])
    if outline:
        # 描边先画，避免小三角的可见填色被压缩到一两个像素。
        p.setPen(QPen(DARK, 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(DARK)
        p.drawPolygon(polygon)
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawPolygon(polygon)
    p.restore()


def gun_pointers(p, area, at, box, hits, guns):
    """只在图标上层画短针，避免大尺寸载具遮住尖端。车体 V 的旋转已恢复。"""
    if not guns:
        return
    p.save()
    p.setClipRect(area, Qt.IntersectClip)
    for key, q, row, show in hits:
        hint = guns.get(key)
        if not hint or not hint.horizontal or "gun_heading" not in show:
            continue
        u, v = project(row, box)
        x, _, z = row.gun_direction
        delta = at(u + x / box[2], v - z / box[3]) - at(u, v)
        size = hypot(delta.x(), delta.y())
        if not isfinite(size) or size <= 1e-10:
            continue
        unit = delta / size
        for color, width in ((DARK, 3), (CYAN, 1.5)):
            p.setPen(QPen(color, width))
            p.drawLine(q + unit * 12, q + unit * 15)
        _triangle(p, q + unit * GUN_TIP, unit, CYAN, 4.5, 3, True)
    p.restore()


def _warning_arrow(p, area, start, end, source_radius, player_radius, color, width, style):
    """从威胁指向本人。只给画面内的标记留白，屏外端由地图裁剪。"""
    delta = end - start
    length = hypot(delta.x(), delta.y())
    tail_gap = source_radius + SOURCE_GAP if area.contains(start) else 0
    show_head = area.contains(end)
    tip_gap = player_radius + PLAYER_GAP if show_head else 0
    head = HEAD_LENGTH if show_head else 0
    # 圆笔帽各占半个线宽。空间不够时保留图标及标记，避免箭头掉头。
    if not isfinite(length) or length <= tail_gap + tip_gap + head + width:
        return
    unit = delta / length
    tip = end - unit * tip_gap
    tail = start + unit * (tail_gap + width / 2)
    base = tip - unit * (head + width / 2)
    # 从箭头底边向回画，虚线和点线的第一段也能紧接箭头。
    p.setPen(QPen(color, width, style, Qt.RoundCap))
    p.drawLine(base, tail)
    if show_head:
        _triangle(p, tip, unit, color, HEAD_LENGTH, HEAD_WIDTH / 2)


def aim_line(p, start, end, cfg, strength, *, area, icon_size, player_radius, extra_radius=0):
    """红圈闪烁时始终按同一外缘留白，避免线尾随亮度跳动。"""
    radius = icon_size / 2
    if cfg["ring_enabled"]:
        radius += RING_PADDING + RING_WIDTH / 2
    radius = max(radius, extra_radius)
    p.save()
    p.setOpacity(opacity(cfg, strength))
    _warning_arrow(p, area, start, end, radius, player_radius, RED, cfg["line_px"], Qt.SolidLine)
    p.restore()


def aim_rings(p, area, icons, guns, cfg, icon_size):
    if not cfg["enabled"] or not cfg["ring_enabled"] or not guns or not cfg["max_opacity_pct"]:
        return False
    pulse = .5 + .5 * sin(monotonic() * tau * cfg["pulse_hz"])
    visible = False
    p.save()
    p.setClipRect(area, Qt.IntersectClip)
    p.setBrush(Qt.NoBrush)
    p.setPen(QPen(RED, RING_WIDTH))
    for key, q, dot, _ in icons:
        hint = guns.get(key)
        if hint and hint.strength > 0:
            radius = icon_size(dot.kind) * .5 + RING_PADDING
            p.setOpacity(opacity(cfg, hint.strength) * pulse)
            p.drawEllipse(q, radius, radius)
            visible = True
    p.restore()
    return visible


def intercept(area, origin, target):
    """从可见本人指向屏外弹，取射线离开内缩矩形的点。"""
    if not area.contains(origin) or area.contains(target):
        return None
    rect = area.adjusted(7, 7, -7, -7)
    if rect.isEmpty():
        return None
    direction = target - origin
    dx, dy = direction.x(), direction.y()
    if not (isfinite(dx) and isfinite(dy)):
        return None
    first, last = 0.0, 1.0
    for pos, step, lo, hi in ((origin.x(), dx, rect.left(), rect.right()),
                              (origin.y(), dy, rect.top(), rect.bottom())):
        if step == 0:
            if not lo <= pos <= hi:
                return None
            continue
        a, b = (lo - pos) / step, (hi - pos) / step
        first, last = max(first, min(a, b)), min(last, max(a, b))
        if first > last:
            return None
    return origin + direction * last


def missile_line(p, area, origin, target, hint, cfg, *, source_radius, player_radius):
    """线和边缘标记互相独立。外圈点线不生成屏外标记。"""
    color = QColor(*hint.rgb)
    edge = intercept(area, origin, target) if hint.force_icon and cfg["edge_enabled"] else None
    if cfg["line_enabled"]:
        # 屏外弹保留向外的边缘提示，向内的连线从提示底边外开始。
        start = target if edge is None else edge
        radius = source_radius if edge is None else EDGE_LENGTH + 1
        _warning_arrow(p, area, start, origin, radius, player_radius, color,
                       cfg["line_px"], STYLES[hint.style])
    if edge is not None:
        _triangle(p, edge, target - origin, color, EDGE_LENGTH, 5, True)
