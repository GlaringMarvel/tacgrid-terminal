"""独立按 V4 布局 2 观看口字节表拼装帧，不复用被测的解析逻辑。"""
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
    version: int = 4,
    air: bool = False,
    *,
    slot: int = 0,
    entity_id: int = 1,
    rev: int = 7,
    enemy: int = 1,
    state: int = 0,
    # reload: int = 4,  # V4 布局 2 停用装填
    protect: int = 5,
    row_flags: int = 0x17,
    super_time: float = 1.5,
    pos=(10.0, 20.0, 30.0),
    yaw: int = 0x1234,
    air_vel=(1.0, 2.0, 3.0),
    observer: int = 3,
    confidence: int = 0x02,
) -> bytes:
    assert version == 4
    out = struct.pack(
        # "<HII5B4fH",  # V4 布局 2 停用装填
        # slot, entity_id, rev, enemy, state, reload, protect, row_flags,
        "<HII4B4fH",
        slot, entity_id, rev, enemy, state, protect, row_flags,
        super_time, *pos, yaw,
    )
    if air:
        out += struct.pack("<3f", *air_vel)
    return out + bytes((observer, confidence))


def ammo_row(
    version: int = 4,
    *,
    slot: int = 0,
    entity_id: int = 100,
    rev: int = 9,
    pos=(1.0, 2.0, 3.0),
    vel=(4.0, 5.0, 6.0),
    observer: int = 1,
    confidence: int = 0x01,
) -> bytes:
    assert version == 4
    return struct.pack("<HII6fBB", slot, entity_id, rev, *pos, *vel, observer, confidence)


def snapshot_payload(
    version: int = 4,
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
