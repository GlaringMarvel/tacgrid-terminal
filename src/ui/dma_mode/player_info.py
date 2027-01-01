"""数据链玩家信息规则、身份识别和数值计算。"""

from math import copysign, dist, hypot, isfinite

from ...agent.roster import is_self, normalize_key
from .warning_options import aim_options


# 玩家设置页面的信息矩阵

FIELDS = (
    ("player", "玩家 ID"),
    ("vehicle", "载具型号"),
    ("distance", "与本人距离"),
    ("altitude", "高度"),
    ("heading", "车体朝向"),
    ("gun_heading", "炮口朝向"),
    # ("reload", "装填时间"),  # V4 布局 2 停用装填
    ("invuln", "无敌保护"),
    ("speed", "速度（空战）"),
    ("closure", "接近率（空战）"),
)


# 三套独立保存的信息设置

GROUPS = (
    ("default", "默认"),
    ("hotkey", "快捷"),
    ("circle", "圈内"),
)

PAUSE_RANGE = (1, 30)
ZOOM_RANGE = (0.25, 50.0)


def follow_value(key, value):
    """读取偏好和调整跟随设置共用同一范围，倍率保留实际精度。"""
    if key == "follow_enabled":
        return value is True
    if key == "follow_pause_s":
        if type(value) is not int:
            return 3
        return max(PAUSE_RANGE[0], min(PAUSE_RANGE[1], value))
    if key == "follow_zoom":
        if type(value) is int or (type(value) is float and isfinite(value)):
            return max(ZOOM_RANGE[0], min(ZOOM_RANGE[1], value))
        return 2.0
    raise KeyError(key)


def options(raw):
    """读取玩家信息设置，缺失字段使用默认值。"""

    raw = raw if isinstance(raw, dict) else {}
    out = {"aim_warning": aim_options(raw.get("aim_warning"))}

    for group, _ in GROUPS:

        src = raw.get(group)

        src = src if isinstance(src, dict) else {}

        # 新配置只在默认列勾选玩家 ID 和距我。
        # 已经保存的 True、False 都保留。

        out[group] = {
            k: (
                src[k]
                if type(src.get(k)) is bool
                else (
                    group != "default"
                    or k in ("player", "distance")
                )
            )
            for k, _ in FIELDS
        }

    radius = raw.get("radius_px")

    out["radius_px"] = (
        max(10, min(4096, radius))
        if type(radius) is int
        else 120
    )

    out["hotkey_mode"] = (
        "toggle"
        if raw.get("hotkey_mode") == "toggle"
        else "hold"
    )

    for key in ("follow_enabled", "follow_pause_s", "follow_zoom"):
        out[key] = follow_value(key, raw.get(key))

    return out


def active_fields(opt, on, in_circle):
    """取得指定目标实际使用的信息集合。

    显示优先级：
    1. 圈内目标只使用圈内列。
    2. 圈外或无圈时，快捷键激活使用快捷列。
    3. 其他情况使用默认列。

    三套设置完全独立，不进行并集合并。
    圈内列为空时，圈内目标只保留载具图标。
    """

    if in_circle:

        group = "circle"

    else:

        group = (
            "hotkey"
            if on
            else "default"
        )

    return frozenset(
        k
        for k, _ in FIELDS
        if opt[group][k]
    )


