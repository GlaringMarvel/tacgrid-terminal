"""数据链当前对局的玩家、临时标记和已保存的队友。只在 UI 线程使用。"""

from time import monotonic
from typing import NamedTuple

from PySide6.QtCore import QObject, Signal

from ...agent.roster import normalize_key
from .map_tracks import row_key, new_stream
from .player_info import identify


class Player(NamedTuple):
    eid: int
    enemy: bool
    name: str
    vehicle: str
    dead: bool
    mine: bool
    locked: bool
    squad: bool
    marked: bool


class PlayerDirectory(QObject):
    changed = Signal()
    squad_changed = Signal()

    def __init__(self, win):
        super().__init__(win)

        self.w = win

        self.frame = None
        self.since = 0.0
        self.stale = False

        # 当前对局上下文，防止旧右键菜单操作到新局玩家
        self.epoch = 0

        # 只保存稳定玩家编号，不持久化
        self.marks = set()

        self._last = None

        self.rebuild()

    @property
    def names(self):
        return self.w.ui_prefs.datalink_squadmates

    def boundary(self):
        """明确的新局边界。"""

        self.since = monotonic()
        self.frame = None
        self.stale = False

        self.epoch += 1
        self.marks.clear()

        self.rebuild()

    def accept(self, s):
        """接收网络层已经提供的最新有效快照。"""

        prev = self.frame
        nick = self.w.cfg.identity.my_nick
        if s is not None and (
            s.received_time <= self.since or monotonic() - s.received_time >= 3
            or (s.viewer_nick is not None and s.viewer_nick != nick.strip())
        ):
            s = None

        boundary = new_stream(prev, s)
        if boundary:
            # 不改 since，触发切房的首帧本身仍然有效。
            self.epoch += 1
            self.marks.clear()
        if s is None:
            self.stale = prev is not None or self.stale
            self.frame = None
        elif prev is None or boundary or s.seq != prev.seq:
            self.frame = s
            self.stale = False

            # 只清理新有效快照中已经消失的玩家
            # 阵亡玩家仍然存在于 players 中，因此保留标记
            self.marks.intersection_update(
                ("p", r.entity_id)
                for r in s.players
                if r.entity_id
            )

        if (
            self.frame is not prev
            or self.nick != nick
        ):
            self.rebuild()

        return self.frame

    def expired(self):
        return (self.frame is None or self.stale
                or monotonic() - self.frame.received_time >= 3)

    def rebuild(self):
        """重新计算列表和地图使用的玩家状态。"""

        f = self.frame

        self.nick = self.w.cfg.identity.my_nick

        own = normalize_key(self.nick)

        candidate, _ = identify(
            f,
            self.nick,
            include_dead=True,
        )

        saved = {
            normalize_key(n)
            for n in self.names
        }

        by_key = {}

        for r in (() if f is None else f.players):

            k = row_key("p", r, f.seq)

            name = r.player_id or ""
            nk = normalize_key(name)

            # 本人禁止标记和设为队友
            # 阵亡候选行仍然禁止操作
            locked = (
                not r.enemy
                and (
                    r is candidate
                    or bool(own and nk == own)
                )
            )

            by_key[k] = Player(
                r.entity_id,
                r.enemy,
                name,
                r.vehicle_id or "",  # 具体载具型号；vehicle_type 只用于地图图标分类
                r.state != 0,
                r is candidate and r.state == 0,
                locked,
                not r.enemy and not locked and nk in saved,
                not locked and k in self.marks,
            )

        # 零编号的地图键每帧都可能变化。
        # 列表本身不比较 seq、位置和朝向。

        self.by_key = by_key

        self.rows = tuple(by_key.values())

        state = (
            self.rows,
            self.nick,
            self.stale,
            f is None,
            bool(self.marks),
        )

        if state != self._last:

            self._last = state

            self.changed.emit()

    def set_mark(self, eid, on):
        """添加或取消一个玩家标记。"""

        k = ("p", eid)

        r = self.by_key.get(k)

        if self.expired() or not eid or r is None or r.locked:
            return

        if on:
            self.marks.add(k)
        else:
            self.marks.discard(k)

        self.rebuild()

    def clear_marks(self):
        """清空敌我双方所有临时标记。"""

        self.marks.clear()

        self.rebuild()

    def set_squad(self, name, on):
        """添加或删除已保存的组队队友昵称。"""

        name = name.strip()

        key = normalize_key(name)

        old = self.names

        rest = [
            n for n in old
            if normalize_key(n) != key
        ]

        msg = self.w.statusBar().showMessage

        if on:

            if not key:
                msg("请输入玩家 ID", 3000)
                return False

            if (
                key == normalize_key(self.w.cfg.identity.my_nick)
                or any(
                    r.locked
                    and normalize_key(r.name) == key
                    for r in self.rows
                )
            ):
                msg("不能把本人保存为队友", 3000)
                return False

            if len(rest) != len(old):
                msg("该昵称已保存", 3000)
                return False

            rest.append(name)

        prefs = self.w.ui_prefs

        prefs.datalink_squadmates = rest

        # 使用原项目的原子写盘方法
        if prefs.save(self.w.data_root) is None:

            prefs.datalink_squadmates = old

            msg("队友名单保存失败", 5000)

            return False

        self.rebuild()

        self.squad_changed.emit()

        return True
