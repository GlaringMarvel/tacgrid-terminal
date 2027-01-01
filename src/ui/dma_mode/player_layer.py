"""数据链玩家显示、窗口内快捷键及临时状态。"""

from functools import lru_cache
from math import ceil, hypot, isfinite
# from time import monotonic  # V4 布局 2 停用装填

from PySide6.QtCore import (
    QObject,
    QEvent,
    QPointF,
    QRectF,
    Qt,
    # QTimer,  # V4 布局 2 停用装填
)

from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetrics,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)

from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QTextEdit,
    QPlainTextEdit,
    QAbstractSpinBox,
    QComboBox,
)

from ..overlay import hud_item_rects

from .map_hotkey import (
    FORMAT,
    key_text,
    occupied,
)

from .map_tracks import row_key, stream

from .player_info import (
    angle,
    follow_value,
    identify,
    lines,
    options,
)


# 输入控件获得焦点时不响应玩家快捷键

EDIT = (
    QLineEdit,
    QTextEdit,
    QPlainTextEdit,
    QAbstractSpinBox,
    QComboBox,
)


# 按住组合键时，提前松开修饰键也需要解除激活状态

MODS = {
    Qt.Key_Control: Qt.ControlModifier,
    Qt.Key_Shift: Qt.ShiftModifier,
    Qt.Key_Alt: Qt.AltModifier,
    Qt.Key_Meta: Qt.MetaModifier,
}


E = QEvent.Type


def poly(*points):
    return QPolygonF([
        QPointF(x, y)
        for x, y in points
    ])


def _extent(polygon, stroke):
    """按含描边的外接半径留白，旋转时告警线端点保持稳定。"""
    return max(hypot(point.x(), point.y()) for point in polygon) + stroke / 2


# 本人三角形，沿用原项目约 21px 的高度

TRIANGLE = poly(
    (0, -10.5),
    (6.3, 10.5),
    (-6.3, 10.5),
)
TRIANGLE_RADIUS = _extent(TRIANGLE, 2)


# 敌军朝向箭头
# 只保留箭头头部，不画外围圆环；基部贴近图标，允许叠进图标范围

ARROW = poly(
    (-8, -6),
    (0, -12),
    (8, -6),
)
ARROW_RADIUS = _extent(ARROW, 3)


# 无敌保护盾

SHIELD = poly(
    (0, -17),
    (16, -12),
    (15, 5),
    (10, 12),
    (0, 18),
    (-10, 12),
    (-15, 5),
    (-16, -12),
)
SHIELD_RADIUS = _extent(SHIELD, 1.8)


def under_radius(row, show):
    """仅计算当前信息列实际显示的车体箭头或保护盾。"""
    if "invuln" in show and (row.protect or 0) > 0:
        return SHIELD_RADIUS
    if "heading" in show and row.yaw is not None:
        return ARROW_RADIUS
    return 0


@lru_cache(maxsize=1536)
def caption(s, scale, color="#f2f6fa"):
    """生成一行带深色描边的文字图片。

    只复用完全相同的文字绘制结果。
    是否显示该文字始终由当前快照决定。
    """

    font = QFont(QApplication.font())
    font.setPixelSize(12)

    fm = QFontMetrics(font)

    s = fm.elidedText(
        s,
        Qt.ElideRight,
        200,
    )

    w = fm.horizontalAdvance(s) + 4
    h = max(16, fm.height() + 2)

    pm = QPixmap(
        ceil(w * scale),
        ceil(h * scale),
    )

    pm.setDevicePixelRatio(scale)
    pm.fill(Qt.transparent)

    with QPainter(pm) as p:

        p.setFont(font)

        y = fm.ascent() + 1

        # 深色外缘

        p.setPen(QColor("#101820"))

        for dx, dy in (
            (-1, 0),
            (1, 0),
            (0, -1),
            (0, 1),
        ):

            p.drawText(
                2 + dx,
                y + dy,
                s,
            )

        # 正文

        p.setPen(QColor(color))
        p.drawText(2, y, s)

    return pm