def identify(frame, nick, *, include_dead=False):
    """从当前玩家段中识别本人。

    优先完整昵称匹配。
    没有完整匹配时再使用原项目的昵称匹配规则。
    多人匹配时暂不认定本人。
    include_dead=True 时，本人已阵亡也返回候选行（供玩家列表仅锁定操作）；
    默认 False，保持原玩家信息显示的“本人已阵亡”行为。
    """

    name = normalize_key(nick)

    if not name:
        return None, "尚未设置游戏昵称"

    if frame is None:
        return None, "等待数据链数据"

    # 本人只可能来自 players 段的友军行
    # 不从 units 或图标绘制列表猜测本人

    friends = [
        r
        for r in frame.players
        if not r.enemy and r.player_id
    ]

    # 第一优先级：完整昵称

    hits = [
        r
        for r in friends
        if normalize_key(r.player_id) == name
    ]

    # 第二优先级：兼容原项目的战队前缀匹配

    if not hits:

        hits = [
            r
            for r in friends
            if is_self(r.player_id, nick)
        ]

    if not hits:
        return None, "当前未匹配到本人"

    if len(hits) > 1:
        return None, "昵称匹配存在歧义"

    # 先确认身份，再判断存活
    # 避免本人阵亡后认成昵称相似的友军

    if hits[0].state != 0:

        return (
            hits[0] if include_dead else None
        ), "本人已阵亡"

    if not all(map(isfinite, hits[0].pos)):
        return (hits[0] if include_dead else None), "本人位置无效"
    return hits[0], "已识别本人"


def warning_target(frame, me):
    """个人告警只认当前正式帧内唯一、存活且位置有效的友方本人。"""
    return (frame is not None and frame.version == 4 and not frame.fallback
            and me is not None and not me.enemy and not me.state and me.entity_id != 0
            and me.entity_id not in frame.ambiguous_entity_ids
            and all(map(isfinite, me.pos)) and any(r is me for r in frame.players))


def angle(yaw):
    """数据链水平朝向转换为地图屏幕角度。

    后端 yaw：16 位数值表示完整一圈，以地图水平面 +X 为 0。
    地图 +X→右、+Z→上，绘制用 0=屏幕上方、顺时针增大的角度。

    因此屏幕角 = (90° − 游戏 yaw) mod 360°。
    """

    return (90.0 - yaw * 360.0 / 65536) % 360.0


def integer(x):
    """按照四舍五入处理正负数。"""

    return int(copysign(int(abs(x) + 0.5), x))


def closure(me, pos, velocity, distance):
    """三维接近率，正数表示接近。

    返回未舍入的原始值，供显示和筛选共用。
    """

    if (
        not distance
        or me is None
        or me.air_vel is None
        or velocity is None
    ):
        return None

    if (
        not all(map(isfinite, me.air_vel))
        or not all(map(isfinite, velocity))
    ):
        return None

    return sum(
        (b - a) * (u - w)
        for a, b, u, w in zip(
            me.pos,
            pos,
            me.air_vel,
            velocity,
        )
    ) / distance


def closure_text(value):
    """统一玩家与弹药的接近率显示格式。"""

    n = integer(value)

    return (
        f"接近率 {n:+d} m/s"
        if n
        else "接近率 0 m/s"
    )


def lines(r, me, air, show):
    """生成图标上方的信息行。

    r    当前敌军原始数据行
    me   当前本人原始数据行，未识别时为 None
    air  当前快照是否为空战数据模式
    show 当前生效的信息项
    """

    result = []

    # player_id 是玩家昵称
    # vehicle_id 是载具型号
    # vehicle_type 只用于载具图标分类

    for k, text in (
        ("player", r.player_id),
        ("vehicle", r.vehicle_id),
    ):

        if k in show and text and text.strip():

            result.append(
                " ".join(text.splitlines())
            )

    # 三维直线距离，包含高度差

    d = (
        dist(me.pos, r.pos)
        if me is not None
        else None
    )

    if "distance" in show and d is not None:

        m = integer(d)

        result.append(
            f"距我 {m} m"
            if m < 1000
            else f"距我 {m / 1000:.2f} km"
        )

    # 高度与速度共用一行

    parts = []

    if "altitude" in show:

        parts.append(
            f"高 {integer(r.pos[1])} m"
        )

    v = r.air_vel if air else None

    valid = (
        v is not None
        and all(map(isfinite, v))
    )

    if "speed" in show and valid:

        parts.append(
            f"速 {integer(hypot(*v))} m/s"
        )

    if parts:
        result.append(" · ".join(parts))

    # 接近率
    # 玩家和弹药共用同一计算方式

    if "closure" in show and valid:

        rate = closure(
            me,
            r.pos,
            v,
            d,
        )

        if rate is not None:
            result.append(
                closure_text(rate)
            )

    return result
