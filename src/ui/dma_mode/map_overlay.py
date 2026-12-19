"""数据链实时地图公开简报叠加。"""

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt

from PySide6.QtGui import (
    QColor,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)

from ...agent import mapimg

from ...agent.mapobj import (
    parse_map_objects,
    TEAM_COLORS,
)

from ..air_target_icons import (
    make_spawn_item,
    make_target_item,
)


def category(o):
    """用于布局对象和 8111 对象的同类判断。"""

    for name in (o.type, o.icon):

        if name in (
            "capture_zone",
            "bombing_point",
            "defending_point",
        ):
            return name

        if name.startswith("respawn_base"):
            return "spawn"

    return ""


def border(layout):
    """读取有效任务边界。"""

    b = layout.get("crop_bounds")

    if (
        isinstance(b, (list, tuple))
        and len(b) == 4
        and all(type(x) in (int, float) for x in b)
        and 0 <= b[0] < b[2] <= 1
        and 0 <= b[1] < b[3] <= 1
    ):
        return b


@lru_cache(maxsize=96)
def symbol(kind, color, label, large):
    """缓存公开布局图标。"""

    pm = QPixmap(40, 40)
    pm.fill(Qt.transparent)

    with QPainter(pm) as p:

        p.setRenderHint(QPainter.Antialiasing)
        p.translate(20, 20)

        # 占领点
        if kind == "capture_zone":

            p.setPen(QPen(QColor("#101010"), 2))
            p.setBrush(QColor("#ffffff"))

            p.drawPolygon(
                QPolygonF([
                    QPointF(0, -13),
                    QPointF(13, 0),
                    QPointF(0, 13),
                    QPointF(-13, 0),
                ])
            )

            f = p.font()
            f.setPixelSize(14)
            f.setBold(True)
            p.setFont(f)

            p.drawText(
                QRectF(-16, -16, 32, 32),
                Qt.AlignCenter,
                label,
            )

        else:

            # 出生点
            if kind == "spawn":

                group = make_spawn_item(
                    color,
                    large=large,
                )

            # 轰炸点与防守点
            else:

                side = (
                    "enemy"
                    if kind == "bombing_point"
                    else "friend"
                )

                group = make_target_item(
                    kind,
                    TEAM_COLORS[side],
                )

            for item in group.childItems():

                p.setPen(item.pen())
                p.setBrush(item.brush())
                p.drawPath(item.path())

    return pm


class Overlay:

    def __init__(self, root, scene):

        meta = (
            mapimg.read_meta(root, scene)
            if scene
            else {}
        )

        self.choices = [
            d for d in (meta.get("public_layouts") or [])
            if isinstance(d, dict)
        ]

        self.select(0)

    def select(self, index):
        """0 为关闭，其余从 1 开始。"""

        self.index = index

        self.points = []
        self.hidden = set()
        self.box = None

        if not index:
            return

        layout = self.choices[index - 1]

        self.box = border(layout)

        objects = parse_map_objects(
            layout.get("objects")
        )

        large = sum(
            category(o) == "spawn"
            for o in objects
        ) in (2, 4)

        for o in objects:

            kind = category(o)

            if (
                kind
                and o.x is not None
                and 0 <= o.x <= 1
                and 0 <= o.y <= 1
            ):

                # 记录需要暂时隐藏的 8111 同类点位
                self.hidden.add(kind)

                self.points.append((
                    o.x,
                    o.y,
                    symbol(
                        kind,
                        o.color,
                        o.zone_label,
                        large,
                    ),
                    kind,
                ))

    def visible(self, objs):
        """仅过滤显示，不修改原始 8111 对象记录。"""

        if not self.hidden:
            return objs

        return [
            o for o in objs
            if o.is_segment
            or category(o) not in self.hidden
        ]

    def paint(self, p, at, spawn_opacity=1.0):
        """绘制任务边界及公开布局对象；出生点按 spawn_opacity 设置不透明度。"""

        if self.box:

            l, t, r, b = self.box

            p.setBrush(Qt.NoBrush)

            p.setPen(
                QPen(
                    QColor("#f2c94c"),
                    2,
                    Qt.DashLine,
                )
            )

            p.drawRect(
                QRectF(
                    at(l, t),
                    at(r, b),
                )
            )

        previous_opacity = p.opacity()

        for u, v, pm, kind in self.points:

            q = at(u, v)

            p.setOpacity(
                previous_opacity
                * (
                    spawn_opacity
                    if kind == "spawn"
                    else 1.0
                )
            )

            p.drawPixmap(
                round(q.x()) - 20,
                round(q.y()) - 20,
                pm,
            )

        p.setOpacity(previous_opacity)
