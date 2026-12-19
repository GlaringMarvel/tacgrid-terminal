"""数据链通信协议与快照解析。

职责: TCP 帧收发、文本字段解析、META 缓存、SNAP 解码。
输入输出: 网络字节流 -> 不可变 DataSnapshot。
注意: 所有多字节数值使用小端序，记录长度由 SNAP 内部标志决定。
"""
from __future__ import annotations

import asyncio
import math
import struct
import time
from contextlib import suppress
from typing import NamedTuple


# ---- 协议常量 ----
# 与后端 src/net/NetProtocol.h 的枚举/常量逐项对应，改协议时两边必须同时改。

VERSION = 2
MAGIC = 0x5744

MAX_BODY = 262144
MAX_TEXT = 65536

# 心跳通道（文本 KV）
HELLO = 1
WELCOME = 2
PING = 3
PONG = 4
STATS = 5
CTRL = 6
FB_ON = 7
FB_OFF = 8
BYE = 9

# 数据通道（二进制 SNAP/META）
DHELLO = 16
DACK = 17
DSTART = 18
SNAP = 19
DBYE = 20
META = 21

# SNAP 内部 flags（payload 第 4 字节）
KEYFRAME = 0x01
FALLBACK = 0x02
AIR_MODE = 0x04

# 玩家/单位行有效位：0 = 后端没给有效值（解析成 None），与“有效值就是 0”区分
AIR_VEL_KNOWN = 0x01
SUPER_TIME_KNOWN = 0x02
YAW_KNOWN = 0x04
RELOAD_KNOWN = 0x08
PROTECT_KNOWN = 0x10

# 四段容量上限：玩家 / 单位 / 火箭弹 / 炸弹（与后端 NetSnapshot.h 一致）
CAPACITIES = (64, 768, 1024, 1024)

U16 = struct.Struct("<H")
U32 = struct.Struct("<I")

# SNAP 头 33B：magic u16 / 版本 u8 / flags u8 / seq u32 / tick u64 / mode u8 / mver u64 / 4×count u16
SNAP_HEADER = struct.Struct("<HBBIQBQ4H")
# 玩家与单位记录：slot u16 / entity_id u32 / rev u32 / 5×u8 / 4×f32 / yaw u16 = 33B；
# 扩展模式再追加 3×f32 = 45B
ENTITY_BASE = struct.Struct("<HII5B4fH")
ENTITY_AIR = struct.Struct("<HII5B4fH3f")
# 火箭弹/炸弹记录：slot u16 / entity_id u32 / rev u32 / pos 3×f32 / vel 3×f32 = 34B
OBJECT_ROW = struct.Struct("<HII6f")
# META 条目头：section u8 / slot u16 / rev u32 / 字符串个数 u8
META_HEADER = struct.Struct("<BHIB")


# 与后端 ErrorCode 枚举同序；0=Ok 也走这里，表示“正常关闭”
ERROR_TEXT = {
    0: "连接已关闭",
    1: "协议版本不兼容",
    2: "客户端密钥错误",
    3: "会话令牌失效",
    4: "数据服务器配额已满",
    5: "通信协议错误",
    6: "客户端数量已满",
    7: "服务器不支持当前请求",
    8: "服务器内部错误",
    9: "连接空闲超时",
}


class ServerError(Exception):
    """后端用 BYE/DBYE 回的错误码；code 见 ERROR_TEXT。"""

    def __init__(self, code: int):
        self.code = code
        super().__init__(
            ERROR_TEXT.get(code, f"服务器错误 {code}")
        )


# ---- 对外数据结构 ----
# 全部用 NamedTuple（不可变）：网络线程整帧替换发布，界面读到的快照不会被中途改写。

Vec3 = tuple[float, float, float]


class EntityRow(NamedTuple):
    """玩家与单位共用的完整记录（静态名称已与动态数据合并）。"""

    slot: int
    entity_id: int
    rev: int

    enemy: bool
    state: int
    flags: int

    pos: Vec3

    # 以下可选字段：None = 后端未提供有效值；数值 0 是有效值
    yaw: int | None
    air_vel: Vec3 | None
    reload: int | None
    protect: int | None
    super_time: float | None

    player_id: str | None
    vehicle_id: str | None
    vehicle_type: str | None


class ObjectRow(NamedTuple):
    """第三段和第四段共用的完整记录（火箭弹/炸弹）。"""

    slot: int
    entity_id: int
    rev: int

    pos: Vec3
    vel: Vec3

    id: str | None


class DataSnapshot(NamedTuple):
    """供前端业务和后续绘制直接读取的完整快照。"""

    seq: int
    mode: int
    mode_version: int

    air_mode: bool
    fallback: bool
    keyframe: bool

    backend_time: int
    received_time: float

    players: tuple[EntityRow, ...]
    units: tuple[EntityRow, ...]
    rockets: tuple[ObjectRow, ...]
    bombs: tuple[ObjectRow, ...]


