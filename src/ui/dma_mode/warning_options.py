"""告警设置解析。仅规范化显示偏好，不写回网络配置。"""

AIR = dict(q_near_m=500, q_cyan_m=750, q_outer_m=1000,
           red_km=7, orange_km=20, yellow_km=25)
PROFILES = {"air": AIR, "ground": {k: v / 5 for k, v in AIR.items()}}
MISSILE = dict(enabled=False, line_enabled=True, arcs_enabled=True, edge_enabled=True,
               outer_enabled=True, line_px=1.5)
AIM = dict(enabled=False, start_m=25, full_m=10, vertical_ratio=2, min_opacity_pct=20,
           max_opacity_pct=90, line_px=2, ring_enabled=True, pulse_hz=1)

# 与设置页共用范围和步长，加载旧文件时拒绝非有限值和布尔数值。
RANGES = {
    "start_m": (0.1, 5000, 1), "full_m": (0, 5000, 1),
    "vertical_ratio": (0.1, 50, 0.1),
    "min_opacity_pct": (0, 100, 5), "max_opacity_pct": (0, 100, 5),
    "line_px": (0.1, 16, 0.5), "pulse_hz": (0.1, 5, 0.1),
    **{k: (0.1, 100000, 10) if k.endswith("_m") else (0.01, 1000, 0.1)
       for k in AIR},
}


def _read(raw, defaults, *, reset_group=False):
    out = defaults.copy()
    if isinstance(raw, dict):
        for key, default in defaults.items():
            value = raw.get(key)
            if isinstance(default, bool):
                if type(value) is bool:
                    out[key] = value
            else:
                lo, hi, _ = RANGES[key]
                if type(value) in (float, int) and lo <= value <= hi:
                    out[key] = value
                elif reset_group and key in raw:
                    return defaults.copy()
    return out


def valid_profile(cfg):
    return (cfg["q_near_m"] < cfg["q_cyan_m"] < cfg["q_outer_m"]
            and cfg["red_km"] < cfg["orange_km"] < cfg["yellow_km"])


def missile_options(raw):
    out = _read(raw, MISSILE)
    for name, defaults in PROFILES.items():
        group = raw.get(name) if isinstance(raw, dict) else None
        cfg = _read(group, defaults, reset_group=True)
        out[name] = cfg if valid_profile(cfg) else defaults.copy()
    return out


def aim_options(raw):
    out = _read(raw, AIM)
    for low, high, strict in (("full_m", "start_m", True),
                              ("min_opacity_pct", "max_opacity_pct", False)):
        if out[low] > out[high] or (strict and out[low] == out[high]):
            out[low], out[high] = AIM[low], AIM[high]
    return out
