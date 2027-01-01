"""桌面地图的数据链跟随。视角是否由跟随控制与本帧能否居中分开判断。"""

from math import ceil, isfinite
from time import monotonic

from PySide6.QtCore import QRectF, Qt, QTimer

from ...i18n import tr
from .map_tracks import drawable, inside, project, row_key, stream


class PlayerFollow:
    def __init__(self, maps):
        self.m = maps
        self.timer = QTimer(maps, singleShot=True)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self._step)
        self.reset()
        maps.layer.motion.timer.timeout.connect(self._advance)

    def reset(self):
        """仅在退出、开关变化或真正切图时清空手动观察期。"""
        self.timer.stop()
        self._has_snapshot = False
        self._identity = None
        self.fraction = None
        self.dragging = False
        self.manual_at = None
        self.returning = None
        self._need_return = False
        self._view = None
        self.matched = False
        self._last_hint = None

    @property
    def active(self):
        """等待本人或手动查看地图期间，其他自动视角也要让位。"""
        return (self.m.active and self.m.timer.isActive()
                and self.m.player.opt["follow_enabled"])

    def sync_view(self):
        """切换跟随时按当前地图重排，保留原裁切和边缘平移偏好。"""
        self.reset()
        if not self.m.active or not self.m.timer.isActive():
            return
        self.m.cancel_pan()
        self.m.v.apply_view_mode()

    def stop_for_view_change(self):
        """用户主动选择裁切或自动放大，由调用方直接应用选中的布局。"""
        self.reset()
        self.m.player.set_follow_option("follow_enabled", False, apply_view=False)

    def _current_view(self):
        v = self.m.v
        center = QRectF(v.viewport().rect()).center()
        point = v.viewportTransform().inverted()[0].map(center)
        zoom = v.transform().m11() * v._img_w / v._square_viewport()
        return (point.x() / v._img_w, point.y() / v._img_h), zoom

    def restore_layout(self):
        """重排时沿用归一化中心与实际倍率，包括暂时查看整图的 1 倍。"""
        if self._view is not None:
            self.m.v.center_link_player(*self._view)
        else:
            self.m.v.fit_whole_map()

    def manual(self, *, wheel=False):
        """仅由有效滚轮、非零拖动和查看整图调用。"""
        self.timer.stop()
        self.returning = None
        self.fraction = None
        self._need_return = True
        self._view = self._current_view()
        self.dragging = self.m.v._pan_position is not None
        self.manual_at = None if self.dragging else monotonic()
        if wheel:
            self.m.player.set_follow_option("follow_zoom", self._view[1], from_wheel=True)
        self._schedule()

    def release(self):
        if self.dragging:
            self.dragging = False
            self.manual_at = monotonic()
            self._schedule()

    def remaining(self):
        if self.manual_at is None:
            return 0.0
        return max(0.0, self.manual_at + self.m.player.opt["follow_pause_s"] - monotonic())

    def _schedule(self):
        if self.manual_at is not None:
            self.timer.start(ceil(self.remaining() * 1000))
        self._notify()

    def hint(self):
        if self.dragging:
            return tr("手动查看 · 松手后计时")
        seconds = ceil(self.remaining())
        if seconds:
            return tr("手动查看 · {0} 秒后恢复", seconds)
        if not self.matched:
            return tr("等待本人")
        return tr("正在回位") if self.returning else tr("跟随玩家")

    def _notify(self):
        hint = self.hint()
        if hint != self._last_hint:
            self._last_hint = hint
            self.m.v.interaction_changed.emit()

    def option_changed(self, key):
        if not self.active:
            return
        if key == "follow_pause_s":
            self._schedule()
        elif key == "follow_zoom" and self.m.v._base is not None:
            self._view = self._current_view()[0], self.m.player.opt[key]
            self.restore_layout()

    def _target(self):
        """只使用当前底图和同帧识别出的本人，独立于侧栏页面及 8111 连接。"""
        m = self.m
        layer, player = m.layer, m.player
        frame, box = layer.frame, layer.box
        if (m.v._base is None or m.entry is None or box is None or box != m.entry.bounds
                or frame is None or player.frame is not frame or m.directory.frame is not frame
                or layer.stale or monotonic() - frame.received_time >= 3):
            return None

        me = player.me
        if (me is None or not all(map(isfinite, me.pos))
                or not drawable(me, me.vehicle_type, mine=True)):
            return None
        xy = project(me, box)
        if not inside(xy):
            return None
        return row_key("p", me, frame.seq), xy

    def sync(self, *, has_snapshot=True):
        """在 sync_motion 之后更新视角，失效时立即停止旧目标的移动。"""
        self._has_snapshot = has_snapshot
        self._step()

    def _step(self):
        """取帧、图标过渡和回位共用一个更新入口。"""
        if not self.active:
            return
        self._move()
        self._notify()

    def _move(self):
        target = self._target() if self._has_snapshot else None
        self.fraction = None
        if target is None:
            self._identity = None
            self._need_return |= self.matched
            self.matched = False
            self.returning = None
            return

        m = self.m
        key, xy = target
        self.matched = True
        if m.v._pan_position is not None or self.remaining() > 0:
            return
        # 8111 子模式没有数据链友军路径。无稳定编号也只使用当帧投影。
        if m.full and m.player.me.entity_id:
            motion = m.layer.motion
            identity = m.player.nick, stream(m.layer.frame), key
            if self._identity != identity:
                motion.snap(key, xy)
            self._identity = identity
            t = motion.progress()
            position = motion.position(key, xy, t)
            if position != xy:
                self.fraction = t
                xy = position
        else:
            self._identity = None

        zoom = m.player.opt["follow_zoom"]
        if self._need_return:
            now = monotonic()
            if self.returning is None:
                self.manual_at = None
                self.returning = now, *self._current_view()
            start, origin, initial_zoom = self.returning
            t = (now - start) / 0.30
            if t < 1:
                weight = t * t * (3 - 2 * t)
                xy = tuple(a + (b - a) * weight for a, b in zip(origin, xy))
                zoom = initial_zoom + (zoom - initial_zoom) * weight
                if not self.timer.isActive():
                    self.timer.start(min(33, ceil((1 - t) * 300)))
            else:
                self.timer.stop()
                self.returning = None
                self._need_return = False
        self._view = xy, zoom
        m.v.center_link_player(xy, zoom)

    def _advance(self):
        """复用图标动画的刷新节奏，不另取网络快照。"""
        if self.fraction is not None and self.returning is None:
            self._step()