# ---- TCP 帧处理 ----

def send_frame(writer, kind: int, **fields) -> None:
    """发一帧：u32 body_len(LE) + u8 type + u8 flags + payload。

    body_len = 2 + payload 长度（两个协议字节也算进长度）。
    文本字段按“空格分隔 KEY=VALUE”拼接，值里不能有空格。
    """

    if writer.is_closing():
        raise ConnectionError("连接已关闭")

    payload = " ".join(
        f"{key}={value}"
        for key, value in fields.items()
    ).encode("utf-8")

    writer.write(
        struct.pack("<IBB", len(payload) + 2, kind, 0)
        + payload
    )


def parse_text(payload: bytes) -> dict[str, str]:
    """把空分隔的 KEY=VALUE 文本解析成字典；没有 "=" 的片段直接忽略。"""

    if len(payload) > MAX_TEXT:
        raise ValueError("文本消息过长")

    result = {}

    for item in payload.decode("utf-8").split():
        if "=" in item:
            key, value = item.split("=", 1)
            result[key] = value

    return result


async def close_connection(writer, kind: int) -> None:
    """尽量礼貌地关连接：先发 BYE/DBYE，再关闭并等对端收完（最多 0.2s）。"""

    if writer is None:
        return

    with suppress(OSError, RuntimeError):
        send_frame(writer, kind)

    writer.close()

    with suppress(OSError, RuntimeError, TimeoutError):
        async with asyncio.timeout(0.2):
            await writer.wait_closed()


class Wire:
    """统一处理 TCP 拆包、粘包和接收字节统计。

    注意: 本类不保存“半帧”状态——每个 readexactly 都读满一帧才返回，
    因此心跳连接与数据连接的 receive 可以并发调用（事件循环单线程）。
    """

    def __init__(self):
        self.received_bytes = 0

    async def receive(self, reader, *allowed):
        """读下一帧，只接受 allowed 里的消息类型；其余按下面规则处理。

        - BYE/DBYE：抛 ServerError(code)，交给上层按错误码决定重连策略；
        - 已知但发错通道的消息：抛 ValueError（连接会被断开）；
        - 完全未知的类型：按帧长读完后跳过，保持协议向前兼容。
        """

        while True:
            header = await reader.readexactly(4)
            size = U32.unpack(header)[0]

            if not 2 <= size <= MAX_BODY:
                raise ValueError("网络帧长度错误")

            body = await reader.readexactly(size)

            self.received_bytes += size + 4

            kind = body[0]
            payload = body[2:]

            if kind in (BYE, DBYE):
                fields = parse_text(payload)
                raise ServerError(int(fields.get("code", 0)))

            if kind in allowed:
                return kind, payload

            if 1 <= kind <= 9 or 16 <= kind <= 21:
                raise ValueError("消息类型与当前通道不匹配")

            # 未知类型已经按完整帧长度读完，直接跳过。


# ---- META 与 SNAP 解析 ----

