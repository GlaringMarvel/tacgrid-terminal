"""同一地图不同分辨率/压缩版本的保守比对，不对齐、不裁切、不旋转底图。

职责: 判"两张底图是不是同一张地图" —— 像素指纹 → 宽高比 → 纹理 → 32px 粗筛 → 256px 全幅/分块比对。
输入输出: 输入是图像字节或 Path; 输出 ImageSummary/ImageIdentity 或 bool, 不写任何文件。
被谁调用: mapimg 的 ensure_base_cache/matching_pairs 做撞名与整库去重; poller 判断换图时底图是否没变。
注意: 比对必须保守 —— 宁可留下重复目录, 也绝不能把两张不同的图并成一张(会串方案/丢标点)。
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
from io import BytesIO
from pathlib import Path
from statistics import pstdev

from PIL import Image, ImageChops, ImageStat, UnidentifiedImageError


@dataclass(frozen=True, eq=False)
class ImageSummary:
    """解码摘要: 尺寸、精确像素指纹、32px 粗筛图、纹理强度; eq=False 避免拿 PIL 图比相等。"""
    size: tuple[int, int]
    pixels: bytes | None        # None = 解码时已被 draft 降采样, 没有精确像素指纹
    coarse: Image.Image
    texture: float              # 纯色/近纯色占位图趋近 0, 用来挡掉"没有地形信息"的图


@dataclass(frozen=True, eq=False)
class ImageIdentity(ImageSummary):
    """摘要再加一张 256×256 细图, 供全库去重时做全幅/分块比对。"""
    fine: Image.Image


def _decoded_rgb(source):
    """解码并过滤: 尺寸/帧数/透明通道不合格返回 None; JPEG 用 draft 降采样以省启动开销。"""
    try:
        with Image.open(source) as image:
            width, height = image.size
            if min(width, height) < 512 or max(width, height) > 8192 or getattr(image, "n_frames", 1) != 1:
                return None
            if "A" in image.getbands() or "transparency" in image.info:
                if image.convert("RGBA").getchannel("A").getextrema() != (255, 255):
                    return None
            # JPEG 解码器直接输出较小版本，避免启动时逐张解码全库 2048/4096 底图。
            # draft 不裁切、不改坐标范围；只有未降采样时才提供精确像素指纹。
            image.draft("RGB", (512, 512))
            return (width, height), image.convert("RGB")
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return None


def coarse_image(data: bytes) -> Image.Image | None:
    """只产 32×32 粗筛图(撞名比对用); 解码不合格返回 None。"""
    decoded = _decoded_rgb(BytesIO(data))
    return decoded[1].resize((32, 32), Image.Resampling.LANCZOS) if decoded else None


@lru_cache(maxsize=4)
def image_identity(data: bytes) -> ImageIdentity | None:
    """按完整底图的同一归一化范围比较；小占位图/损坏图不做相似合并。"""
    decoded = _decoded_rgb(BytesIO(data))
    if decoded is None:
        return None
    size, rgb = decoded
    pixels = hashlib.sha256(rgb.tobytes()).digest() if rgb.size == size else None
    coarse = rgb.resize((32, 32), Image.Resampling.LANCZOS)
    fine = rgb.resize((256, 256), Image.Resampling.LANCZOS)
    # 每像素 RGB 求和后的标准差 /3: 纯色占位图接近 0, 用它挡掉"没有地形信息"的图。
    texture = pstdev(sum(pixel) for pixel in fine.getdata()) / 3
    return ImageIdentity(size, pixels, coarse, texture, fine)


def file_identity(path: Path) -> ImageIdentity | None:
    """Path → 身份摘要; 读不了(权限/已删)返回 None。"""
    try:
        stat = path.stat()
        return _file_identity(str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    except OSError:
        return None


@lru_cache(maxsize=128)
def _file_identity(path: str, size: int, modified: int) -> ImageIdentity | None:
    """按 (真实路径, 大小, mtime) 缓存摘要: 文件一改这三项就变, 不必反复读盘解码。"""
    return image_identity(Path(path).read_bytes())


def coarse_match(a: Image.Image | None, b: Image.Image | None) -> bool:
    """32×32 平均色差 ≤1.2 算粗筛通过; 只用于排除, 判同还要过 same_map 的全幅比对。"""
    return a is not None and b is not None and sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3 <= 1.2


def possible_match(a: ImageSummary | None, b: ImageSummary | None) -> bool:
    """判同的必要条件: 指纹相同, 或宽高比一致 + 纹理足够 + 粗筛通过; None/纯色占位图直接 False。"""
    if a is None or b is None:
        return False
    if a.size == b.size and a.pixels is not None and a.pixels == b.pixels:
        return True
    if a.size[0] * b.size[1] != b.size[0] * a.size[1]:
        return False
    # 纯色/近纯色占位图没有足够的地形信息，不能用很小的色差判同图。
    if min(a.texture, b.texture) < 8.0:
        return False
    return coarse_match(a.coarse, b.coarse)


def same_map(a: ImageIdentity | None, b: ImageIdentity | None) -> bool:
    """保守判同: 256×256 全幅均差/方差、最大色差、16×16 分块均值任一超限就判不同。"""
    if not possible_match(a, b):
        return False
    if a.size == b.size and a.pixels is not None and a.pixels == b.pixels:
        return True
    delta = ImageChops.difference(a.fine, b.fine)
    stats = ImageStat.Stat(delta)
    if sum(stats.mean) / 3 > 2.5 or sum(stats.sum2) / (256 * 256 * 3) > 16.0:
        return False
    # 再核对 16×16 个局部区域及最大色差，避免平均值掩盖新增建筑/道路等差异。
    if max(high for low, high in stats.extrema) > 48:
        return False
    return all(sum(ImageStat.Stat(delta.crop((x, y, x + 16, y + 16))).mean) / 3 <= 5.0
               for y in range(0, 256, 16) for x in range(0, 256, 16))
