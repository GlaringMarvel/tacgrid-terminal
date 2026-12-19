"""数据链地图配置、目录匹配和底图读取。"""

import json
import logging
import math
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtGui import QImage

from ...agent import mapimg


SIDES = {
    "ground": "陆战",
    "air": "空战",
    "naval": "海战",
    "both": "陆战+空战",
    "unknown": "未分类",
}


@dataclass(frozen=True)
class Entry:
    label: str
    side: str
    bounds: tuple | None = None
    other: str | None = None

    @property
    def title(self):
        return f"{self.label} · {SIDES[self.side]}"


def bounds(d):
    """允许原点为零或负数，宽高必须为有效正数。"""

    nums = tuple(
        d.get(k)
        for k in ("x_min", "y_min", "width", "height")
    )

    if all(
        type(v) in (int, float) and math.isfinite(v)
        for v in nums
    ):
        if nums[2] > 0 and nums[3] > 0:
            return nums

    return None


def scene(d):
    """配置中的 scene 必须是单个实际地图目录名。"""

    name = d.get("scene") if isinstance(d, dict) else None

    if (
        isinstance(name, str)
        and name
        and name not in (".", "..")
        and mapimg.safe_scene_name(name) == name
    ):
        return name

    return None


class Catalog:
    """地图配置索引。程序启动时读取一次，运行中不写回。"""

    def __init__(self, win):
        self.root = win.data_root
        self.entries = {}
        self.error = ""

        try:
            path = win.root / "dma_map_config.json"

            d = json.loads(
                path.read_text(encoding="utf-8-sig")
            )

            if not isinstance(d, dict) or d.get("version") != 1:
                raise ValueError("配置版本错误")

        except (OSError, ValueError) as exc:
            logging.warning("地图配置不可用 %s", exc)
            self.error = "dma_map_config.json 缺失或格式错误"
            return

        def add(label, side, item, other=None):
            name = scene(item)

            if not name or side not in ("ground", "air"):
                return

            label = label.strip() if isinstance(label, str) else ""

            self.entries[name] = Entry(
                label or name,
                side,
                bounds(item),
                scene(other),
            )

        for group in ("pairs", "singles"):
            items = d.get(group)

            if not isinstance(items, list):
                continue

            for item in items:
                if not isinstance(item, dict):
                    continue

                label = item.get("label")

                if group == "pairs":
                    ground = item.get("ground")
                    air = item.get("air")

                    add(label, "ground", ground, air)
                    add(label, "air", air, ground)

                else:
                    add(label, item.get("side"), item)

    def get(self, name):
        """配置优先，未配置地图沿用原项目分类。"""

        if name in self.entries:
            return self.entries[name]

        kinds = set(mapimg.map_kinds(self.root, name))

        if {"air", "ground"} <= kinds:
            side = "both"
        else:
            side = next(iter(kinds), "unknown")

        return Entry(name, side)

    @staticmethod
    @lru_cache(maxsize=2)
    def _read(path, mtime):
        """缓存最近两张底图，避免配对来回切换时反复解码。"""

        return QImage(str(path))

    def image(self, name):
        if name:
            path = mapimg.map_cache_path(self.root, name)

            try:
                image = self._read(
                    path,
                    path.stat().st_mtime_ns,
                )

                if not image.isNull():
                    return image

            except OSError:
                pass

        return None

    def pair(self, name):
        """只要求配对关系完整、两张图片能加载，不要求坐标齐全。"""

        entry = self.entries.get(name)
        other = self.entries.get(entry.other) if entry else None

        if (
            other
            and other.other == name
            and other.side != entry.side
            and self.image(name) is not None
            and self.image(entry.other) is not None
        ):
            return entry.other

        return None
