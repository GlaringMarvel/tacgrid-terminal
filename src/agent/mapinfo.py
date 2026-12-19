"""解析 /map_info.json -> 地图地理边界, 用于像素↔世界坐标校准。

字段示例(实测):
{
  "grid_size" : [1850.0, 1700.0],   # 有效战场尺寸(米)
  "grid_steps": [250.0, 250.0],     # 网格步长
  "grid_zero" : [-462.0, 978.0],    # 战场左上角的世界坐标
  "map_min"   : [-2048.0, -2048.0], # 世界绝对边界
  "map_max"   : [2048.0, 2048.0],
  "hud_type"  : 1,
  "map_generation": 2,
  "valid"     : true
}

职责: 把 /map_info.json 的边界/网格/版本号解析成 MapInfo, 供底图定位与像素↔世界换算。
输入输出: 输入原始 dict; 输出 MapInfo(缺字段回落默认值, 不抛异常)。
被谁调用: poller 每轮核对地图时构造; live_maps/map_view 用它做投影与缩放。
注意: grid_zero/grid_size 描述"有效战场", map_min/map_max 是世界绝对边界, 两者不可混用。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class MapInfo:
    """一张地图的几何快照; 每次从 /map_info.json 重新构造, 不在旧对象上就地修改。"""

    valid: bool = False
    grid_zero: tuple[float, float] = (0.0, 0.0)    # 世界坐标
    grid_size: tuple[float, float] = (0.0, 0.0)    # 米
    grid_steps: tuple[float, float] = (250.0, 250.0)
    map_min: tuple[float, float] = (-2048.0, -2048.0)
    map_max: tuple[float, float] = (2048.0, 2048.0)
    hud_type: int = 0
    map_generation: int = 0

    @classmethod
    def from_dict(cls, d: dict) -> "MapInfo":
        def pair(k):
            v = d.get(k)
            return (float(v[0]), float(v[1])) if isinstance(v, list) and len(v) >= 2 else (0.0, 0.0)
        return cls(
            valid=bool(d.get("valid", False)),
            grid_zero=pair("grid_zero"),
            grid_size=pair("grid_size"),
            grid_steps=pair("grid_steps"),
            map_min=pair("map_min"),
            map_max=pair("map_max"),
            hud_type=int(d.get("hud_type", 0)),
            map_generation=int(d.get("map_generation", 0)),
        )