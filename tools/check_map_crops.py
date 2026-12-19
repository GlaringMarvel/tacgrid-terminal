"""对未识别的缓存图进行缩放与平移相关性核验，不修改地图库。

用途: 对 audit.json 里无法精确匹配的场景, 用多尺度归一化互相关(FFT)在公开图里找最可能的
      对应位置, 输出 crop-audit.json 供 import_public_maps 判断能否采信。
运行方式: cd tools 后 `python check_map_crops.py`; 需先跑 audit_public_maps.py 且 images/ 已下载。
注意: 只读 data/maps 与 images, 只写 .tmp/map-sync/crop-audit.json。
"""
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sync_public_maps import WORK, ROOT, image_entries


def gray(path, size):
    with Image.open(path) as image:
        return np.asarray(image.convert('L').resize((size, size)), dtype=float)


def correlation(image, template):
    """归一化互相关: 返回 (最高分, x, y); FFT 一次算完平移, 积分图算局部窗口能量。"""
    h, w = template.shape
    height, width = image.shape
    shape = (height + h - 1, width + w - 1)
    # 先减去模板均值, 否则整体亮度差异大的版本也能拿高分。
    centered = template - template.mean()
    dot = np.fft.irfft2(np.fft.rfft2(image, shape) * np.fft.rfft2(centered[::-1, ::-1], shape), s=shape)
    dot = dot[h - 1:height, w - 1:width]
    def sums(array):
        integral = np.pad(array, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
        return integral[h:, w:] - integral[:-h, w:] - integral[h:, :-w] + integral[:-h, :-w]
    energy = sums(image ** 2) - sums(image) ** 2 / (h * w)
    result = dot / np.sqrt(np.maximum(energy * (centered ** 2).sum(), 1))
    y, x = np.unravel_index(result.argmax(), result.shape)
    return float(result[y, x]), int(x), int(y)


if __name__ == '__main__':
    rows = json.loads((WORK / 'audit.json').read_text(encoding='utf-8'))
    entries = image_entries()
    sources = [(entry, gray(WORK / 'images' / Path(entry['path']).name, 128)) for entry in entries]
    results = []
    for row in rows:
        if row['candidates'][0]['exact']:
            continue
        local = gray(ROOT / 'data/maps' / row['scene'] / 'base.png', 128)
        scores = []
        for entry, source in sources:
            for size in (64, 80, 96, 112, 128, 144, 160, 192, 224, 256):
                resized = np.asarray(Image.fromarray(source.astype('uint8')).resize((size, size)), dtype=float)
                # 模板比底图小时找"源图在本地图里的位置", 模板更大时反过来找"本地图在源图里的位置"。
                if size <= 128:
                    score, x, y = correlation(local, resized)
                    transform = {'direction': 'source_in_local', 'size': size, 'x': x, 'y': y}
                else:
                    score, x, y = correlation(resized, local)
                    transform = {'direction': 'local_in_source', 'size': size, 'x': x, 'y': y}
                scores.append(dict(entry, score=round(score, 6), transform=transform))
        scores.sort(key=lambda entry: -entry['score'])
        result = {'scene': row['scene'], 'candidates': scores[:3]}
        results.append(result)
        print(row['scene'], scores[0], flush=True)
    (WORK / 'crop-audit.json').write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
