"""弹药显示选项、数值计算、筛选和文字。

弹药没有队伍字段，颜色及显隐按显示设置和威胁判定处理。
"""

from math import (
    atan2,
    degrees,
    dist,
    hypot,
    isfinite,
    sqrt,
)

from .warning_options import missile_options
from .player_info import (
    GROUPS,
    closure,
    closure_text,
    integer,
)


# 弹药类型

KINDS = (
    ("rocket", "火箭弹"),
    ("bomb", "炸弹"),
)


# 信息显示项目

FIELDS = (
    ("model", "型号"),
    ("distance", "距离"),
    ("altitude", "高度"),
    ("mach", "马赫速度"),
    ("closure", "接近率"),
)


# 键、标签、数值键、默认值、最小值、最大值、步长、单位

RULES = (
    (
        "speed",
        "速度低于",
        "min",
        480,
        0,
        5000,
        10,
        " m/s",
    ),
    (
        "closure",
        "接近率低于",
        "min",
        340,
        -5000,
        5000,
        10,
        " m/s",
    ),
    (
        "distance",
        "距离大于",
        "max_km",
        30.0,
        0.1,
        500.0,
        0.5,
        " km",
    ),
)


def options(raw):
    """读取弹药偏好，缺失字段使用默认值。"""

    def obj(v):
        return v if isinstance(v, dict) else {}

    def flag(v, default):
        return v if type(v) is bool else default

    result = {"missile_warning": missile_options(obj(raw).get("missile_warning"))}

    for kind, _ in KINDS:

        src = obj(obj(raw).get(kind))

        filters = {}

        cfg = {
            "draw": flag(src.get("draw"), True),
            "filters": filters,
        }

        # 火箭弹默认开启三项筛选。
        # 炸弹保留相同的数值，默认关闭筛选。

        for name, _, field, default, lo, hi, _, _ in RULES:

            item = obj(
                obj(src.get("filters")).get(name)
            )

            v = item.get(field)

            if (
                type(v) not in (int, float)
                or not lo <= v <= hi
            ):
                v = default

            filters[name] = {
                "on": flag(
                    item.get("on"),
                    kind == "rocket",
                ),
                field: (
                    round(v, 1)
                    if name == "distance"
                    else int(v)
                ),
            }

        # 默认列只显示型号、距离。
        # 快捷列、圈内列全部显示。

        for group, _ in GROUPS:

            saved = obj(src.get(group))

            cfg[group] = {
                k: flag(
                    saved.get(k),
                    group != "default"
                    or k in ("model", "distance"),
                )
                for k, _ in FIELDS
            }

        result[kind] = cfg

    return result


def heading(vel, last):
    """根据当前水平运动方向取得地图图标朝向。

    0度为屏幕上方，顺时针增加。
    水平运动过小时保留上次有效方向。
    """

    x, _, z = vel

    if (
        not all(map(isfinite, vel))
        or hypot(x, z) < 1.0
    ):
        return last

    return degrees(atan2(x, z)) % 360


def metrics(row, me, air):
    """计算当前快照中的三维速度、距离和接近率。"""

    speed = (
        hypot(*row.vel)
        if all(map(isfinite, row.vel))
        else None
    )

    distance = (
        dist(me.pos, row.pos)
        if me is not None
        else None
    )

    rate = (
        closure(
            me,
            row.pos,
            row.vel,
            distance,
        )
        if air
        else None
    )

    return speed, distance, rate


def allowed(filters, values):
    """判断是否通过全部已开启的筛选。

    缺失数值跳过对应条件。
    比较使用未舍入值。
    """

    speed, distance, rate = values

    s = filters["speed"]
    d = filters["distance"]
    c = filters["closure"]

    return not (
        (
            s["on"]
            and speed is not None
            and speed < s["min"]
        )
        or (
            d["on"]
            and distance is not None
            and distance > d["max_km"] * 1000
        )
        or (
            c["on"]
            and rate is not None
            and rate < c["min"]
        )
    )


def sound_speed(height):
    """按照标准大气温度分层计算当地声速。"""

    h = min(
        84.852,
        max(0.0, height / 1000),
    )

    for base, temp, slope in (
        (71, 214.65, -2.0),
        (51, 270.65, -2.8),
        (47, 270.65, 0.0),
        (32, 228.65, 2.8),
        (20, 216.65, 1.0),
        (11, 216.65, 0.0),
        (0, 288.15, -6.5),
    ):

        if h >= base:

            return sqrt(
                1.4
                * 287.05287
                * (temp + slope * (h - base))
            )


def lines(row, values, show):
    """按设置产生当前弹药的信息文字。"""

    speed, distance, rate = values

    h = row.pos[1]

    # 型号

    if (
        show["model"]
        and row.id
        and row.id.strip()
    ):

        yield " ".join(
            row.id.strip().splitlines()
        )

    # 距离

    if show["distance"] and distance is not None:

        if distance < 1000:

            yield f"距我 {integer(distance)} m"

        else:

            yield f"距我 {distance / 1000:.2f} km"

    # 高度

    if show["altitude"]:

        yield f"高 {integer(h)} m"

    # 马赫速度

    if show["mach"] and speed is not None:

        mach = integer(
            speed / sound_speed(h) * 10
        ) / 10

        yield f"{mach:.1f} 马赫"

    # 接近率

    if show["closure"] and rate is not None:

        yield closure_text(rate)
