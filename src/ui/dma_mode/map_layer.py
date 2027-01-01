"""数据链地图前景绘制。只读取已经解析完成的前端快照。"""

from functools import lru_cache
from time import monotonic

from PySide6.QtCore import QByteArray, QPointF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QLabel

from ...agent.mapobj import TEAM_COLORS
from ...i18n import tr as translate
from ..air_target_icons import make_target_item

from .player_info import active_fields, angle as heading_angle
from .player_layer import TRIANGLE_RADIUS, under_radius
from .map_motion import Motion
from .ammo_layer import AmmoLayer
from . import gun_threat, threat_paint
from .threat_paint import draw_reticle
from math import atan2, degrees
from pathlib import Path
import sys

from PySide6.QtCore import QRectF
from PySide6.QtSvg import QSvgRenderer

from .map_tracks import (
    GROUND,
    AIR_VEHICLES,
    new_stream,
    project,
    Tracks,
    ZERO_POSITION_EPS, drawable,
    options,
    row_key,
    inside,
    spawn_opacity,
)

from .map_overlay import Overlay


# 源码运行和打包运行共用的图标资源目录

ASSETS = Path(
    getattr(
        sys,
        "_MEIPASS",
        Path(__file__).resolve().parents[3],
    )
)

ART = ASSETS / "assets" / "datalink"


COLORS = {
    **TEAM_COLORS,
    "ammo": "#ffdc38",
}

def _icon_file(kind, side):
    """返回新图标文件名；非新图标集返回 None。"""

    if kind == "edge":
        return "red_arrow.svg"

    if kind == "rocket":
        return "yellow_missile.svg"

    if kind == "bomb":
        return "yellow_bomb.svg"

    if kind == "drone":
        return ("red_" if side == "enemy" else "blue_") + "drone.svg"

    if kind in AIR_VEHICLES:
        return ("red_" if side == "enemy" else "blue_") + kind + ".svg"

    return None


@lru_cache(maxsize=64)
def icon(kind, side, size=None, squad=False):
    """按类型、敌我和方盒边长生成一次图标；新图标均以屏幕上方为 0°。

    size=None 时沿用原尺寸（超视野 20px，其余 24px）；载具图标由
    vehicle_icon_size() 传入设置值。
    squad=True 时仅将玩家图标的蓝色主体替换为原项目小队绿。
    """

    if size is None:
        size = 20 if kind == "edge" else 24

    size = int(size)

    if size <= 0:
        return QPixmap()

    name = _icon_file(kind, side)

    if name is not None:

        path = ART / name

        if squad:

            # 只替换蓝色主体
            # 保留原 SVG 的轮廓、阴影和形状

            try:

                data = path.read_bytes()

            except OSError:

                return QPixmap()

            data = data.replace(
                TEAM_COLORS["friend"].encode(),
                b"#39D921",
            )

            svg = QSvgRenderer(
                QByteArray(data)
            )

        else:

            svg = QSvgRenderer(str(path))

        if not svg.isValid():
            return QPixmap()

        box = svg.viewBoxF()
        w = box.width() or svg.defaultSize().width()
        h = box.height() or svg.defaultSize().height()

        if w <= 0 or h <= 0:
            return QPixmap()

        # 新图标宽高比各不相同，按方盒边长等比缩放后居中。

        scale = min(size / w, size / h)
        tw = w * scale
        th = h * scale

        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)

        with QPainter(pm) as painter:

            painter.setRenderHint(QPainter.Antialiasing)
            svg.render(
                painter,
                QRectF(
                    (size - tw) / 2,
                    (size - th) / 2,
                    tw,
                    th,
                ),
            )

        return pm

    # 地面载具没有新图标，继续沿用原项目符号与旧配色。

    if kind in GROUND:

        color = (
            "#39D921"
            if squad
            else COLORS[side]
        )

        group = make_target_item(
            GROUND[kind],
            color,
        )
        path = QPainterPath(group.childItems()[0].path())

    else:

        return QPixmap()

    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)

    with QPainter(pm) as painter:

        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(size / 2.0, size / 2.0)
        painter.scale(size / 24.0, size / 24.0)
        painter.setPen(QPen(QColor("#151515"), 1.2))
        painter.setBrush(QColor(color))
        painter.drawPath(path)

    return pm


def _rotate(dot):
    """数据链图标的绘制角度；目前只有无人机按车体朝向旋转。"""

    if dot.kind == "drone" and dot.row.yaw is not None:
        return heading_angle(dot.row.yaw)

    return 0.0


