"""Estimate ground battle tickets from live capture points and HUD deaths.

职责: 用本帧占领点归属推算双方票数差, 再按占领流失速度 + 阵亡扣票外推落败方剩余时间。
输入输出: 输入 map_obj 帧、/hudmsg 阵亡事件、roster.side_of; 输出观察是否可用与 seconds_left(秒|None)。
被谁调用: main_window 每帧 observe、击杀流里 record_death/resolve_deaths、_refresh_ticket_eta 取 seconds_left。
注意: 只有 1 点/3 点图有起始票数常量; 中途加入以当前为起点, 结果是显示用估算, 不能当结算依据。
"""

from math import ceil, isfinite

from .roster import normalize_key


START_TICKETS_BY_ZONE_COUNT = {1: 16_000, 3: 18_000}   # 实测起始票数: 单点图 / 三点图, 其它点数不估算
CAPTURE_TICKETS_PER_SECOND = 28                          # 占领点劣势时每秒流失票数(估算值)
TICKETS_PER_DEATH = 100                                  # 每次阵亡扣票(估算值)


class TicketEstimate:
    """本局票数估算状态机: 盯住占领点归属变化累计流失时间, 阵亡查清阵营后再扣票。"""

    def __init__(self, freshness: float):
        self.freshness = freshness
        self.reset()

    def reset(self) -> None:
        """清空本局估算状态(换图/开局/帧不可信时调用)。"""
        self.points: tuple[int, int] | None = None
        self.zone_count = 0
        self.losing_team: int | None = None
        self.last_frame_at = 0.0
        self.capture_bleed_seconds = [0.0, 0.0]
        self.death_losses = [0, 0]
        self.deaths_seen: set[tuple[str, float]] = set()
        self.pending_deaths: dict[tuple[str, float], str] = {}

    def observe(self, objects, now: float) -> bool:
        """Use live single-point or three-point frames, including mid-battle joins.

        返回 False 表示本帧不可用(点数不符/归属自相矛盾/点数比之前少), 调用方应保持上次状态。
        """
        zones = {}
        for obj in objects:
            if obj.type != "capture_zone" and obj.icon != "capture_zone":
                continue
            key = obj.zone_label.upper() if obj.zone_label else obj.zone_id
            if key == -1:
                key = (obj.x, obj.y, obj.sx, obj.sy, obj.ex, obj.ey)
            owner = obj.zone_owner
            if key in zones and zones[key] != owner:
                return False
            zones[key] = owner
        count = len(zones)
        if count not in START_TICKETS_BY_ZONE_COUNT or count < self.zone_count:
            return False

        points = (sum(side == "friend" for side in zones.values()),
                  sum(side == "enemy" for side in zones.values()))
        if self.losing_team is not None:
            elapsed = max(0.0, now - self.last_frame_at)
            if points != self.points:
                elapsed = min(elapsed, self.freshness)
            self.capture_bleed_seconds[self.losing_team] += elapsed
        self.points = points
        self.zone_count = count
        if points[0] == points[1]:
            self.losing_team = None
        else:
            self.losing_team = 0 if points[0] < points[1] else 1
        self.last_frame_at = now
        return True

    def record_death(self, name: str | None, timestamp: float) -> None:
        """记一条 HUD 阵亡事件(名字+时间戳去重), 等 resolve_deaths 查到阵营后再扣票。"""
        if not name or not isfinite(timestamp) or timestamp <= 0:
            return
        key = (normalize_key(name), timestamp)
        if key not in self.deaths_seen:
            self.deaths_seen.add(key)
            self.pending_deaths[key] = name

    def resolve_deaths(self, side_of) -> None:
        """把待定阵亡按 side_of 归属扣到对应阵营; 认不出阵营(中立/未知)的先留着等下次。"""
        teams = {"me": 0, "friend": 0, "enemy": 1}
        for key, name in tuple(self.pending_deaths.items()):
            team = teams.get(side_of(name))
            if team is not None:
                self.death_losses[team] += TICKETS_PER_DEATH
                del self.pending_deaths[key]

    def seconds_left(self, now: float) -> int | None:
        """落败方预计还能撑多少秒; 没有落后方或帧已过期返回 None, 票已扣完返回 0。"""
        elapsed = max(0.0, now - self.last_frame_at)
        team = self.losing_team
        if team is None or elapsed > self.freshness:
            return None
        tickets = START_TICKETS_BY_ZONE_COUNT[self.zone_count] - self.death_losses[team]
        seconds = tickets / CAPTURE_TICKETS_PER_SECOND - self.capture_bleed_seconds[team] - elapsed
        return max(0, ceil(seconds))
