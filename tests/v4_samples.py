"""V4 布局 2 观看口样本，按文件新建解码器。"""

import json
import struct
from pathlib import Path

from src.ui.dma_mode.net import protocol as p


ROOT = Path(__file__).parent / "testdata" / "frontend-v4"
EXPECTED = json.loads((ROOT / "expected.json").read_text(encoding="utf-8"))


def vector(name):
    """对接文档 §9 的完整线路字节，独立于测试打包函数。"""
    return (ROOT / "vectors" / f"{name}.bin").read_bytes()


def replay(*frames, fallback=False, lz4=False):
    dec = p.Decoder(fallback=fallback, lz4_enabled=lz4)
    for frame in frames:
        size, kind, flags = struct.unpack_from("<IBB", frame)
        if size + 4 != len(frame):
            raise ValueError("测试向量长度不匹配")
        snapshot = dec.feed(kind, frame[6:], flags)
    return snapshot


def sample(number):
    name = next(name for name in EXPECTED if name.startswith(f"{number:02}-"))
    return EXPECTED[name], (ROOT / name).read_bytes()


def decoder(info):
    return p.Decoder(version=info["version"], fallback=info["fallback"],
                     lz4_enabled=info["lz4_negotiated"])


def snapshots(number):
    info, data = sample(number)
    dec = decoder(info)
    result = []
    for event in info["frames"]:
        start = event["wire_offset"]
        end = start + event["wire_bytes"]
        frame = dec.feed(data[start + 4], data[start + 6:end], data[start + 5])
        if frame is not None:
            result.append(frame)
    return result
