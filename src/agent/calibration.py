"""像素↔世界坐标 校准引擎。

/map.img 为 512x512 像素, 对应世界坐标的一块区域。
基于 /map_info.json 的两种映射模式:

模式 A (grid, 默认): 像素覆盖有效战场
  px 0..512 <-> world_x: grid_zero[0] .. grid_zero[0]+grid_size[0]
  py 0..512 <-> world_y: grid_zero[1]+grid_size[1] .. grid_zero[1]   (y 翻转, 北朝上)

模式 B (map_full): 像素覆盖整个世界边界
  px 0..512 <-> world_x: map_min[0] .. map_max[0]
  py 0..512 <-> world_y: map_max[1] .. map_min[1]   (y 翻转)

y 轴翻转可关(某些地图朝向不同)。

职责: 提供世界坐标 ↔ 底图像素的线性换算: grid(有效战场)与 map_full(整图边界)两种映射。
输入输出: 输入 MapInfo(来自 /map_info.json) + 世界坐标或像素坐标; 出参是像素/世界坐标, 不可用时返回 None。
被谁调用: 当前源码内没有调用点; 仅 state.py 的 PlayerPos.px_py(calib) 预留了这个接口, 而它自身也未被调用。
注意: 用途待确认(疑似遗留实现)。文件头按 512×512 底图写, 但 poller/shapes 的注释记录实测底图为
  2048²/4096², 两者不一致; 现役地图链路用 map_view 的归一化 [0,1] 坐标, 不走这里的像素换算。
"""
from __future__ import annotations

from dataclasses import dataclass

from .mapinfo import MapInfo


@dataclass
class Calibration:
    """把世界坐标(world_x, world_y)映射到地图像素(px, py)。"""
    mode: str = "grid"          # "grid" 或 "map_full"
    flip_y: bool = True         # 世界 y 增大 -> 图像 y 减小
    img_w: float = 512.0
    img_h: float = 512.0
    info: MapInfo | None = None

    def is_usable(self) -> bool:
        """标定是否可用: grid 模式要求 grid_size 两轴 >0, map_full 只要求 MapInfo.valid。"""
        if self.mode == "grid":
            return self.info is not None and self.info.valid and self.info.grid_size[0] > 0 and self.info.grid_size[1] > 0
        return self.info is not None and self.info.valid

    def world_to_pixel(self, wx: float, wy: float) -> tuple[float, float] | None:
        """世界坐标 → 底图像素; 标定不可用或标定范围退化时返回 None(调用方不画)。"""
        if not self.is_usable():
            return None
        if self.mode == "grid":
            x0, y0 = self.info.grid_zero
            sx, sy = self.info.grid_size
        else:
            x0 = self.info.map_min[0]
            y0 = self.info.map_min[1]
            sx = self.info.map_max[0] - self.info.map_min[0]
            sy = self.info.map_max[1] - self.info.map_min[1]
        if sx <= 0 or sy <= 0:
            return None
        px = (wx - x0) / sx * self.img_w
        if self.flip_y:
            py = (y0 + sy - wy) / sy * self.img_h   # 翻转
        else:
            py = (wy - y0) / sy * self.img_h
        return px, py

    def pixel_to_world(self, px: float, py: float) -> tuple[float, float] | None:
        """底图像素 → 世界坐标(与 world_to_pixel 互逆); 不可用时返回 None。"""
        if not self.is_usable():
            return None
        if self.mode == "grid":
            x0, y0 = self.info.grid_zero
            sx, sy = self.info.grid_size
        else:
            x0 = self.info.map_min[0]
            y0 = self.info.map_min[1]
            sx = self.info.map_max[0] - self.info.map_min[0]
            sy = self.info.map_max[1] - self.info.map_min[1]
        if sx <= 0 or sy <= 0:
            return None
        wx = x0 + px / self.img_w * sx
        if self.flip_y:
            wy = y0 + sy - py / self.img_h * sy
        else:
            wy = y0 + py / self.img_h * sy
        return wx, wy
