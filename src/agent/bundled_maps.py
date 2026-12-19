"""Apply public map data shipped with the program update.

职责: 启动时一次性安装随包/随更新下发的公开地图数据(日耀之城底图+缩略图+meta、公开任务布局的裁剪框)。
输入输出: 输入是 resources 下的 map-updates/sun-city-2.61 与 map-updates/task-crops.json;
  输出是写 data/maps/<场景名>/ 下的 base.png、thumb.png、meta.json, 并在 data/.map-updates/ 留标记。
被谁调用: main.py 的 main() 在创建主窗口前调用 install_sun_city() / install_task_crops()。
注意: 幂等靠标记文件; 底图 sha256 对不上就整体放弃, 用户自己换过底图时写 custom 标记并永久跳过。
"""

import hashlib
import json
import logging
from pathlib import Path

from . import mapimg

SCENE = "日耀之城"
SUN_CITY_UPDATE = Path("map-updates/sun-city-2.61")
TASK_CROPS_UPDATE = Path("map-updates/task-crops.json")
SUN_CITY_SHA256 = "726502ce7b53a7abef970f1055b98fce2d764ae2ef6a8dab5454ffd88f61ccf5"
OLD_SUN_CITY_SHA256 = {
    "a658bba768fcc52fb1692a9778f83861b1a4c876f50bf3c26da27a2f758b1658",
    "9c730a8715deaa513bfa188078dc3354eacf470b84252e1bbbbdeae791aa377e",
}
log = logging.getLogger(__name__)


def public_layout_key(layout: dict) -> str:
    """公开任务布局的去重键: 只用 id/source/objects 的稳定字段算 sha256。

    本机附加字段(crop_bounds 等)不参与, 否则同一布局在不同机器上算出的键会不同、无法匹配公开裁剪框。
    """
    objects = [{key: obj[key] for key in ("x", "y", "type", "color", "icon", "zone_label")
                if key in obj} for obj in layout["objects"]]
    encoded = json.dumps([layout.get("id"), layout.get("source"), objects],
                         sort_keys=True, separators=(",", ":")).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


@mapimg.synchronized
def install_task_crops(data_root: Path, resources: Path) -> None:
    """把公开任务布局的裁剪框补进各图 meta.public_layouts; 底图 sha256 与公开包一致才写。"""
    supplied = resources / TASK_CROPS_UPDATE
    if not supplied.is_file():
        return
    try:
        maps = json.loads(supplied.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.exception("Could not read the public task crops")
        return
    for scene, entry in maps.items():
        try:
            meta = mapimg.read_meta(data_root, scene)
            # 只补还没有 crop_bounds 的公开布局; 已装过的(或用户改过的)一律不动。
            pending = [(layout, entry["layouts"].get(public_layout_key(layout)))
                       for layout in meta.get("public_layouts", [])
                       if isinstance(layout, dict) and "crop_bounds" not in layout
                       and isinstance(layout.get("objects"), list)]
            pending = [(layout, bounds) for layout, bounds in pending if bounds is not None]
            if not pending:
                continue
            with mapimg.map_cache_path(data_root, scene).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != entry["base_sha256"]:
                    continue
            for layout, bounds in pending:
                layout["crop_bounds"] = bounds
            mapimg.write_meta(data_root, scene, meta)
        except (OSError, ValueError, KeyError, TypeError):
            log.exception("Could not install public task crops for %s", scene)


@mapimg.synchronized
def install_sun_city(data_root: Path, resources: Path) -> None:
    """安装随包日耀之城底图/缩略图/公开布局; 标记文件与 custom 保护保证不会覆盖用户数据。"""
    supplied = resources / SUN_CITY_UPDATE
    applied = data_root / ".map-updates" / SUN_CITY_UPDATE.name
    if not supplied.is_dir() or applied.is_file():
        return
    try:
        base = mapimg.map_cache_path(data_root, SCENE)
        current = hashlib.sha256(base.read_bytes()).hexdigest() if base.is_file() else None
        if current is not None and current not in OLD_SUN_CITY_SHA256 and current != SUN_CITY_SHA256:
            # 用户自己换过底图(既非旧版也非随包版本): 记 custom 并永久跳过, 绝不覆盖。
            mapimg.atomic_write(applied, b"custom\n")
            return
        image = (supplied / "base.png").read_bytes()
        if hashlib.sha256(image).hexdigest() != SUN_CITY_SHA256:
            raise ValueError("Unexpected Sun City map checksum")
        public = json.loads((supplied / "meta.json").read_text(encoding="utf-8"))
        thumbnail = (supplied / "thumb.png").read_bytes()
        meta = mapimg.read_meta(data_root, SCENE)
        for key in ("kinds", "kind_rule", "public_level", "public_layouts"):
            if key in public:
                meta.setdefault(key, public[key])
        for key in ("public_image", "public_source"):
            meta[key] = public[key]
        if current != SUN_CITY_SHA256:
            mapimg.atomic_write(base, image)
        preview = base.with_name("thumb.png")
        # 缩略图比底图旧说明它对应的是换图前的旧底图, 必须重新生成, 否则地图库预览会错。
        if not preview.is_file() or preview.stat().st_mtime_ns < base.stat().st_mtime_ns:
            mapimg.atomic_write(preview, thumbnail)
        mapimg.atomic_write(mapimg.meta_path(data_root, SCENE),
                            json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
        mapimg.atomic_write(applied, b"installed\n")
    except (OSError, ValueError, KeyError):
        log.exception("Could not install the Sun City map update")