class Decoder:
    """每条数据来源拥有独立的 META 缓存。

    注意: 正式流与降级流必须各用一个实例——两者切换的瞬间可能同时在收帧，
    共用一份缓存会互相污染 rev。
    """

    def __init__(self, fallback: bool = False):
        self.fallback = fallback
        # (section, slot) -> (rev, (name1, name2, name3))
        self.meta = {}

    def feed(
        self,
        kind: int,
        payload: bytes,
    ) -> DataSnapshot | None:
        """喂一帧：META 只更新缓存并返回 None，SNAP 返回解析好的快照。"""

        if kind == META:
            self._parse_meta(payload)
            return None

        if kind == SNAP:
            return self._parse_snapshot(payload)

        raise ValueError("非数据消息")

    def _parse_meta(self, payload: bytes) -> None:
        """解析增量 META：只包含“新增或 rev 变化”的槽位，按 (section, slot) 合并。"""

        count = U16.unpack_from(payload, 0)[0]
        offset = 2

        if count > sum(CAPACITIES):
            raise ValueError("META 数量错误")

        changed = {}

        for _ in range(count):

            section, slot, rev, n = META_HEADER.unpack_from(
                payload, offset
            )

            offset += META_HEADER.size

            if section >= 4 or slot >= CAPACITIES[section]:
                raise ValueError("META 槽位错误")

            # 降级流只发玩家段（后端 playersOnly），出现其他段说明数据错乱
            if self.fallback and section != 0:
                raise ValueError("降级 META 数据段错误")

            # 前两段（玩家/单位）有 3 个文本：玩家名/载具 id/载具类型；后两段只有 1 个 id
            expected = 3 if section < 2 else 1

            if n != expected:
                raise ValueError("META 字符串数量错误")

            strings = []

            for _ in range(n):

                if offset >= len(payload):
                    raise ValueError("META 字符串长度缺失")

                length = payload[offset]
                offset += 1

                end = offset + length

                if end > len(payload):
                    raise ValueError("META 字符串不完整")

                value = payload[offset:end].decode(
                    "utf-8", errors="replace"
                )

                strings.append(value)
                offset = end

            changed[(section, slot)] = (rev, tuple(strings))

        if offset != len(payload):
            raise ValueError("META 长度错误")

        self.meta.update(changed)

    def _parse_snapshot(self, payload: bytes) -> DataSnapshot:
        """解码一份 SNAP；长度必须与头部里的四段计数严格一致。"""

        (
            magic,
            version,
            flags,
            seq,
            tick,
            mode,
            mver,
            pc,
            uc,
            rc,
            bc,
        ) = SNAP_HEADER.unpack_from(payload, 0)

        if magic != MAGIC:
            raise ValueError("SNAP 标识错误")

        if version != VERSION:
            raise ServerError(1)

        air_mode = bool(flags & AIR_MODE)
        fallback = bool(flags & FALLBACK)

        # 同一份 Decoder 只解析同一来源的帧：正式流不该出现 FALLBACK 标志，反之亦然
        if fallback != self.fallback:
            raise ValueError("SNAP 数据来源错误")

        counts = (pc, uc, rc, bc)

        if any(
            count > limit
            for count, limit in zip(counts, CAPACITIES)
        ):
            raise ValueError("SNAP 记录数量超限")

        # 降级流是 playersOnly：后三段必须为 0
        if fallback and (uc or rc or bc):
            raise ValueError("降级 SNAP 包含额外数据段")

        entity_format = ENTITY_AIR if air_mode else ENTITY_BASE

        expected_size = (
            SNAP_HEADER.size
            + (pc + uc) * entity_format.size
            + (rc + bc) * OBJECT_ROW.size
        )

        if len(payload) != expected_size:
            raise ValueError("SNAP 数据长度错误")

        offset = SNAP_HEADER.size
        sections = []

        for section, count in enumerate(counts):

            # 0/1 段是玩家/单位（33B 或 45B），2/3 段是弹药（34B）
            fmt = entity_format if section < 2 else OBJECT_ROW
            rows = []

            for _ in range(count):

                values = fmt.unpack_from(payload, offset)
                offset += fmt.size

                slot, entity_id, rev = values[:3]

                if slot >= CAPACITIES[section]:
                    raise ValueError("SNAP 槽位错误")

                cached = self.meta.get((section, slot))

                # 只有 rev 相等才能把缓存文本当成这一行的名称；rev 变了等下一帧 META
                names = (
                    cached[1]
                    if cached is not None and cached[0] == rev
                    else None
                )

                if section < 2:

                    (
                        enemy,
                        state,
                        reload,
                        protect,
                        row_flags,
                        super_time,
                        x,
                        y,
                        z,
                        yaw,
                        *velocity,
                    ) = values[3:]

                    air_vel = None

                    if air_mode and row_flags & AIR_VEL_KNOWN:
                        air_vel = tuple(velocity)

                    row = EntityRow(
                        slot=slot,
                        entity_id=entity_id,
                        rev=rev,
                        enemy=bool(enemy),
                        state=state,
                        flags=row_flags,
                        pos=(x, y, z),

                        yaw=(
                            yaw
                            if row_flags & YAW_KNOWN
                            else None
                        ),

                        air_vel=air_vel,

                        reload=(
                            reload
                            if row_flags & RELOAD_KNOWN
                            else None
                        ),

                        protect=(
                            protect
                            if row_flags & PROTECT_KNOWN
                            else None
                        ),

                        # 后端有效位没置时 super_time 字段是 0，不能当真实值
                        super_time=(
                            super_time
                            if row_flags & SUPER_TIME_KNOWN
                            else None
                        ),

                        player_id=names[0] if names else None,
                        vehicle_id=names[1] if names else None,
                        vehicle_type=names[2] if names else None,
                    )

                else:

                    row = ObjectRow(
                        slot=slot,
                        entity_id=entity_id,
                        rev=rev,
                        pos=values[3:6],
                        vel=values[6:9],
                        id=names[0] if names else None,
                    )

                # 后端已过滤非有限坐标，这里再兜一层，避免 inf/nan 进绘制
                if all(math.isfinite(v) for v in row.pos):
                    rows.append(row)

            sections.append(tuple(rows))

        # 后端先发送 META，再发送对应关键帧。
        # 此处不能因为收到关键帧而清除 META。

        return DataSnapshot(
            seq=seq,
            mode=mode,
            mode_version=mver,

            air_mode=air_mode,
            fallback=fallback,
            keyframe=bool(flags & KEYFRAME),

            backend_time=tick,
            received_time=time.monotonic(),

            players=sections[0],
            units=sections[1],
            rockets=sections[2],
            bombs=sections[3],
        )
