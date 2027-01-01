"""数据链网络会话管理。

职责: 心跳、选服、正式数据流、降级与断线恢复。
输入输出: NetConfig -> NetworkStatus、DataSnapshot。
注意: 本文件只在网络线程的 asyncio 事件循环中运行。
"""
from __future__ import annotations

import asyncio
import logging
import struct
import time
from typing import NamedTuple

from . import protocol as p
from .config import NetConfig


log = logging.getLogger(__name__)
clock = time.monotonic

# 视为“网络层可恢复”的异常：这类错误只记录并继续重试；
# 心跳握手不兼容、密钥错误以及未知异常停止重试。
NETWORK_ERRORS = (
    OSError,
    EOFError,
    ValueError,
    KeyError,
    struct.error,
    p.ServerError,
)


class HelloVersionRejected(p.ServerError):
    """初始拒版或 Welcome 未正确回显协商字段，等待用户切源或重连。"""

    def __str__(self):
        return "服务端未正确确认 V4 布局 2，请核对当前数据源版本"


class ServerInfo(NamedTuple):
    """后端 WELCOME 下发的数据服务器条目（host/port 是 public 地址）。"""

    id: int
    host: str
    port: int
    quota: int
    load: int

    latency: float | None = None
    selected: bool = False

    @property
    def available(self) -> bool:
        """探测成功的服务器才有延迟值。"""
        return self.latency is not None


class NetworkStatus(NamedTuple):
    """给界面看的网络状态快照（不可变，整份发布）。"""

    status_text: str = "未启动"

    heartbeat_connected: bool = False
    data_connected: bool = False
    fallback_active: bool = False
    reconnecting: bool = False

    current_server_id: int | None = None
    heartbeat_ping: float | None = None

    data_rate: float = 0.0
    bytes_per_second: int = 0

    last_snapshot_age: float | None = None
    last_error: str = ""

    servers: tuple[ServerInfo, ...] = ()

    # 兼容原来的 lz4 属性，另行展示两口实际协商结果。
    protocol_version: int = 0
    lz4: bool = False
    heartbeat_lz4: bool = False
    data_lz4: bool = False
    source: str = "hub"


def parse_servers(text: str) -> tuple[ServerInfo, ...]:
    """解析 WELCOME 的 srv 字段：`id,host,port,quota,load` 用 ; 分隔。"""

    if not text:
        return ()

    result = []

    for item in text.split(";"):

        sid, host, port, quota, load = item.split(",")

        server = ServerInfo(
            id=int(sid),
            host=host,
            port=int(port),
            quota=int(quota),
            load=int(load),
        )

        if (
            not server.host
            or not 1 <= server.port <= 65535
            or server.quota <= 0
        ):
            raise ValueError("数据服务器清单错误")

        result.append(server)

    return tuple(result)


async def cancel_task(task) -> None:
    """取消并等待任务结束（吞掉取消异常，避免调用方被打断）。"""

    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def error_text(exc: Exception) -> str:
    """把常见网络异常翻译成给界面看的短句。"""

    if isinstance(exc, p.ServerError):
        return str(exc)

    if isinstance(exc, TimeoutError):
        return "连接或数据等待超时"

    if isinstance(exc, ConnectionRefusedError):
        return "服务器拒绝连接"

    if isinstance(exc, (EOFError, ConnectionError)):
        return "网络连接已断开"

    if isinstance(exc, OSError):
        return "网络连接失败"

    return "网络数据格式错误"