class PlayerLayer(QObject):
    """玩家信息绘制和交互控制。"""

    def __init__(self, maps):

        super().__init__(maps)

        self.m = maps
        self.w = maps.w
        self.vp = maps.v.viewport()

        self.page = None
        self.live = False

        self.app = QApplication.instance()

        # V4 布局 2 停用装填，保留原装填条专用刷新逻辑供查阅。

        # self.timer = QTimer(self)
        # self.timer.setSingleShot(True)

        # self.timer.timeout.connect(
        #     self.vp.update
        # )

        # 独立玩家设置

        prefs = self.w.ui_prefs

        raw = prefs.datalink_player_display

        self.opt = options(raw)

        old = raw.get("hotkey_key")

        key = (
            key_text(
                QKeySequence.fromString(
                    old,
                    FORMAT,
                )
            )
            if isinstance(old, str)
            else ""
        )

        # 默认玩家快捷键为 F3
        # 兼容旧配置已经将 F3 用于切图的情况

        if not key or occupied(
            self.w,
            key,
            maps.hotkey,
        ):

            key = next(
                f"F{i}"
                for i in range(3, 25)
                if not occupied(
                    self.w,
                    f"F{i}",
                    maps.hotkey,
                )
            )

        self.opt["hotkey_key"] = key

        prefs.datalink_player_display = (
            self.opt
        )

        self.combo = QKeySequence.fromString(
            key,
            FORMAT,
        )[0]

        self.reset()

        # 监听原项目侧栏切换
        # 只有当前战况页面允许玩家信息显示

        self.w.sidebar_stack.currentChanged.connect(
            self.sync
        )

    # --------------------------------------------------
    # 状态与设置
    # --------------------------------------------------

    def reset(self):
        """清除临时状态，不修改用户偏好。"""

        self.on = False

        # self.timer.stop()

        # self.bars = {}

        self.me = None
        self.frame = None
        self.nick = None

        self.status = "等待数据链数据"

        self.heading = 0

        self.raw = {}

        self.vp.update()

    def set_follow_option(self, key, value, *, from_wheel=False, apply_view=True):
        """跟随偏好独立保存，不重置玩家信息快捷键的激活状态。"""
        value = follow_value(key, value)
        if self.opt[key] == value:
            return
        self.opt[key] = value
        self.w._save_ui_prefs(defer=from_wheel and key == "follow_zoom")
        if key == "follow_enabled" and apply_view:
            self.m.follow.sync_view()
        elif not from_wheel:
            self.m.follow.option_changed(key)
        if self.page is not None:
            self.page.sync_follow()

    def save(self):
        """设置变化后立即保存。"""

        self.on = False

        self.combo = QKeySequence.fromString(
            self.opt["hotkey_key"],
            FORMAT,
        )[0]

        self.w._save_ui_prefs()

        self.vp.update()

    def sync(self, *_):
        """同步地图、页面、快照与本人身份。"""

        m = self.m

        live = (
            m.active
            and m.timer.isActive()
            and m.v._base is not None
            and (
                self.w.ui_prefs.sidebar_collapsed
                or self.w.sidebar_stack.currentWidget() is self.w.live_scroll
            )
        )

        # 进入或离开当前战况

        if live != self.live:

            self.live = live

            self.reset()

            if live:

                self.tracking = (
                    self.vp.hasMouseTracking()
                )

                self.vp.setMouseTracking(True)

                self.app.installEventFilter(self)

            else:

                self.app.removeEventFilter(self)

                self.vp.setMouseTracking(
                    self.tracking
                )

        s = m.layer.frame

        nick = self.w.cfg.identity.my_nick

        # 只在新帧或昵称发生变化时重新计算本人

        if s is not self.frame or nick != self.nick:

            if (
                self.frame is None
                or s is None
                or stream(s) != stream(self.frame)
            ):

                # self.bars.clear()
                self.heading = 0

            me, self.status = identify(
                None if m.layer.stale else s,
                nick,
            )

            # 换人、换车或失去匹配时清除旧朝向

            if (
                nick != self.nick
                or me is None
                or self.me is None
                or not me.entity_id
                or me.entity_id != self.me.entity_id
            ):

                self.heading = 0

            # 本人朝向偶尔缺失时保留最近有效值

            if me is not None and me.yaw is not None:

                self.heading = angle(me.yaw)

            self.me = me
            self.nick = nick
            self.frame = s

            # 玩家文字和身份只使用当前原始快照

            self.raw = {}

            if live and s is not None:

                for part, rows in (
                    ("p", s.players),
                    ("u", s.units),
                ):

                    for r in rows:

                        if r.enemy:

                            self.raw[
                                row_key(part, r, s.seq)
                            ] = r

            if live:
                self.vp.update()

        # 玩家设置页面打开时同步身份状态

        if (
            self.page is not None
            and self.page.isVisible()
        ):

            self.page.show_identity()

    # --------------------------------------------------
    # 鼠标与快捷键
    # --------------------------------------------------

    def eventFilter(self, obj, e):

        t = e.type()

        # 鼠标移动只请求地图重绘
        # 不拦截原地图鼠标事件

        if obj is self.vp and t in (
            E.MouseMove,
            E.Enter,
            E.Leave,
        ):

            self.vp.update()

        hold = (
            self.opt["hotkey_mode"] == "hold"
        )

        # 按住模式需要处理松开与失焦

        if hold and self.on:

            if (
                (
                    t == E.WindowDeactivate
                    and obj is self.w
                )
                or (
                    t == E.FocusIn
                    and isinstance(obj, EDIT)
                )
            ):

                self.on = False
                self.vp.update()

            elif (
                t == E.KeyRelease
                and not e.isAutoRepeat()
            ):

                mod = MODS.get(e.key())

                if (
                    e.key() == self.combo.key()
                    or (
                        mod
                        and self.combo.keyboardModifiers()
                        & mod
                    )
                ):

                    self.on = False
                    self.vp.update()

        # 仅主窗口处于前台时响应
        # 输入框、弹窗、菜单期间不触发

        if (
            t != E.KeyPress
            or e.keyCombination() != self.combo
            or self.app.activeWindow() is not self.w
            or self.app.activeModalWidget()
            or self.app.activePopupWidget()
            or isinstance(
                self.app.focusWidget(),
                EDIT,
            )
        ):

            return False

        # 忽略长按产生的重复切换

        if not e.isAutoRepeat():

            self.on = hold or not self.on

            self.vp.update()

        return True

    # --------------------------------------------------
    # 数据展示圈
    # --------------------------------------------------

    def circle(self, p, area):
        """绘制鼠标展示圈并返回圈中心。

        使用视口逻辑像素。
        半径不随地图缩放改变。
        """

        if not self.live:
            return None

        pos = QCursor.pos()

        q = QPointF(
            self.vp.mapFromGlobal(pos)
        )

        # 排除地图外、黑色留白和悬浮控件

        if (
            not area.contains(q)
            or QApplication.widgetAt(pos)
            is not self.vp
        ):

            return None

        # 原项目仪表层对鼠标透明
        # 额外排除实际显示的仪表区域

        hud = getattr(
            self.m.v,
            "overlay",
            None,
        )

        if hud and hud.flight_active:

            boxes = hud_item_rects(
                hud.width(),
                hud.height(),
                self.m.v.hud_strip_height(),
                hud.items,
                hud.size_px,
            )

            if any(
                rect.contains(q.toPoint())
                for rect in boxes.values()
            ):

                return None

        p.save()

        p.setClipRect(
            area,
            Qt.IntersectClip,
        )

        p.setBrush(Qt.NoBrush)

        pen = QPen(
            QColor(191, 227, 255, 105),
            1.2,
        )

        pen.setDashPattern([4, 3])

        p.setPen(pen)

        radius = self.opt["radius_px"]

        p.drawEllipse(
            q,
            radius,
            radius,
        )

        p.restore()

        return q

    # --------------------------------------------------
    # 本人图标
    # --------------------------------------------------

    def triangle(self, p, q):
        """绘制完全数据链模式的本人三角形。"""

        p.save()

        p.translate(q)

        p.rotate(self.heading)

        p.setPen(
            QPen(QColor("#111111"), 2)
        )

        p.setBrush(Qt.white)

        p.drawPolygon(TRIANGLE)

        p.restore()

    # --------------------------------------------------
    # 位于载具图标下层的盾牌与朝向箭头
    # --------------------------------------------------

    def under(self, p, area, hits):

        p.save()

        p.setClipRect(
            area,
            Qt.IntersectClip,
        )

        p.setBrush(Qt.NoBrush)

        for key, q, r, show in hits:

            # 当前目标不需要保护盾和方向箭头时
            # 直接跳过下层装饰绘制

            if (
                "invuln" not in show
                and "heading" not in show
            ):

                continue

            p.save()

            p.translate(q)

            # 暂定 protect 大于 0 表示无敌保护生效

            if (
                "invuln" in show
                and (r.protect or 0) > 0
            ):

                p.setPen(
                    QPen(
                        QColor("#ffd45c"),
                        1.8,
                    )
                )

                p.drawPolygon(SHIELD)

            # 敌军只旋转小箭头
            # 载具图标保持原方向

            if (
                "heading" in show
                and r.yaw is not None
            ):

                p.rotate(angle(r.yaw))

                for color, width in (
                    ("#101c2b", 3),
                    ("#e3f3ff", 1.4),
                ):

                    p.setPen(
                        QPen(
                            QColor(color),
                            width,
                        )
                    )

                    p.drawPolyline(ARROW)

            p.restore()

        p.restore()

    # --------------------------------------------------
    # V4 布局 2 停用装填绿条及 150 ms 补间
    # --------------------------------------------------

    # def bar(self, key, x, now, keep):
    #     """计算装填条当前显示长度。

    #     X 为后端装填剩余量，满值为 16。
    #     100% 宽度 24px，150% 宽度 36px。

    #     只在新旧长度之间进行视觉补间。
    #     不按真实经过秒数推算装填剩余值。
    #     """

    #     target = min(
    #         36.0,
    #         24 * x / 16,
    #     )

    #     # 首次显示直接使用目标长度

    #     a, b, start = self.bars.get(
    #         key,
    #         (target, target, now),
    #     )

    #     t = (now - start) / 0.15

    #     width = (
    #         b
    #         if t >= 1
    #         else a + (b - a) * t
    #     )

    #     # 新目标到达时，从当前视觉长度继续过渡

    #     if b != target:

    #         a, b, start = (
    #             width,
    #             target,
    #             now,
    #         )

    #     keep[key] = (
    #         a,
    #         b,
    #         start,
    #     )

    #     # 仅过渡期间进行约 30fps 的额外刷新

    #     if (
    #         width != b
    #         and not self.timer.isActive()
    #     ):

    #         self.timer.start(33)

    #     return width

    # --------------------------------------------------
    # 位于载具图标上层的信息与保护时间
    # --------------------------------------------------

    def over(self, p, area, hits):

        # keep = {}

        # now = monotonic()

        p.save()

        p.setClipRect(
            area,
            Qt.IntersectClip,
        )

        scale = (
            p.device().devicePixelRatioF()
        )

        for key, q, r, show in hits:

            x, y = q.x(), q.y()

            # 信息块固定在图标上方
            # 从最下面一行向上排列
            # 底边贴近图标；允许与敌军朝向箭头重叠

            top = y - 6

            labels = lines(
                r,
                self.me,
                self.frame.air_mode,
                show,
            )

            for s in reversed(labels):

                pm = caption(s, scale)

                size = pm.deviceIndependentSize()

                top -= size.height()

                p.drawPixmap(
                    QPointF(
                        x - size.width() / 2,
                        top,
                    ),
                    pm,
                )

            # 无敌剩余时间
            # 时间与盾牌分别判断有效性

            sec = r.super_time

            if (
                "invuln" in show
                and sec
                and isfinite(sec)
                and round(sec, 1) > 0
            ):

                pm = caption(
                    f"{sec:.1f} s",
                    scale,
                    "#ffd45c",
                )

                p.drawPixmap(
                    QPointF(
                        x + 20,
                        y - pm.deviceIndependentSize().height() / 2,
                    ),
                    pm,
                )

            # V4 布局 2 停用装填条
            # 值为零、缺失或关闭时立即隐藏

            # if (
            #     "reload" in show
            #     and (r.reload or 0) > 0
            # ):

            #     width = self.bar(
            #         key,
            #         r.reload,
            #         now,
            #         keep,
            #     )

            #     p.setPen(Qt.NoPen)

            #     p.setBrush(
            #         QColor("#4ade80")
            #     )

            #     p.drawRoundedRect(
            #         QRectF(
            #             x - width / 2,
            #             y + 20,
            #             width,
            #             3,
            #         ),
            #         1.5,
            #         1.5,
            #     )

        # 只保留本帧实际显示的装填条
        # 隐藏、阵亡或数据失效时清除对应补间记录

        # self.bars = keep

        # 快捷信息组激活提示

        if self.on:

            rect = QRectF(
                area.right() - 80,
                area.bottom() - 31,
                72,
                23,
            )

            p.fillRect(
                rect,
                QColor(15, 26, 38, 175),
            )

            p.drawPixmap(
                rect.topLeft() + QPointF(9, 3),
                caption("快捷信息", scale),
            )

        p.restore()
