"""用最近一段实际油量变化估算续航，不依赖机型或姿态仪字段。

职责: 用最近约 10 秒的油量下降趋势外推剩余飞行时间, 不查机型/不读姿态仪。
输入输出: 输入 fuel_kg、capacity、单调时间戳; 输出 seconds_left(float|None) 与 "≈h:mm:ss" 文本。
被谁调用: ui/overlay 的载具读数(剩余燃油一行)每帧 update, 刷新时取 fresh/seconds_left 与 format_endurance。
注意: 加油、重生、换载具、断流都 reset; 8111 油量常取整, 至少 3 秒且消耗 ≥1kg 才给估算, 否则 None。
"""
from collections import deque
import math


class FuelEndurance:
    """滚动窗口续航估算器; 时间必须是单调时钟(overlay 传 _last_rx / _clock)。"""
    WINDOW = 10.0      # 只取最近 10 秒的样本, 更早的油耗不代表当前油门
    WARMUP = 3.0       # 样本跨度不足 3 秒不给估算(油量取整导致短窗口误差太大)
    MAX_GAP = 1.5      # 相邻样本间隔超过它就当断流/暂停, 丢掉旧窗口重新采样

    def __init__(self):
        self.reset()

    def reset(self):
        """清空样本与容量记录; 换载具、加油、断流时由 update() 自动调用。"""
        self._samples = deque(maxlen=512)
        self._capacity = None

    def update(self, fuel: float | None, now: float, capacity: float | None = None):
        """喂入一帧油量与容量; 时间回退/间隔过大/油量上涨/容量变化都视为换段并重置窗口。"""
        if fuel is None or not math.isfinite(fuel) or fuel < 0 or not math.isfinite(now):
            self.reset()
            return
        if capacity is not None and (not math.isfinite(capacity) or capacity <= 0):
            capacity = None
        if self._samples:
            last_t, last_fuel = self._samples[-1]
            # 加油、重生、换载具或断流之后重新采样，不能沿用上一段油耗。
            if (now <= last_t or now - last_t > self.MAX_GAP or fuel > last_fuel + .05
                    or (capacity is not None and self._capacity is not None
                        and abs(capacity - self._capacity) > .05)):
                self.reset()
        if capacity is not None:
            self._capacity = capacity
        self._samples.append((now, fuel))
        while len(self._samples) > 2 and self._samples[1][0] <= now - self.WINDOW:
            self._samples.popleft()

    def fresh(self, now: float) -> bool:
        """最近 MAX_GAP 秒内有样本 = 油量读数仍然可信(overlay 用它决定是否显示数值)。"""
        return bool(self._samples and 0 <= now - self._samples[-1][0] <= self.MAX_GAP)

    def seconds_left(self, now: float) -> float | None:
        """按窗口平均油耗外推剩余秒数; 数据不够/已不新鲜返回 None, 油量为 0 返回 0.0。"""
        if not self.fresh(now):
            return None
        end_t, fuel = self._samples[-1]
        if fuel == 0:
            return 0.0
        start_t, start_fuel = self._samples[0]
        elapsed, used = end_t - start_t, start_fuel - fuel
        # 8111 油量常取整，至少积累三秒且消耗一公斤再给估算。
        if elapsed < self.WARMUP or used < 1.0:
            return None
        return fuel * elapsed / used


def format_endurance(seconds: float | None) -> str:
    """秒数 → '≈h:mm:ss' / '≈mm:ss' 文本; None、非法值或负值显示 '—', 超一天显示 '≈>24h'。"""
    if seconds is None or not math.isfinite(seconds) or seconds < 0:
        return "—"
    if seconds >= 86400:
        return "≈>24h"
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    return f"≈{hours}:{minutes:02d}:{seconds:02d}" if hours else f"≈{minutes:02d}:{seconds:02d}"