class Session:
    """一次完整会话：心跳连接 + （可选）正式数据连接 + 降级状态。

    生命周期由 NetClient 的后台线程驱动：run(wake) 每 50ms 推进一次 _tick，
    wake 被置位（界面点重连/程序退出）时退出循环。

    三个连接/状态的关系：
        心跳连接 hb_writer  —— 鉴权、令牌、服务器清单、降级数据（FB_ON 后 1 Hz）
        正式数据流 data_task —— 每台数据服务器单独探测，多个并发探测后择优
        降级流 fb_state      —— 正式流全挂时，在心跳连接上接收仅玩家段的 SNAP
    """

    def __init__(self, cfg: NetConfig, publish, nick_provider=None, *, generation=0):

        self.cfg = cfg
        self.publish = publish
        # 返回当前游戏昵称；提供时通过 Hello/Stats 的 nick 字段上报 Hub 做玩家房间路由。
        self.nick_provider = nick_provider

        self.wire = p.Wire()

        self.protocol_version = p.VERSION
        self.lz4_enabled = False
        self.data_lz4 = False
        self.announced_nick = ""
        self.wait_keyframe = False
        self.awaiting_resume = False
        self.nick_revision = 0
        self.generation = generation
        self.stream_number = 0

        # 心跳连接
        self.hb_task = None
        self.hb_writer = None

        self.sid = None
        self.token = None
        self.ttl = 0

        self.hb_interval = 1.0
        self.next_ping = 0.0
        self.last_pong = 0.0
        self.ping = None

        self.retry_count = 0
        self.next_heartbeat = 0.0
        self.grace_until = 0.0
        self.verifying = False

        # 正式数据连接
        self.data_task = None
        self.server_id = None
        self.previous_server = None
        self.servers = ()

        self.next_probe = 0.0
        self.waiting_first = False

        # 降级状态
        self.fb_state = "off"
        self.fb_deadline = 0.0
        self.fb_decoder = None

        # 最新数据
        self.snapshot = None
        self.changed_at = None

        # 基础统计
        self.stat_at = clock()
        self.stat_frames = 0
        self.stat_bytes = 0

        self.data_rate = 0.0
        self.byte_rate = 0

        self.last_error = ""

    # ---- 玩家昵称（Hello/Stats 的 nick 字段）----

    def _nick(self) -> str | None:
        """显式空串表示清空，读取失败时保留订阅。"""

        if self.nick_provider is None:
            return None

        try:
            value = self.nick_provider()
        except Exception:
            return None

        if not isinstance(value, str):
            return None
        value = value.strip()
        if len(value.encode("utf-8")) > 64:
            self.last_error = "数据链昵称超过 64 字节"
            return None
        return value

    def _sync_nick(self) -> bool:
        """昵称变化时发 Stats 请求新基线，返回本次是否已切换订阅。"""

        nick = self._nick()

        if nick is None or nick == self.announced_nick or self.hb_writer is None:
            return False

        p.send_frame(self.hb_writer, p.STATS, nick=p.encode_nick(nick))
        self.announced_nick = nick
        self.nick_revision += 1
        self.snapshot = None
        self.changed_at = None
        # 正式流等待新路由的关键帧。降级没有关键帧保证，关闭确认后重新订阅。
        self.wait_keyframe = self.server_id is not None
        if self.fb_state in ("waiting", "on"):
            self._close_fallback()
        return True

    def _close_fallback(self):
        self.fb_state = "closing"
        self.fb_decoder = None
        self.fb_deadline = clock() + 5.0
        p.send_frame(self.hb_writer, p.FB_OFF)

    # ---- 网络线程主循环 ----

    async def run(self, wake) -> None:
        """每 50ms 推进一次状态机并发布状态；wake 置位时退出（重连/退出程序）。"""

        try:
            while not wake.is_set():

                await self._tick()
                self._report()

                await asyncio.sleep(0.05)

        finally:
            # 退出前尽量礼貌关闭两条连接（后端会立刻释放配额）
            await cancel_task(self.data_task)
            await cancel_task(self.hb_task)

    def _note_error(self, exc: Exception) -> None:
        """心跳握手不兼容或密钥错误时停止重试，单个数据节点拒版仍可恢复。"""

        if isinstance(exc, HelloVersionRejected) or (
            isinstance(exc, p.ServerError) and exc.code == 2
        ):
            raise exc

        if not isinstance(exc, NETWORK_ERRORS):
            raise exc

        message = error_text(exc)

        if message != self.last_error:
            log.warning("数据链：%s", message)

        self.last_error = message

    @staticmethod
    def _boundary(prev, current):
        return (prev is None or (current.keyframe and not current.fallback) or current.seq < prev.seq
                or current.fallback != prev.fallback or current.version != prev.version
                or current.mode != prev.mode or current.mode_version != prev.mode_version
                or current.air_mode != prev.air_mode)

    def _accept(self, snapshot: p.DataSnapshot) -> None:
        """每个实际到达的边界只推进一次代次，UI 跳过关键帧仍可发现切房。"""
        prev = self.snapshot
        if self._boundary(prev, snapshot):
            self.stream_number += 1
        elif snapshot.seq == prev.seq:
            return
        self.awaiting_resume = False
        self.changed_at = snapshot.received_time
        self.stat_frames += 1
        self.snapshot = snapshot._replace(
            stream_epoch=(self.generation, self.stream_number),
            viewer_nick=self.announced_nick if self.nick_provider is not None else None,
        )

    async def _discard_data(self) -> None:
        """丢弃正式数据流（不碰心跳连接）。"""

        task = self.data_task
        self.data_task = None

        self.server_id = None
        self.waiting_first = False
        self.data_lz4 = False
        self.wait_keyframe = False
        self.awaiting_resume = False
        self.snapshot = None
        self.changed_at = None

        await cancel_task(task)

    # ---- 连接状态调度 ----

    async def _tick(self) -> None:
        """所有连接状态的唯一推进入口（事件循环里每 50ms 调一次）。"""

        now = clock()

        # 心跳任务结束 = 心跳断开（含被后端 BYE 拒绝）
        if self.hb_task is not None and self.hb_task.done():

            exc = self.hb_task.exception() or EOFError()

            await self._heartbeat_lost(exc)

        # 心跳断开后的 10 秒宽限到期：别让已经失效的正式流继续显示数据
        if self.grace_until and now >= self.grace_until:

            self.grace_until = 0.0
            await self._discard_data()

        # 正式数据流任务结束
        if self.data_task is not None and self.data_task.done():

            exc = self.data_task.exception() or EOFError()
            was_streaming = self.server_id is not None
            if was_streaming:
                await self._discard_data()
            else:
                # 仅探测失败，保留仍在接收的降级快照。
                self.data_task = None
                self.waiting_first = False

            self._note_error(exc)

            # 令牌失效：心跳还在就用新令牌重新探测；否则按心跳断开处理
            if (
                isinstance(exc, p.ServerError)
                and exc.code == 3
                and self.hb_writer is not None
            ):
                await self._heartbeat_lost(exc)

            # 正式流断开后立即重新选服。
            # 全部探测失败后等待 5 秒再尝试。
            self.next_probe = now if was_streaming else now + 5.0

        # 心跳断开后按退避时间重连（首次延迟 0）
        if (
            self.hb_task is None
            and now >= self.next_heartbeat
        ):
            self.hb_task = asyncio.create_task(
                self._heartbeat()
            )

        if self.hb_writer is None:
            return

        now = clock()

        try:
            nick_changed = self._sync_nick()
            if nick_changed and self.data_task is not None and self.server_id is None:
                # 探测阶段没有已确认的房间基线，旧 DSTART 的首帧不能挂上新昵称。
                await self._discard_data()
                self.next_probe = 0.0

            # 后端心跳空闲超时是 5 秒，超过说明连接已经半死
            if now - self.last_pong >= 5.0:
                raise TimeoutError()

            # 请求关闭降级后等不到确认，也按心跳断开处理
            if (
                self.fb_state == "closing"
                and now >= self.fb_deadline
            ):
                raise TimeoutError()

            if now >= self.next_ping:

                p.send_frame(
                    self.hb_writer,
                    p.PING,
                    t0=time.monotonic_ns(),
                )

                self.next_ping = now + self.hb_interval

            if self.server_id is not None:

                # 正式流已在收数据：如果之前开了降级，现在关掉
                if self.fb_state in ("waiting", "on"):

                    self._close_fallback()

                    log.info("数据链：请求关闭降级模式")

                return

            if (
                self.data_task is None
                and self.servers
                and now >= self.next_probe
            ):
                self.data_task = asyncio.create_task(
                    self._data_stream()
                )

            # 没有正式流、也没在降级：主动请求降级数据
            if (
                self.data_task is None
                and self.fb_state == "off"
            ):

                self.fb_decoder = p.Decoder(
                    fallback=True,
                    version=self.protocol_version,
                    lz4_enabled=self.lz4_enabled,
                )
                self.fb_state = "waiting"

                p.send_frame(self.hb_writer, p.FB_ON)

                log.info("数据链：请求降级模式")

        except (OSError, RuntimeError) as exc:

            if isinstance(exc, RuntimeError):
                exc = ConnectionError()

            await self._heartbeat_lost(exc)

    # ---- 心跳连接 ----

    async def _heartbeat(self) -> None:
        """建立心跳连接并持续处理 PONG/CTRL/降级 META+SNAP，直到断开。

        注意: 本方法正常时永不返回；断开/被拒时抛异常，由 _tick 统一收尾。
        """

        writer = None
        nick = self._nick()
        if nick is None:
            nick = self.announced_nick

        try:
            async with asyncio.timeout(3.0):

                reader, writer = await asyncio.open_connection(
                    self.cfg.host,
                    self.cfg.port,
                )

                self.verifying = True

                hello = {
                    "v": p.VERSION,
                    "snap_layout": p.SNAP_LAYOUT,
                    "key": self.cfg.key,
                    "cid": self.cfg.cid,
                    "lz4": "1",
                }

                if nick:
                    hello["nick"] = p.encode_nick(nick)

                p.send_frame(writer, p.HELLO, **hello)

                await writer.drain()

                try:
                    _, _, payload = await self.wire.receive(reader, p.WELCOME)
                except p.ServerError as exc:
                    if exc.frame_kind == p.BYE and exc.code == 1:
                        raise HelloVersionRejected(1, p.BYE) from exc
                    raise

                try:
                    welcome = p.parse_handshake(payload, data=False, lz4_requested=True)
                except p.ServerError as exc:
                    raise HelloVersionRejected(exc.code, p.WELCOME) from exc
                except ValueError as exc:
                    raise HelloVersionRejected(5, p.WELCOME) from exc

            accepted_lz4 = welcome.get("lz4") == "1"
            sid = welcome["sid"]
            token = welcome["tok"]
            ttl = int(welcome["ttl"])
            interval = int(welcome["hb"])

            servers = parse_servers(welcome.get("srv", ""))

            if not sid or not token or not 200 <= interval <= 2000:
                raise ValueError("WELCOME 内容错误")

            # 同一兼容会话保留原数据任务及其 META。换身份或节点授权失效时重建。
            if (sid != self.sid or accepted_lz4 != self.lz4_enabled or nick != self.announced_nick
                    or (self.server_id is not None and all(s.id != self.server_id for s in servers))
                    or (self.grace_until and clock() >= self.grace_until)):
                await self._discard_data()
                self.previous_server = None
            elif self.server_id is not None:
                # 保留解码器、已提交名称及序号基线，等一张新页再向 UI 恢复发布。
                self.awaiting_resume = True

            self.sid = sid
            self.token = token
            self.ttl = ttl

            self.lz4_enabled = accepted_lz4

            self.servers = servers

            self.hb_writer = writer
            self.hb_interval = interval / 1000.0
            self.announced_nick = nick

            self.last_pong = clock()
            self.next_ping = 0.0

            self.grace_until = 0.0
            self.retry_count = 0
            self.next_probe = 0.0
            self.verifying = False

            self.last_error = ""

            log.info("数据链：心跳连接建立成功")

            # WELCOME 中 mver=0 合法。
            # 真正的模式与模式版本由 SNAP 决定。

            while True:

                kind, flags, payload = await self.wire.receive(
                    reader,
                    p.PONG,
                    p.CTRL,
                    p.META,
                    p.SNAP,
                )

                if kind == p.PONG:

                    fields = p.parse_text(payload)

                    elapsed = (
                        time.monotonic_ns() - int(fields["t0"])
                    ) / 1_000_000

                    if 0 <= elapsed <= 5000:
                        self.ping = elapsed
                        self.last_pong = clock()

                elif kind == p.CTRL:

                    fields = p.parse_text(payload)
                    command = fields.get("cmd")

                    if command == "token":

                        self.token = fields["tok"]
                        self.ttl = int(fields["ttl"])

                    elif (
                        command == "fb_off_ack"
                        and self.fb_state == "closing"
                    ):

                        self.fb_state = "off"
                        self.fb_decoder = None

                        log.info("数据链：降级模式已关闭")

                elif (
                    self.fb_state in ("waiting", "on")
                    and self.server_id is None
                ):

                    # 降级数据走心跳连接；正式流一建立就忽略（避免两路数据打架）
                    snapshot = self.fb_decoder.feed(
                        kind, payload, flags
                    )

                    if snapshot is not None:

                        if self.fb_state != "on":
                            log.info("数据链：降级数据接收成功")

                        self.fb_state = "on"
                        self._accept(snapshot)

                # closing 状态下收到的旧降级帧直接忽略。

        finally:
            await p.close_connection(writer, p.BYE)

    async def _heartbeat_lost(self, exc: Exception) -> None:
        """心跳断开：清连接状态、决定是否保留正式流、安排退避重连。"""

        was_connected = self.hb_writer is not None

        task = self.hb_task

        self.hb_task = None
        self.hb_writer = None
        self.token = None
        self.ttl = 0

        self.verifying = False
        self.ping = None

        self.fb_state = "off"
        self.fb_decoder = None

        await cancel_task(task)
        try:
            self._note_error(exc)
        except p.ServerError:
            self.sid = None
            self.lz4_enabled = False
            self.grace_until = 0.0
            await self._discard_data()
            raise

        if self.server_id is None:
            await self._discard_data()

        elif was_connected:

            # 心跳断开时保留仍在正常工作的正式流。
            self.grace_until = clock() + 10.0

        # 退避 0/1/2/4 秒，避免后端没开时刷屏重连
        delays = (0.0, 1.0, 2.0, 4.0)

        delay = delays[min(self.retry_count, 3)]

        if isinstance(exc, p.ServerError) and exc.code == 3:
            delay = max(delay, 1.0)

        self.next_heartbeat = clock() + delay
        self.retry_count += 1

    # ---- 数据服务器探测 ----

    async def _probe(self, server, writers):
        """对单台数据服务器做 DHELLO/DACK 握手，返回节点、读写流、确认时刻和压缩能力。

        注意: DACK 成功不代表一定能转正式流——配额检查在 DSTART 阶段（见 _data_stream）。
        """

        async with asyncio.timeout(2.0):

            reader, writer = await asyncio.open_connection(
                server.host,
                server.port,
            )

            writers.add(writer)

            started = clock()
            request_lz4 = self.lz4_enabled

            p.send_frame(
                writer,
                p.DHELLO,
                v=p.VERSION,
                snap_layout=p.SNAP_LAYOUT,
                sid=self.sid,
                tok=self.token,
                srv=server.id,
                **({"lz4": "1"} if request_lz4 else {}),
            )

            await writer.drain()

            _, _, payload = await self.wire.receive(
                reader, p.DACK
            )

            fields = p.parse_handshake(payload, data=True, lz4_requested=request_lz4)
            data_lz4 = fields.get("lz4") == "1"

            latency = (clock() - started) * 1000.0

            return (
                server._replace(latency=latency),
                reader,
                writer,
                clock(),
                data_lz4,
            )

    async def _next_snapshot(
        self,
        reader,
        decoder,
        previous=None,
    ):
        """等下一份“新”SNAP（跳过重复序号）；3 秒没数据视为连接失效。"""

        revision = self.nick_revision
        async with asyncio.timeout(3.0):
            while True:

                kind, flags, payload = await self.wire.receive(
                    reader,
                    p.META,
                    p.SNAP,
                )

                if revision != self.nick_revision:
                    # 改名可能恰好发生在 META 和 SNAP 之间。旧批次不能交给新房。
                    decoder.pending_meta.clear()
                    revision = self.nick_revision
                snapshot = decoder.feed(kind, payload, flags)

                if snapshot is None:
                    continue
                if previous is None and not snapshot.keyframe:
                    raise ValueError("正式数据首帧缺少关键帧标志")
                if self.wait_keyframe and not snapshot.keyframe:
                    continue
                if self._boundary(previous, snapshot) or snapshot.seq != previous.seq:
                    self.wait_keyframe = False
                    return snapshot

    # ---- 正式数据连接 ----

    async def _data_stream(self) -> None:
        """探测全部数据服务器 → 择优握手 → 持续收正式快照。

        优先级：仍有配额 > 上次/指定服务器 > 握手延迟。
        """

        writers = set()

        try:
            servers = self.servers

            # 并发探测：单台 2 秒超时互不影响
            results = await asyncio.gather(
                *(
                    self._probe(server, writers)
                    for server in servers
                ),
                return_exceptions=True,
            )

            candidates = []
            updated = []
            last_exc = ConnectionError()

            for server, result in zip(servers, results):

                if isinstance(result, BaseException):

                    if isinstance(result, asyncio.CancelledError):
                        raise result

                    if not isinstance(result, NETWORK_ERRORS):
                        raise result

                    # 令牌、密钥是会话级错误。个别节点拒绝版本时继续尝试其余节点。
                    if (
                        isinstance(result, p.ServerError)
                        and result.code in (2, 3)
                    ):
                        raise result

                    updated.append(
                        server._replace(latency=None)
                    )

                    last_exc = result
                    continue

                updated.append(result[0])
                candidates.append(result)

            self.servers = tuple(updated)

            preferred = (
                self.previous_server
                if self.previous_server is not None
                else self.cfg.preferred_server
            )

            # 仍有配额优先，其次考虑原服务器或指定服务器，
            # 最后比较最近一次的握手延迟。
            candidates.sort(
                key=lambda item: (
                    item[0].load >= item[0].quota,
                    item[0].id != preferred,
                    item[0].latency,
                )
            )

            for server, reader, writer, acknowledged, data_lz4 in candidates:

                self.waiting_first = True

                try:
                    # 后端探测连接存在 10 秒空闲期限。
                    if clock() - acknowledged >= 8.0:

                        await p.close_connection(writer, p.DBYE)
                        writers.discard(writer)

                        server, reader, writer, _, data_lz4 = (
                            await self._probe(server, writers)
                        )

                    decoder = p.Decoder(version=self.protocol_version, lz4_enabled=data_lz4)
                    p.send_frame(writer, p.DSTART)

                    async with asyncio.timeout(1.0):
                        await writer.drain()

                    snapshot = await self._next_snapshot(
                        reader, decoder
                    )

                except NETWORK_ERRORS as exc:

                    if (
                        isinstance(exc, p.ServerError)
                        and exc.code in (2, 3)
                    ):
                        raise

                    last_exc = exc

                    await p.close_connection(writer, p.DBYE)
                    writers.discard(writer)

                    continue

                # 首份合法正式 SNAP 到达后才正式切换（DSTART 仍可能因配额失败）

                self.server_id = server.id
                self.data_lz4 = data_lz4
                self.previous_server = server.id
                self.waiting_first = False
                self.last_error = ""

                self._accept(snapshot)

                log.info(
                    "数据链：正式数据连接建立，服务器 %s",
                    server.id,
                )

                # 选中的连接留下，其余探测连接全部关掉
                others = writers - {writer}

                await asyncio.gather(
                    *(
                        p.close_connection(other, p.DBYE)
                        for other in others
                    )
                )

                writers.difference_update(others)

                while True:

                    snapshot = await self._next_snapshot(
                        reader,
                        decoder,
                        snapshot,
                    )

                    self._accept(snapshot)

            raise last_exc

        finally:
            await asyncio.gather(
                *(
                    p.close_connection(writer, p.DBYE)
                    for writer in writers
                ),
                return_exceptions=True,
            )

    # ---- 对外状态和统计 ----

    def _report(self) -> None:
        """汇总一次 NetworkStatus + 最新快照发布给界面（频率无关，每 50ms 一次）。"""

        now = clock()
        elapsed = now - self.stat_at

        # 每秒结算一次帧率/字节速率
        if elapsed >= 1.0:

            self.data_rate = self.stat_frames / elapsed

            self.byte_rate = int(
                (self.wire.received_bytes - self.stat_bytes)
                / elapsed
            )

            self.stat_frames = 0
            self.stat_bytes = self.wire.received_bytes
            self.stat_at = now

        age = (
            now - self.changed_at
            if self.changed_at is not None
            else None
        )

        hb = self.hb_writer is not None
        data = self.server_id is not None
        fallback = self.fb_state == "on" and not data

        snapshot = None if self.awaiting_resume else self.snapshot

        stale = (
            snapshot is not None
            and age is not None
            and age >= 3.0
        )

        if stale:
            # 3 秒没有新有效帧就撤销，普通重复序号不能延长寿命。
            snapshot = None
            text = "数据已过期"

        elif data and not hb:
            text = "心跳正在恢复，正式数据仍在接收"

        elif data and (self.awaiting_resume or self.wait_keyframe):
            text = "等待正式数据首帧"

        elif data and age is not None and age >= 1.0:
            text = "正式数据延迟"

        elif data:
            text = "正常运行"

        elif fallback:
            text = "降级运行"

        elif not hb:

            if self.verifying:
                text = "正在验证"

            elif self.retry_count:
                text = "正在重新连接"

            else:
                text = "正在连接"

        elif self.fb_state == "waiting":
            text = "等待降级数据"

        elif self.fb_state == "closing":
            text = "等待降级关闭确认"

        elif self.waiting_first:
            text = "等待正式数据首帧"

        else:
            text = "正在选择数据服务器"

        servers = tuple(
            server._replace(
                selected=server.id == self.server_id
            )
            for server in self.servers
        )

        status = NetworkStatus(
            status_text=text,
            heartbeat_connected=hb,
            data_connected=data,
            fallback_active=fallback,
            reconnecting=(
                self.retry_count > 0
                or self.grace_until > 0
                or (hb and not data and self.previous_server is not None)
            ),
            current_server_id=self.server_id,
            heartbeat_ping=self.ping,
            data_rate=self.data_rate,
            bytes_per_second=self.byte_rate,
            last_snapshot_age=age,
            last_error=self.last_error,
            servers=servers,
            protocol_version=self.protocol_version if (hb or data) else 0,
            lz4=self.data_lz4 if data else hb and self.lz4_enabled,
            heartbeat_lz4=hb and self.lz4_enabled,
            data_lz4=data and self.data_lz4,
            source=self.cfg.source,
        )

        self.publish(status, snapshot)