def vehicle_icon_size(kind, opt):
    """返回数据链载具图标的屏幕方盒边长；非载具返回 None。"""

    if kind in AIR_VEHICLES or kind == "drone":
        return opt["air_icon_px"]

    if kind in GROUND:
        return opt["ground_icon_px"]

    return None


def draw_icon(
    p,
    q,
    dot,
    angle=0.0,
    edge=False,
    size=None,
    squad=False,
):
    """统一动态图标绘制入口。

    所有新图标均以屏幕上方（0°）为正面；调用方直接传入最终屏幕角度。
    普通载具图标不旋转；火箭弹/炸弹、无人机、超视野箭头由调用方传入角度。
    size=None 时沿用原尺寸（超视野 20px，其余 24px）。
    返回值表示是否成功绘制实际图标。
    """

    kind = "edge" if edge else dot.kind

    pm = icon(
        kind,
        dot.side,
        size,
        squad,
    )

    if pm.isNull():
        return False

    x, y = round(q.x()), round(q.y())

    if angle:

        p.save()

        p.translate(x, y)

        p.rotate(angle)

        p.drawPixmap(
            -pm.width() // 2,
            -pm.height() // 2,
            pm,
        )

        p.restore()

    else:

        p.drawPixmap(
            x - pm.width() // 2,
            y - pm.height() // 2,
            pm,
        )

    return True


def edge_point(area, q):
    """计算超视野图标的位置及旋转角度。"""

    # 给图标自身及边缘间距预留位置
    rect = area.adjusted(18, 18, -18, -18)

    if rect.isEmpty():
        return None

    c = rect.center()

    dx = q.x() - c.x()
    dy = q.y() - c.y()

    scale = max(
        abs(dx) / rect.width(),
        abs(dy) / rect.height(),
    ) * 2

    pos = QPointF(
        c.x() + dx / scale,
        c.y() + dy / scale,
    )

    # 新箭头以屏幕上方为 0°；把方向向量换算为从上方顺时针的屏幕角度。
    angle = degrees(atan2(dx, -dy)) % 360.0

    return pos, angle


