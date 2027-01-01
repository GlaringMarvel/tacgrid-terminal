"""数据链地图实体跟踪、阵亡记录与残影。"""

from dataclasses import dataclass
from math import isfinite


GROUND = {
    "exp_SPAA": "spaa",
    "exp_tank": "medium_tank",
    "exp_heavy_tank": "heavy_tank",
    "exp_tank_destroyer": "tank_destroyer",
}

AIR_VEHICLES = frozenset({
    "exp_bomber",
    "exp_assault",
    "exp_fighter",
    "exp_helicopter",
})
TYPES = set(GROUND) | AIR_VEHICLES

# 载具图标的屏幕方盒边长（像素）默认值与允许范围。
# 只控制数据链载具图标；8111 原项目图标、箭头与弹药图标保持原尺寸。
AIR_ICON_PX = 18
GROUND_ICON_PX = 24
ICON_PX_MIN = 12
ICON_PX_MAX = 48

# 出生点图标不透明度（百分比）默认值与允许范围；按当前底图类型自动选用。
SPAWN_OPACITY_GROUND = 20
SPAWN_OPACITY_AIR = 50
SPAWN_OPACITY_MIN = 0
SPAWN_OPACITY_MAX = 100

# 与后端 PlayerCollation::CollateSlotRow 的脏坐标容差一致。
ZERO_POSITION_EPS = 0.01


def drawable(row, kind, *, mine=False):
    """数据层面是否会绘制实时图标；不含地图范围和视口裁剪。

    与 Layer.paint() 的实时图标过滤条件保持一致：
    阵亡、三轴零坐标、无载具分类（本人三角形除外）都不绘制。
    """

    return (
        row.state == 0
        and all(map(isfinite, row.pos))
        and not all(abs(v) < ZERO_POSITION_EPS for v in row.pos)
        and (bool(kind) or mine)
    )


def spawn_opacity(opt, air):
    """按当前底图类型返回出生点图标不透明度（0..1）。"""

    key = "spawn_opacity_air" if air else "spawn_opacity_ground"

    return opt[key] / 100.0


def options(raw):
    """读取地图显示设置。"""

    d = {}

    d["show_grid"] = raw.get("show_grid") is not False

    for k in ("edge", "enemy", "friend", "ghost", "hold"):
        d[k] = raw.get(k) is True

    for k, default, limit in (
        ("enemy_s", 120, 1800),
        ("friend_s", 120, 1800),
        ("ghost_s", 30, 600),
    ):
        v = raw.get(k)
        d[k] = v if type(v) is int and 5 <= v <= limit else default

    for k, default in (
        ("air_icon_px", AIR_ICON_PX),
        ("ground_icon_px", GROUND_ICON_PX),
    ):
        v = raw.get(k)
        d[k] = v if type(v) is int and ICON_PX_MIN <= v <= ICON_PX_MAX else default

    for k, default in (
        ("spawn_opacity_ground", SPAWN_OPACITY_GROUND),
        ("spawn_opacity_air", SPAWN_OPACITY_AIR),
    ):
        v = raw.get(k)
        d[k] = v if type(v) is int and SPAWN_OPACITY_MIN <= v <= SPAWN_OPACITY_MAX else default

    return d


def project(row, box):
    """转换为地图归一化坐标，保留地图外的坐标。"""

    left, bottom, w, h = box
    x, _, z = row.pos

    return (x - left) / w, (bottom + h - z) / h


def inside(xy):
    return 0 <= xy[0] <= 1 and 0 <= xy[1] <= 1


def stream(s):
    """判断后端数据模式是否发生变化。"""

    return s.stream_epoch, s.mode, s.mode_version, s.fallback, s.air_mode, s.version


def new_stream(prev, s):
    """UI 可多次读到同一个关键帧，也可能直接跳到下一普通帧。"""
    return (prev is not None and s is not prev and
            (s is None or (s.keyframe and not s.fallback)
             or stream(s) != stream(prev) or s.seq < prev.seq))


def row_key(part, row, seq):
    """返回实体的跨帧连续性键。

    正常使用后端下发的稳定 entity_id；编号为 0（无可靠身份）时带上 seq 和槽号，
    保证该行只在本帧内唯一，不与前后帧的行误认为同一实体。
    """

    if row.entity_id:
        return part, row.entity_id

    return part, 0, seq, row.slot


@dataclass
class Dot:
    """统一地图图标记录，保留原始数据供后续扩展。"""

    row: object
    kind: str
    side: str
    xy: tuple


@dataclass
class Cross:
    """一次独立的阵亡事件。"""

    key: tuple
    owner: str
    side: str
    xy: tuple
    end: float


@dataclass
class Ghost:
    """敌军玩家或载具最后一次有效可绘制时的信息。"""

    dot: Dot
    end: float
    step: int = 0


