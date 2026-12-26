"""tacgrid-terminal 数据链测试夹具。

只依赖标准库 + lz4（用于生成与 Hub 相同的裸 LZ4 块），独立按 AGY-WIRE-SPEC.md
的偏移表拼装 v2/v3 帧，不复用被测的解析逻辑。
"""
from __future__ import annotations

import struct

MAGIC = 0x5744
SNAP = 19
META = 21
BYE = 9
DBYE = 20
HELLO = 1
WELCOME = 2
PING = 3
PONG = 4
STATS = 5
CTRL = 6
FB_ON = 7
FB_OFF = 8
DHELLO = 16
DACK = 17
DSTART = 18


def frame(kind: int, payload: bytes = b"", flags: int = 0) -> bytes:
    return struct.pack("<IBB", len(payload) + 2, kind, flags) + payload


def meta_payload(entries) -> bytes:
    out = bytearray(struct.pack("<H", len(entries)))
    for section, slot, rev, strings in entries:
        out += struct.pack("<BHIB", section, slot, rev, len(strings))
        for value in strings:
            raw = value.encode("utf-8")
            out.append(len(raw))
            out += raw
    return bytes(out)


def entity_row(
    version: int,
    air: bool = False,
    *,
    slot: int = 0,
    entity_id: int = 1,
    rev: int = 7,
    enemy: int = 1,
    state: int = 0,
    reload: int = 4,
    protect: int = 5,
    row_flags: int = 0x1F,
    super_time: float = 1.5,
    pos=(10.0, 20.0, 30.0),
    yaw: int = 0x1234,
    air_vel=(1.0, 2.0, 3.0),
    observer: int = 3,
    confidence: int = 0x02,
) -> bytes:
    out = struct.pack(
        "<HII5B4fH",
        slot, entity_id, rev, enemy, state, reload, protect, row_flags,
        super_time, *pos, yaw,
    )
    if air:
        out += struct.pack("<3f", *air_vel)
    if version == 3:
        out += bytes((observer, confidence))
    return out


def ammo_row(
    version: int,
    *,
    slot: int = 0,
    entity_id: int = 100,
    rev: int = 9,
    pos=(1.0, 2.0, 3.0),
    vel=(4.0, 5.0, 6.0),
    observer: int = 1,
    confidence: int = 0x01,
) -> bytes:
    out = struct.pack("<HII6f", slot, entity_id, rev, *pos, *vel)
    if version == 3:
        out += bytes((observer, confidence))
    return out


def snapshot_payload(
    version: int = 3,
    *,
    air: bool = False,
    flags: int = 1,
    seq: int = 1,
    tick: int = 123456789,
    mode: int = 2,
    mver: int = 42,
    players=(),
    units=(),
    rockets=(),
    bombs=(),
) -> bytes:
    if air:
        flags |= 0x04
    header = struct.pack(
        "<HBBIQBQ4H", MAGIC, version, flags, seq, tick, mode, mver,
        len(players), len(units), len(rockets), len(bombs),
    )
    return header + b"".join((*players, *units, *rockets, *bombs))


def lz4_wrap(raw: bytes) -> bytes:
    import lz4.block

    compressed = lz4.block.compress(raw, store_size=False)
    return struct.pack("<I", len(raw)) + compressed