class Layer:
    """数据链地图前景绘制。"""

    def __init__(self, view):

        self.view = view

        prefs = view.win.ui_prefs

        self.opt = options(
            prefs.datalink_map_display
        )

        prefs.datalink_map_display = self.opt

        # 数据链实体位置动画

        self.motion = Motion(
            view.viewport()
        )

        # 火箭弹与炸弹显示控制器

        self.ammo = AmmoLayer(
            prefs
        )
        self.pulse = QTimer(view.viewport())
        self.pulse.setSingleShot(True)
        self.pulse.setInterval(33)
        self.pulse.timeout.connect(view.viewport().update)

        self.note = QLabel(view.viewport())

        self.note.setAttribute(
            Qt.WA_TransparentForMouseEvents
        )

        self.note.setStyleSheet(
            "background:transparent;"
            "color:#ffce63;"
            "font-weight:bold;"
            "font-size:16px;"
        )

        self.reset()

    # --------------------------------------------------
    # 初始化和复位
    # --------------------------------------------------

    def clear_motion(self):
        """清除动画和弹药临时状态，不改变保存的设置。"""

        self.motion.clear()

        self.ammo.clear()
        self.guns = {}
        self.pulse.stop()

    def refresh_warnings(self, player):
        """复用已同步的当前帧。调节参数不拉取网络数据，也不更新插值起点。"""
        self.pulse.stop()
        if self.frame is player.frame and self.frame is self.ammo.frame:
            self.guns = gun_threat.evaluate(self.frame, player.me, player.opt["aim_warning"])
            self.ammo.rebuild(player.me)
        self.view.viewport().update()

    def sync_motion(self, player):
        """在地图快照与本人身份完成同步后更新动画。"""

        s = self.frame

        if (
            s is None
            or player.frame is not s
        ):
            return

        # 只有收到新的快照才重新建立位置过渡。
        # 同一个快照重复绘制不能重新开始动画。

        if self.ammo.frame is not s:

            self.guns = gun_threat.evaluate(s, player.me, player.opt["aim_warning"])
            if not self.guns:
                self.pulse.stop()
            self.ammo.observe(
                s,
                self.tracks.ammo,
                player.me,
            )

            self.motion.push(
                self.tracks.rows,
                self.ammo.dots,
            )

        # 用户修改昵称等情况可能改变本人识别结果。
        # 只重新计算弹药信息，不打断位置动画。

        elif (
            not self.stale
            and self.ammo.me is not player.me
        ):

            self.refresh_warnings(player)

    def reset(self, scene=None, keep_layout=False):

        self.clear_motion()

        if not keep_layout:

            self.overlay = Overlay(
                self.view.win.data_root,
                scene,
            )

        self.tracks = Tracks()

        self.frame = None
        self.box = None
        self.stale = False

        self.since = monotonic()

        self.note.hide()

        self.view.viewport().update()

    # --------------------------------------------------
    # 地图显示设置
    # --------------------------------------------------

    def set_option(self, key, value):

        if self.opt[key] == value:
            return

        self.opt[key] = value
        if key == "show_grid":
            self.view.link.grid.sync()

        t = self.tracks

        # 关闭某一方阵亡显示，立即清除该方阵亡叉

        if key in ("friend", "enemy") and not value:

            t.crosses = [
                c for c in t.crosses
                if c.side != key
            ]

        # 关闭残影或者改变残留模式

        if key == "hold" or (
            key == "ghost" and not value
        ):
            t.ghosts.clear()

        # 出生点不透明度按当前底图类型取值；设置变化后立即重建 8111 出生点图元

        if key in (
            "spawn_opacity_ground",
            "spawn_opacity_air",
        ):

            self.view.refresh_display()

        self.view.win._save_ui_prefs()

        self.view.viewport().update()

    def set_mode(self, full):
        """切换显示模式，保留敌军阵亡叉和残影。"""

        self.clear_motion()

        self.overlay.select(0)

        if self.frame is not None:

            self.tracks.observe(
                None,
                self.frame,
                self.box,
                full,
                self.opt,
            )

        self.view.viewport().update()

    # --------------------------------------------------
    # 数据刷新
    # --------------------------------------------------

    def update(self, s, entry, full):

        now = monotonic()

        dirty = self.tracks.expire(now)

        if entry is None or not entry.bounds or (s is not None and now - s.received_time >= 3):
            s = None
        if new_stream(self.frame, s):
            self.clear_motion()
            self.tracks = Tracks()
            self.frame = None
            self.stale = s is None
            self.view.link.player.reset()
            dirty = True
            self.view.viewport().update()

        msg = ""

        if entry is None:
            self.note.hide()
            return

        if not entry.bounds:

            msg = "该地图未配置坐标参数"

        else:

            f = self.frame

            # 玩家目录已完成快照序号和数据流判断
            # 地图仍需拒绝切图前缓存的旧快照

            if (
                s is not None
                and s is not f
                and s.received_time > self.since
            ):

                self.box = entry.bounds

                self.stale = False
                self.tracks.observe(
                    f,
                    s,
                    self.box,
                    full,
                    self.opt,
                )

                self.frame = s

                dirty = True

            if self.frame is None:

                msg = translate("数据链中断 · 等待新数据") if self.stale else "等待数据链数据…"
            elif self.frame.fallback:
                msg = "降级数据（仅玩家）"

        if dirty:
            self.view.viewport().update()

        self.note.setVisible(bool(msg))

        if msg:

            self.note.setText(msg)
            self.place_note()
            self.note.raise_()

    def place_note(self):

        if not self.note.isHidden():

            self.note.adjustSize()

            self.note.move(
                self.view.viewport().rect().center()
                - self.note.rect().center()
            )

    # --------------------------------------------------
    # 地图绘制
    # --------------------------------------------------

    def paint(self, p):

        v = self.view

        if v._base is None:
            self.motion.retain_rows(set())
            return

        tr = p.worldTransform()

        w, h = v._img_w, v._img_h

        # 底图屏幕矩形与实际地图视口的交集

        area = tr.mapRect(
            QRectF(0, 0, w, h)
        ).intersected(
            QRectF(v.viewport().rect())
        )

        if area.isEmpty():
            self.motion.retain_rows(set())
            return

        def at(u, y):

            return tr.map(
                QPointF(u * w, y * h)
            )

        p.save()

        p.resetTransform()

        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        # ----------------------------------------------
        # 第一层：公开简报布局
        # ----------------------------------------------

        self.overlay.paint(
            p,
            at,
            spawn_opacity(
                self.opt,
                v.air_map_active,
            ),
        )

        # 玩家信息控制器

        player = v.link.player
        if (not v.link.active or not v.link.timer.isActive()
                or self.frame is None or self.stale or monotonic() - self.frame.received_time >= 3
                or self.frame is not v.link.directory.frame or self.frame is not player.frame):
            self.pulse.stop()
            p.restore()
            return

        # 展示圈位于公开布局上方
        # 位于残影、阵亡标记及载具图标下方

        cursor = player.circle(
            p,
            area,
        )

        t = self.tracks

        # 同次绘制共用一个进度。跟随时复用居中时的进度，避免绘制稍晚导致本人图标偏离。
        fraction = v.link.follow.fraction
        if fraction is None:
            fraction = self.motion.progress()

        def position(key, xy):

            return self.motion.position(
                key,
                xy,
                fraction,
            )

        # ----------------------------------------------
        # 第二层：敌军残影
        # ----------------------------------------------

        for g in t.ghosts.values():

            p.setOpacity(
                1.0 - 0.75 * g.step / 20
            )

            draw_icon(
                p,
                at(*g.dot.xy),
                g.dot,
                _rotate(g.dot),
                size=vehicle_icon_size(g.dot.kind, self.opt),
            )

        # ----------------------------------------------
        # 第三层：阵亡标记
        # ----------------------------------------------

        p.setOpacity(0.8)

        for c in t.crosses:

            q = at(*c.xy)

            p.setPen(
                QPen(
                    QColor(COLORS[c.side]),
                    2.5,
                    Qt.SolidLine,
                    Qt.RoundCap,
                )
            )

            for y in (-7, 7):

                d = QPointF(7, y)

                p.drawLine(q - d, q + d)

        # ----------------------------------------------
        # 第四层：整理可见图标及每个敌军的显示项
        # ----------------------------------------------

        p.setOpacity(1.0)

        arrows = []
        icons = []
        hits = []
        visible = set()

        # 两套显示集合每次绘制只计算一次
        # 同一帧中的所有目标共用

        # 圈外或者鼠标不在地图时：
        # 根据快捷键状态选择默认列或快捷列

        base_show = active_fields(
            player.opt,
            player.on,
            False,
        )

        # 圈内目标：
        # 始终使用圈内列，完全覆盖默认和快捷设置

        circle_show = active_fields(
            player.opt,
            player.on,
            True,
        )

        # 鼠标离开地图时依然允许显示基础信息
        # 离开当前战况或数据过期时隐藏全部敌军信息
        # 只使用与当前地图图标属于同一快照的数据

        want = (
            player.live
            and not self.stale
            and self.frame is not None
            and player.frame is self.frame
        )

        # 数据展示圈半径使用屏幕逻辑像素

        radius2 = player.opt["radius_px"] ** 2

        # 完全数据链模式下替换本人图标
        # 8111 模式继续使用原项目本人图标

        me = (
            player.me
            if player.live and v.link.full
            else None
        )

        # 玩家段与独立载具实体段

        for key, d in t.rows.items():

            # 本人与普通玩家使用相同的实体编号键

            mine = (
                me is not None
                and key == row_key(
                    "p",
                    me,
                    self.frame.seq,
                )
            )

            # 阵亡、零坐标或普通图标缺少载具分类时不绘制实时图标。
            # 与残影生成共用同一判断；Tracks、本人识别和统计等状态不变。

            if not drawable(d.row, d.kind, mine=mine):
                continue

            # 只改变显示位置。
            # 图标类型、朝向、型号和信息仍使用当前快照。

            xy = position(
                key,
                d.xy,
            )

            q = at(*xy)

            # 使用当前平滑位置判断是否位于地图和视口内

            if (
                inside(xy)
                and area.contains(q)
            ):

                icons.append(
                    (key, q, d, mine)
                )
                visible.add(key)

                # 普通载具图标已经加入 icons
                # 信息列为空只隐藏附加信息
                # 不影响原有载具图标

                if want and d.side == "enemy":

                    # 默认先使用圈外信息集合
                    # 没有展示圈时所有敌军均使用此集合

                    show = base_show

                    if cursor is not None:

                        delta = q - cursor

                        # 按图标中心与鼠标的屏幕距离判断
                        # 恰好在圆周上的目标也算圈内

                        if (
                            QPointF.dotProduct(
                                delta,
                                delta,
                            ) <= radius2
                        ):

                            # 圈内列完整替换基础集合
                            # 即使圈内列为空也不回退

                            show = circle_show

                    # 无人机不显示朝向箭头，其他显示项保持不变

                    if d.kind == "drone":

                        show = show - {"heading", "gun_heading"}

                    # 没有任何勾选项时不生成附加信息

                    if show:

                        # 当前帧原始数据
                        # 不使用图标层补用的旧名称

                        r = player.raw.get(key)

                        if r is not None:

                            hits.append(
                                (
                                    key,
                                    q,
                                    r,
                                    show,
                                )
                            )

            # 超视野箭头沿用已有规则
            # 不为箭头增加玩家信息

            elif (
                self.opt["edge"]
                and not self.stale
                and d.side == "enemy"
            ):

                hit = edge_point(
                    area,
                    q,
                )

                if hit:

                    arrows.append(
                        (hit, d)
                    )
                    visible.add(key)

        directory = v.link.directory

        # 仅完全数据链模式启用地图标记和队友绿色
        # 必须保证地图和玩家目录属于同一份快照

        effects = (
            v.link.full
            and self.frame is directory.frame
        )

        # 以同一帧本人为线端。混合模式的友军未进入 Tracks，直接用原始投影。
        aim = player.opt["aim_warning"]
        if player.me is not None and (self.ammo.alerts or (aim["enabled"] and self.guns)):
            xy = project(player.me, self.box)
            if v.link.full:
                xy = position(row_key("p", player.me, self.frame.seq), xy)
            origin = at(*xy)
            # 混合模式和完全模式战况页的本人三角形同尺寸。
            # 完全模式离开战况页后，本人按普通载具图标绘制。
            player_radius = TRIANGLE_RADIUS
            if v.link.full and not player.live:
                size = vehicle_icon_size(player.me.vehicle_type, self.opt)
                if size is not None:
                    player_radius = size / 2
            p.save()
            p.setClipRect(area, Qt.IntersectClip)
            self.ammo.paint_lines(p, area, at, position, origin, player_radius)
            if aim["enabled"] and self.guns:
                fields = {key: show for key, _, _, show in hits}
                for key, hint in self.guns.items():
                    dot = t.rows.get(key)
                    if hint.strength > 0 and dot and drawable(dot.row, dot.kind):
                        start = at(*position(key, dot.xy))
                        size = vehicle_icon_size(dot.kind, self.opt)
                        # 从当前可见标记的最外缘留白，兼顾圈内、快捷和默认三列。
                        show = fields.get(key, ())
                        extra = under_radius(dot.row, show)
                        if hint.horizontal and "gun_heading" in show:
                            extra = max(extra, threat_paint.GUN_TIP + 1)
                        info = directory.by_key.get(key) if effects else None
                        if info and info.marked:
                            extra = max(extra, threat_paint.reticle_extent(size))
                        threat_paint.aim_line(
                            p, start, origin, aim, hint.strength, area=area,
                            icon_size=size, player_radius=player_radius, extra_radius=extra,
                        )
            p.restore()

        # ----------------------------------------------
        # 第五层：敌军保护盾及朝向箭头
        # ----------------------------------------------

        player.under(
            p,
            area,
            hits,
        )

        # ----------------------------------------------
        # 第六层：玩家与载具图标
        # ----------------------------------------------

        rings = []

        for key, q, d, mine in icons:

            # 本人白色三角形保持原样

            if mine:

                player.triangle(
                    p,
                    q,
                )

                continue

            # 只查询玩家段
            # 独立载具、AI、弹药均不参与

            info = (
                directory.by_key.get(key)
                if effects and key[0] == "p"
                else None
            )

            size = vehicle_icon_size(
                d.kind,
                self.opt,
            )

            drawn = draw_icon(
                p,
                q,
                d,
                _rotate(d),
                size=size,
                squad=bool(
                    info and info.squad
                ),
            )

            # 只有成功绘制实际玩家图标后
            # 才允许绘制玩家标记

            if drawn and info and info.marked:

                rings.append(
                    (q, size)
                )

        # ----------------------------------------------
        # 第六层附加：玩家标记
        # ----------------------------------------------

        for q, size in rings:

            draw_reticle(
                p,
                q,
                size,
            )

        if threat_paint.aim_rings(
            p, area, icons, self.guns, aim, lambda kind: vehicle_icon_size(kind, self.opt)
        ):
            if not self.pulse.isActive():
                self.pulse.start()
        else:
            self.pulse.stop()
        threat_paint.gun_pointers(p, area, at, self.box, hits, self.guns)

        # ----------------------------------------------
        # 第七层：火箭弹、炸弹图标与附加信息
        # ----------------------------------------------

        self.ammo.paint(
            p,
            area,
            at,
            position,
            draw_icon,
            player,
            cursor,
            want,
        )

        # ----------------------------------------------
        # 第八层：超视野预警
        # ----------------------------------------------

        for (q, angle), d in arrows:

            draw_icon(
                p,
                q,
                d,
                angle,
                edge=True,
            )

        # ----------------------------------------------
        # 第九层：玩家信息文字、无敌保护时间
        # ----------------------------------------------

        player.over(
            p,
            area,
            hits,
        )

        # 只保留本帧实际绘制（主图标或超视野箭头）的玩家/载具路径；
        # 未绘制或绘制中断的实体下次恢复时不从旧位置过渡。弹药不套用。
        self.motion.retain_rows(visible)

        p.restore()
