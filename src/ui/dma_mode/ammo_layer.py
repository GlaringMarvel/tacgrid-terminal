"""数据链弹药图层。

每份快照计算一次筛选。
文字按当前可见信息列生成并复用。
"""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor

from .ammo_info import (
    allowed,
    heading,
    lines,
    metrics,
    options,
)

from .map_tracks import inside, row_key
from .missile_threat import Assessment, evaluate
from .threat_paint import draw_reticle, missile_line, reticle_extent

from .player_layer import caption


AMMO_ICON_PX = 24


def _marked(hint, cfg):
    # 沿用旧四弧开关的偏好键，升级后保留原勾选状态。
    return hint is not None and hint.force_icon and cfg["arcs_enabled"]


def _radius(marked):
    return reticle_extent(AMMO_ICON_PX) if marked else AMMO_ICON_PX / 2


class AmmoLayer:

    def __init__(self, prefs):

        self.opt = options(
            prefs.datalink_ammo_display
        )

        prefs.datalink_ammo_display = self.opt

        self.clear()

    def clear(self):
        """清除当前弹药状态，保留用户设置。"""

        self.frame = None
        self.me = None

        self.dots = {}
        self.angles = {}

        self.visible = []
        self.assessment = Assessment(None, {})
        self.alerts = {}
        self.labels = {}

        self.scale = None

    def observe(self, frame, dots, me):
        """接收图内弹药和可能产生屏外提示的 v4 火箭弹。

        使用 entity_id 关联位置、方向和信息。
        终端筛选不影响实体编号的连续性。
        """

        self.frame = frame

        self.dots = {
            row_key(
                d.kind,
                d.row,
                frame.seq,
            ): d
            for d in dots
        }

        old = self.angles

        # 方向立即更新，不进行角度平滑。
        # 水平方向无效时可沿用同号实体的旧朝向。

        self.angles = {
            k: heading(
                d.row.vel,
                old.get(k) if d.row.entity_id else None,
            )
            for k, d in self.dots.items()
        }

        self.rebuild(me)

    def rebuild(self, me):
        """新数据、本人识别或设置变化后重新计算可见集合。"""

        self.me = me

        self.labels.clear()
        self.visible.clear()
        self.alerts.clear()
        warning = self.opt["missile_warning"]
        self.assessment = evaluate(self.frame, me, warning)

        for key, d in self.dots.items():

            cfg = self.opt[d.kind]

            hint = self.assessment.rockets.get(key) if warning["enabled"] else None
            forced = hint is not None and hint.force_icon
            if not forced and (not cfg["draw"] or not inside(d.xy)):
                continue

            values = metrics(
                d.row,
                me,
                self.frame.air_mode,
            )

            # 黄档及以上图标与上标一起绕过普通开关和三项数值筛选。
            # 上标内容仍由 paint 按当前战况和信息列逐项选择。
            if forced or allowed(cfg["filters"], values):
                self.visible.append((key, d, values))
                if forced or (hint and hint.level == "outer_q" and warning["outer_enabled"]):
                    self.alerts[key] = hint

    def paint_lines(self, p, area, at, position, origin, player_radius):
        cfg = self.opt["missile_warning"]
        if not self.alerts or not (cfg["line_enabled"] or cfg["edge_enabled"]):
            return
        for key, hint in self.alerts.items():
            target = at(*position(key, self.dots[key].xy))
            missile_line(p, area, origin, target, hint, cfg,
                         source_radius=_radius(_marked(hint, cfg)), player_radius=player_radius)

    def paint(
        self,
        p,
        area,
        at,
        position,
        draw_icon,
        player,
        cursor,
        want,
    ):
        """绘制通过筛选的弹药图标与信息。"""

        if not self.visible:
            return

        scale = p.device().devicePixelRatioF()

        if self.scale != scale:

            self.scale = scale
            self.labels.clear()

        radius2 = player.opt["radius_px"] ** 2

        base = (
            "hotkey"
            if player.on
            else "default"
        )

        blocks = []

        # ------------------------------------------
        # 弹药图标
        # ------------------------------------------

        for key, d, values in self.visible:

            xy = position(key, d.xy)

            q = at(*xy)

            if not area.contains(q):
                continue

            draw_icon(
                p,
                q,
                d,
                angle=self.angles[key],
                size=AMMO_ICON_PX,
            )
            hint = self.alerts.get(key)
            marked = _marked(hint, self.opt["missile_warning"])
            if marked:
                draw_reticle(p, q, AMMO_ICON_PX, QColor(*hint.rgb))

            # 数据过期、离开战况页时不显示文字

            if not want:
                continue

            # --------------------------------------
            # 圈内 > 快捷 > 默认
            # 使用当前实际显示的图标中心判断
            # --------------------------------------

            group = base

            if cursor is not None:

                delta = q - cursor

                if (
                    QPointF.dotProduct(
                        delta,
                        delta,
                    ) <= radius2
                ):
                    group = "circle"

            # 同一份快照内复用已生成的文字图片。
            # 快捷键、鼠标圈切换时使用对应列。

            ck = (key, group)

            pics = self.labels.get(ck)

            if pics is None:

                show = self.opt[d.kind][group]

                pics = tuple(
                    caption(s, scale)
                    for s in lines(
                        d.row,
                        values,
                        show,
                    )
                )

                self.labels[ck] = pics

            if pics:

                blocks.append(
                    (q, pics, _radius(marked))
                )

        # ------------------------------------------
        # 弹药文字
        # 所有图标绘制完毕后统一绘制文字
        # ------------------------------------------

        if not blocks:
            return

        p.save()

        p.setClipRect(
            area,
            Qt.IntersectClip,
        )

        for q, pics, radius in blocks:

            # 为准星顶部刻线留出空间，普通弹药保持原有文字位置。
            top = q.y() - radius - 2

            for pm in reversed(pics):

                size = pm.deviceIndependentSize()

                top -= size.height()

                p.drawPixmap(
                    QPointF(
                        q.x() - size.width() / 2,
                        top,
                    ),
                    pm,
                )

        p.restore()