class Tracks:

    def __init__(self):

        self.rows = {}
        self.ammo = []

        self.crosses = []
        self.ghosts = {}

        # 每个仍在本局的稳定编号最后一次可绘制快照
        # 用于存活但本帧信息无效时留下最后位置残影

        self.last_drawable = {}

        self.roster = {}
        self.left = set()

    def expire(self, now):
        """按实际时间移除到期记录。"""

        n = len(self.crosses) + len(self.ghosts)

        self.crosses = [
            c for c in self.crosses
            if c.end > now
        ]

        expired = [
            key for key, g in self.ghosts.items()
            if g.end <= now
        ]

        for key in expired:

            self.ghosts.pop(key, None)

            # 定时残影到期后不再自动补回

            self.last_drawable.pop(key, None)

        return n != len(self.crosses) + len(self.ghosts)

    def observe(self, prev, s, box, full, opt):
        """处理一份新快照。

        prev=None 表示首次读取或按新界面模式重建，
        不从这一帧生成新的阵亡或消失事件。
        """

        now = s.received_time

        change = (
            prev is not None
            and stream(prev) != stream(s)
        )

        continuous = (
            prev is not None
            and not change
            and 0 <= now - prev.received_time <= 2
        )

        if change or s.fallback:
            self.ghosts.clear()
            self.last_drawable.clear()

        # --------------------------------------------------
        # 玩家名单
        # 玩家整行消失，立即清除相关阵亡记录
        # --------------------------------------------------

        names = {}

        for r in s.players:

            key = row_key("p", r, s.seq)

            names[key] = r.player_id or ""

        present = set(names.values())

        self.left.update(
            name for name in self.roster.values()
            if name
        )

        self.left.difference_update(present)

        self.roster = names

        self.crosses = [
            c for c in self.crosses
            if (full or c.side == "enemy")
            and c.owner not in self.left
            and (
                c.key[0] != "p"
                or (
                    c.key in names
                    and (
                        not c.owner
                        or names[c.key] == c.owner
                    )
                )
            )
        ]

        # --------------------------------------------------
        # 玩家和载具实体
        # --------------------------------------------------

        old, self.rows = self.rows, {}

        for part, rows in (
            ("p", s.players),
            ("u", () if s.fallback else s.units),
        ):

            for r in rows:

                key = row_key(part, r, s.seq)

                if not full and not r.enemy:
                    continue

                before = old.get(key)
                a = before.row if before else None

                # 已经离局玩家的关联载具
                if part == "u" and r.player_id in self.left:
                    continue

                side = "enemy" if r.enemy else "friend"

                kind = (
                    r.vehicle_type
                    if r.vehicle_type in TYPES
                    else ""
                )

                if (
                    part == "u"
                    and kind == "exp_fighter"
                    and not r.player_id
                ):
                    kind = "drone"

                xy = project(r, box)

                self.rows[key] = Dot(
                    r,
                    kind,
                    side,
                    xy,
                )

                # ------------------------------------------
                # 阵亡事件
                # ------------------------------------------

                if not (
                    continuous
                    and a
                    and a.state == 0
                    and r.state != 0
                    and opt[side]
                    and before.kind
                    and a.enemy == r.enemy
                ):
                    continue

                # 明确换人或换车时不生成旧实体的阵亡叉
                if (
                    a.player_id
                    and r.player_id
                    and a.player_id != r.player_id
                    or a.vehicle_id
                    and r.vehicle_id
                    and a.vehicle_id != r.vehicle_id
                ):
                    continue

                if not all(map(isfinite, xy)):
                    xy = before.xy

                if inside(xy):

                    self.crosses.append(
                        Cross(
                            key,
                            r.player_id or a.player_id or "",
                            side,
                            xy,
                            now + opt[side + "_s"],
                        )
                    )

        # --------------------------------------------------
        # 存活残影
        # 编号仍在当前有效快照中、仍存活，但按实时图标规则
        # 本帧不绘制时，用最后一次有效位置显示残影。
        # 编号缺席 = 退出本局；阵亡 = 只用阵亡标记；
        # 编号 0 无稳定身份，不生成跨帧残影。
        # --------------------------------------------------

        present_ids = {
            r.entity_id
            for rows in (s.players, s.units)
            for r in rows
            if r.entity_id
        }

        # 编号不在当前有效快照中 = 该单位已退出本局
        # 立即清掉最后位置与残影，不生成新事件

        for key in list(self.ghosts):
            if key[1] not in present_ids:
                self.ghosts.pop(key, None)

        for key in list(self.last_drawable):
            if key[1] not in present_ids:
                self.last_drawable.pop(key, None)

        ghost_on = opt["ghost"] and not s.fallback

        for key, d in self.rows.items():

            # 编号 0 无稳定身份

            if not d.row.entity_id:

                self.ghosts.pop(key, None)
                self.last_drawable.pop(key, None)

                continue

            # 非敌方或阵亡：只用阵亡标记，不保留残影

            if d.side != "enemy" or d.row.state != 0:

                self.ghosts.pop(key, None)
                self.last_drawable.pop(key, None)

                continue

            # 当前符合实时图标的绘制判断：
            # 图标已恢复（或仍正常），清除该编号残影

            if drawable(d.row, d.kind):

                self.ghosts.pop(key, None)

                # 只把地图范围内可绘制的数据记为最后有效位置

                if inside(d.xy):
                    self.last_drawable[key] = d

                continue

            # 仍存活但本帧不参与绘制（零坐标/载具分类暂缺）：
            # 保持已有残影，或从最后有效位置生成

            if ghost_on and key not in self.ghosts:

                last = self.last_drawable.get(key)

                if last is not None:

                    end = (
                        float("inf")
                        if opt["hold"]
                        else now + opt["ghost_s"]
                    )

                    self.ghosts[key] = Ghost(last, end)

        if ghost_on and prev is not None and prev is not s:

            # 每份有效新快照推进一次
            for g in self.ghosts.values():
                g.step = min(20, g.step + 1)

        # --------------------------------------------------
        # 火箭弹和炸弹
        # 保留原始记录，后续可以增加单独的图标功能
        # --------------------------------------------------

        self.ammo = []

        if not s.fallback:

            for kind, rows in (
                ("rocket", s.rockets),
                ("bomb", s.bombs),
            ):

                for r in rows:

                    if not all(map(isfinite, r.pos)):
                        continue
                    xy = project(r, box)

                    # v4 屏外威胁需要真实投影，不能提前截断到地图边缘。
                    if inside(xy) or (kind == "rocket" and s.version == 4 and r.tracking_flags):

                        self.ammo.append(
                            Dot(r, kind, "ammo", xy)
                        )
