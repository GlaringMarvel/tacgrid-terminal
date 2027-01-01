"""敌方玩家的三维炮口方向和前向射线偏离量。"""

from math import hypot, isfinite
from typing import NamedTuple

from .map_tracks import row_key
from .player_info import warning_target


class GunHint(NamedTuple):
    horizontal: bool
    distance: float | None
    strength: float


def assess(row, me, cfg):
    u = row.gun_direction
    if (not row.enemy or row.state or not row.entity_id or u is None
            or not all(map(isfinite, row.pos)) or not abs(hypot(*u) - 1) <= 0.001):
        return None
    horizontal = hypot(u[0], u[2]) > 1e-6
    idle = GunHint(horizontal, None, 0.0)
    if me is None:
        return idle
    x, y, z = (a - b for a, b in zip(row.pos, me.pos))
    dx, dy, dz = u
    # 先在真实三维空间判断前后，再把椭球缩放为球。
    if x * dx + y * dy + z * dz >= 0:
        return idle
    y /= cfg["vertical_ratio"]
    dy /= cfg["vertical_ratio"]
    den = dx * dx + dy * dy + dz * dz
    if not isfinite(den) or den <= 1e-18:
        return idle
    t = max(0.0, -(x * dx + y * dy + z * dz) / den)
    distance = hypot(x + t * dx, y + t * dy, z + t * dz)
    if not isfinite(distance):
        return idle
    start, full = cfg["start_m"], cfg["full_m"]
    strength = max(0.0, min(1.0, (start - distance) / (start - full)))
    return GunHint(horizontal, distance, strength)


def evaluate(frame, me, cfg):
    guns = {}
    if frame is None or frame.version != 4 or frame.air_mode or frame.fallback:
        return guns
    target = me if warning_target(frame, me) else None
    for row in frame.players:
        hint = assess(row, target, cfg)
        if hint is not None:
            guns[row_key("p", row, frame.seq)] = hint
    return guns


def opacity(cfg, strength):
    lo, hi = cfg["min_opacity_pct"], cfg["max_opacity_pct"]
    return (lo + (hi - lo) * strength) / 100 if strength > 0 else 0.0
