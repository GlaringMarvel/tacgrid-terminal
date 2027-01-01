"""按同帧关系和三维参考点分级。这里不应用 UI 开关或弹药过滤。"""

from math import dist, floor, isfinite
from typing import NamedTuple

from .map_tracks import AIR_VEHICLES, GROUND, row_key
from .net.protocol import CONFIRMED, RELEASED, REFERENCE_POINT, RELATION_MASK
from .player_info import warning_target
from .warning_options import AIR

RED = (255, 64, 64)
ORANGE = (255, 158, 48)
YELLOW = (255, 255, 0)
CYAN = (0, 255, 255)
BLUE = (80, 160, 255)


class MissileHint(NamedTuple):
    level: str
    rgb: tuple[int, int, int] | None
    style: str | None
    d_m: float
    e_m: float | None

    @property
    def force_icon(self):
        return self.level in ("confirmed", "released", "near_q")


class Assessment(NamedTuple):
    lock_count: int | None
    rockets: dict[tuple, MissileHint]


def _gradient(a, b, x, lo, hi):
    t = min(1.0, max(0.0, (x - lo) / (hi - lo)))
    return tuple(floor(u + (v - u) * t + 0.5) for u, v in zip(a, b))


def classify(row, me, cfg):
    d = dist(row.pos, me.pos)
    q = row.reference_point if row.tracking_flags & REFERENCE_POINT else None
    e = dist(q, me.pos) if q is not None and all(map(isfinite, q)) else None
    relation = row.tracking_flags & RELATION_MASK if row.target_entity_id == me.entity_id else 0
    if relation == CONFIRMED:
        return MissileHint("confirmed", RED, "solid", d, e)

    near, cyan, outer = cfg["q_near_m"], cfg["q_cyan_m"], cfg["q_outer_m"]
    if relation == RELEASED or (e is not None and e <= near):
        red, orange, yellow = cfg["red_km"] * 1000, cfg["orange_km"] * 1000, cfg["yellow_km"] * 1000
        rgb = _gradient(RED, ORANGE, d, red, orange)
        if relation == RELEASED:
            return MissileHint("released", rgb, "solid", d, e)
        if d > orange:
            return MissileHint("near_q", _gradient(ORANGE, YELLOW, d, orange, yellow), "dash", d, e)
        return MissileHint("near_q", rgb, "solid", d, e)
    if e is not None and e <= outer:
        rgb = (_gradient(YELLOW, CYAN, e, near, cyan) if e <= cyan
               else _gradient(CYAN, BLUE, e, cyan, outer))
        return MissileHint("outer_q", rgb, "dot", d, e)
    return MissileHint("none", None, None, d, e)


def evaluate(frame, me, options):
    if not warning_target(frame, me):
        return Assessment(None, {})
    if me.vehicle_type in GROUND:
        cfg = options["ground"]
    elif me.vehicle_type in AIR_VEHICLES:
        cfg = options["air"]
    else:
        cfg = AIR
    rockets = {}
    for row in frame.rockets:
        if row.entity_id and all(map(isfinite, row.pos)):
            rockets[row_key("rocket", row, frame.seq)] = classify(row, me, cfg)
    return Assessment(sum(h.level == "confirmed" for h in rockets.values()), rockets)
