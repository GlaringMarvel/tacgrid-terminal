"""The two map views observed during the current battle.

职责: 登记同一局里最多两张实时底图(空中 hud_type=0 / 地面 hud_type=1), 并提供选图与跨图投影。
输入输出: 输入底图快照+MapInfo+对象帧; 输出当前底图/按模式选中的底图/重投影后的对象列表。
被谁调用: main_window 维护(收图/选图/喂对象帧), web/desktop 与 map_view 消费投影结果。
注意: by_kind 只放"几何已确认"的图; 换图中间态可能先收到上一张 JPEG, set_image 会防它顶掉新图。
"""
from dataclasses import dataclass, field, replace
from math import isfinite, hypot

from .mapinfo import MapInfo
from .mapobj import MapObj


MAP_MODES = {"follow": "跟随载具", "ground": "固定陆战地图", "air": "固定空战地图"}
# hud_type → 底图种类(真机实测: 0=空中大图, 1=地面小图)
HUD_MAP = {0: "air", 1: "ground"}
LIVE_FRAME_SEC = 2.0    # 对象帧新鲜度: 超过这个秒数就不再拿它外推/投影


def map_geometry(info):
    """MapInfo → 世界矩形 (x_min, y_min, 宽, 高); 无效/尺寸非正/非有限值返回 None。"""
    if info is None or not info.valid:
        return None
    x, y_min = info.map_min
    x_max, y = info.map_max
    width, height = x_max - x, y - y_min
    if all(map(isfinite, (x, y, width, height))) and width > 0 and height > 0:
        return x, y, width, height
    return None


def map_grid_bounds(info):
    """Return the 8111 grid rectangle in image coordinates, with Y increasing downwards.

    输出归一化 [0,1] 的网格矩形; 只保留与底图相交的部分, 并夹到图内(边缘处允许半格)。
    """
    geometry = map_geometry(info)
    if geometry is None:
        return None
    x, y, width, height = geometry
    grid_x, grid_y = info.grid_zero
    grid_width, grid_height = info.grid_size
    left = (grid_x - x) / width
    top = (y - grid_y) / height
    right = left + grid_width / width
    bottom = top + grid_height / height
    if not (all(map(isfinite, (left, top, right, bottom))) and left < right and top < bottom
            and left < 1 and right > 0 and top < 1 and bottom > 0):
        return None
    # Keep the requested view inside the texture. Grid lines retain their own
    # world origin, including partial cells when the view shifts at an edge.
    view_width, view_height = min(1.0, right - left), min(1.0, bottom - top)
    left = min(max(0.0, left), 1.0 - view_width)
    top = min(max(0.0, top), 1.0 - view_height)
    return left, top, left + view_width, top + view_height


def project_points(objects, source, target):
    """Project point objects via world bounds. Both maps have downwards image Y.

    按世界边界把点对象从 source 重投影到 target; dx/dy 同比例缩放后再归一化。
    线段对象没有归一化 x, 不参与投影(它们的坐标是世界量级)。
    """
    source_bounds, target_bounds = map_geometry(source), map_geometry(target)
    if source_bounds is None or target_bounds is None:
        return []
    sx, sy, sw, sh = source_bounds
    tx, ty, tw, th = target_bounds
    scale_x, scale_y = sw / tw, sh / th
    offset_x, offset_y = (sx - tx) / tw, (ty - sy) / th
    projected = []
    for obj in objects:
        if obj.x is None or obj.y is None:
            continue
        x, y = offset_x + obj.x * scale_x, offset_y + obj.y * scale_y
        dx, dy = obj.dx * scale_x, obj.dy * scale_y
        length = hypot(dx, dy)
        if length:
            dx, dy = dx / length, dy / length
        projected.append(replace(obj, x=x, y=y, dx=dx, dy=dy))
    return projected


@dataclass(eq=False)
class LiveMap:
    """一张实时底图的快照; 附带该图专用的线段缓存/识别出的任务/各端玩家轨迹。"""
    image: object
    scene: str
    info: MapInfo
    segments: tuple[MapObj, ...] = ()
    task: object = None
    player_trails: dict = field(default_factory=dict)

    @property
    def kind(self):
        return HUD_MAP.get(self.info.hud_type)


class LiveMaps:
    """同一局最多两张实时底图的登记簿: current 是最近一帧, by_kind 按 air/ground 各存一份。"""

    def __init__(self):
        self.current = None
        self.by_kind = {}
        # checked_objects/checked_at: 最近一帧"几何已复核"的对象, 跨图投影只信这份, 不信未复核帧
        self.checked_objects = []
        self.checked_at = float("-inf")
        self.vehicle = None
        self.ground_battle = False

    def set_image(self, image, scene, info):
        """登记一帧底图; by_kind 只在几何归属确认后写(换图中间态可能先收到上一张 JPEG)。"""
        if not scene or info is None or not info.valid:
            return
        if self.current is not None and (
                self.current.image is image and self.current.scene == scene and self.current.info == info):
            return
        entry = LiveMap(image, scene, info)
        if entry.kind == "ground":
            self.ground_battle = True
        previous = self.by_kind.get(entry.kind)
        if previous and previous.scene == scene and map_geometry(previous.info) == map_geometry(info):
            entry.segments = previous.segments
            entry.task = previous.task
            entry.player_trails = previous.player_trails
        self.current = entry
        # A pending map switch can briefly deliver the previous JPEG.
        other = next((item for kind, item in self.by_kind.items() if kind != entry.kind), None)
        previous_image = (other is not None and other.scene == scene
                          and map_geometry(other.info) != map_geometry(info))
        if entry.kind and not previous_image:
            self.by_kind[entry.kind] = entry
        self.checked_objects = []
        self.checked_at = float("-inf")

    def select(self, mode, vehicle):
        """按模式选目标底图: follow 跟本人载具类型(再退到上次类型/最近一帧), ground/air 固定。"""
        if mode == "follow":
            return self.by_kind.get(vehicle, self.by_kind.get(self.vehicle, self.current))
        return self.by_kind.get(mode)

    def observe(self, objects, checked, now):
        """吃一帧地图对象: 只有 checked 帧才更新线段缓存与投影基准帧; 空帧会清空基准帧。"""
        if checked and not self.ground_battle:
            self.ground_battle = any(obj.type == "respawn_base_tank" for obj in objects)
        if self.current is None:
            return
        if checked and objects:
            self.current.segments = tuple(obj for obj in objects if obj.is_segment)
        if checked or not objects:
            self.checked_objects = objects
            self.checked_at = now

    def projected(self, target, now, max_age):
        """把基准帧重投影到 target 底图; 无基准帧/帧过期/几何缺失时返回 None(调用方回退)。"""
        if (self.current is None or target is None or now - self.checked_at > max_age
                or not self.checked_objects or map_geometry(self.current.info) is None
                or map_geometry(target.info) is None):
            return None
        points = project_points(self.checked_objects, self.current.info, target.info)
        return [*target.segments, *(obj for obj in points if 0 <= obj.x <= 1 and 0 <= obj.y <= 1)]

    def rebind(self, mapping):
        """地图库改名/合并后按 mapping 更新各条目的场景名(保留对象身份与缓存)。"""
        for entry in set(self.by_kind.values()) | ({self.current} if self.current else set()):
            entry.scene = mapping.get(entry.scene, entry.scene)
