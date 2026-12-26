"""PC 端数据链会话协商/回退测试（真实 TCP 回环 + 按规范拼装的假 Hub）。"""
from __future__ import annotations

import asyncio
import contextlib
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import net_fixtures as fx
from net_env import config as net_config
from net_env import protocol as p
from net_env import session as net_session

Session = net_session.Session
NetConfig = net_config.NetConfig
KEY = "ab" * 16
CID = "c" * 32
TOKEN = "1" * 32


async def read_frame(reader):
    raw = await reader.readexactly(4)
    (size,) = struct.unpack("<I", raw)
    body = await reader.readexactly(size)
    return body[0], body[1], body[2:]


async def wait_until(predicate, timeout=8.0, message="等待条件超时"):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError(message)
        await asyncio.sleep(0.02)


def port_of(server):
    return server.sockets[0].getsockname()[1]


def cfg_for(port):
    return NetConfig(
        host="127.0.0.1",
        port=port,
        key=KEY,
        cid=CID,
        preferred_server=None,
    )


class V3Lz4SessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stop = asyncio.Event()
        self.state = {"hello": [], "dhello": [], "stats": [], "dstart": []}

    async def test_v3_lz4_nick_negotiation_and_dynamic_decompression(self):
        state = self.state

        async def data_handler(reader, writer):
            try:
                kind, flags, payload = await read_frame(reader)
                state["dhello"].append((kind, flags, p.parse_text(payload)))
                p.send_frame(
                    writer, p.DACK, ok=1, code=0, t1=111, mode=1, mver=5, v=3, lz4=1
                )
                await writer.drain()
                kind, flags, payload = await read_frame(reader)
                state["dstart"].append((kind, flags))
                writer.write(fx.frame(p.META, fx.meta_payload([
                    (0, 1, 7, ["Pilot One", "veh-1", "exp_tank"]),
                ])))
                raw1 = fx.snapshot_payload(
                    version=3, seq=1,
                    players=[fx.entity_row(3, slot=1, rev=7, observer=4, confidence=0x03)],
                )
                writer.write(fx.frame(p.SNAP, fx.lz4_wrap(raw1), p.FRAME_FLAG_LZ4))
                await writer.drain()
                await asyncio.sleep(0.05)
                raw2 = fx.snapshot_payload(
                    version=3, seq=2,
                    players=[fx.entity_row(3, slot=1, rev=7, observer=2, confidence=0x01)],
                )
                writer.write(fx.frame(p.SNAP, raw2, 0))
                await writer.drain()
                while not self.stop.is_set():
                    try:
                        kind, flags, payload = await asyncio.wait_for(read_frame(reader), 0.1)
                    except TimeoutError:
                        continue
                    except (asyncio.IncompleteReadError, ConnectionError, OSError):
                        break
                    if kind == p.DBYE:
                        break
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                pass
            finally:
                writer.close()

        data_server = await asyncio.start_server(data_handler, "127.0.0.1", 0)
        data_port = port_of(data_server)

        async def hb_handler(reader, writer):
            try:
                kind, flags, payload = await read_frame(reader)
                state["hello"].append((kind, flags, p.parse_text(payload)))
                p.send_frame(
                    writer, p.WELCOME, v=3, sid="a1b2c3d4", tok=TOKEN, ttl=60000,
                    mode=1, mver=5, t=111, hb=300,
                    srv=f"1,127.0.0.1,{data_port},4,0", lz4=1,
                )
                await writer.drain()
                while not self.stop.is_set():
                    try:
                        kind, flags, payload = await asyncio.wait_for(read_frame(reader), 0.1)
                    except TimeoutError:
                        continue
                    except (asyncio.IncompleteReadError, ConnectionError, OSError):
                        break
                    if kind == p.PING:
                        fields = p.parse_text(payload)
                        p.send_frame(writer, p.PONG, t0=fields["t0"], t1=222)
                        await writer.drain()
                    elif kind == p.STATS:
                        state["stats"].append(p.parse_text(payload))
                    elif kind == p.BYE:
                        break
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                pass
            finally:
                writer.close()

        hb_server = await asyncio.start_server(hb_handler, "127.0.0.1", 0)
        try:
            published = []
            nick = {"value": "Test Pilot+1"}
            sess = Session(
                cfg_for(port_of(hb_server)),
                lambda status, snapshot: published.append((status, snapshot)),
                nick_provider=lambda: nick["value"],
            )
            wake = asyncio.Event()
            task = asyncio.create_task(sess.run(wake))
            try:
                await wait_until(
                    lambda: any(s is not None and s.version == 3 for _, s in published),
                    message="未收到 v3 快照",
                )
                await wait_until(
                    lambda: any(s is not None and s.seq == 2 for _, s in published),
                    message="未收到第二帧（未压缩 v3）",
                )
                snapshots = [s for _, s in published if s is not None]
                first = next(s for s in snapshots if s.seq == 1)
                second = next(s for s in snapshots if s.seq == 2)
                self.assertEqual(first.version, 3)
                self.assertEqual(first.players[0].observer_count, 4)
                self.assertEqual(first.players[0].confidence_flags, 0x03)
                self.assertEqual(first.players[0].player_id, "Pilot One")
                self.assertEqual(second.players[0].observer_count, 2)
                self.assertEqual(second.players[0].confidence_flags, 0x01)

                self.assertTrue(state["hello"])
                hello = state["hello"][0][2]
                self.assertEqual(hello["v"], "3")
                self.assertEqual(hello["lz4"], "1")
                self.assertEqual(hello["nick"], "Test%20Pilot+1")
                self.assertEqual(hello["key"], KEY)
                self.assertEqual(hello["cid"], CID)

                self.assertTrue(state["dhello"])
                _, dhello_flags, dhello = state["dhello"][0]
                self.assertEqual(dhello["v"], "3")
                self.assertEqual(dhello["lz4"], "1")
                self.assertEqual(dhello["srv"], "1")
                self.assertEqual(dhello["tok"], TOKEN)
                self.assertEqual(dhello["sid"], "a1b2c3d4")
                self.assertEqual(state["dstart"][0][0], p.DSTART)

                # Hello 已携带初始昵称，此时不需要额外的 Stats。
                self.assertEqual(state["stats"], [])
                nick["value"] = "切换 / 玩家+"
                expected = p.encode_nick(nick["value"])
                await wait_until(
                    lambda: any(s.get("nick") == expected for s in state["stats"]),
                    message="昵称变更后未收到 Stats",
                )
                self.assertTrue(
                    any(st.protocol_version == 3 and st.lz4 for st, _ in published)
                )
            finally:
                wake.set()
                await asyncio.wait_for(task, 5)
        finally:
            self.stop.set()
            hb_server.close()
            data_server.close()
            await hb_server.wait_closed()
            await data_server.wait_closed()


class V2FallbackSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stop = asyncio.Event()
        self.state = {"hello": [], "dhello": [], "stats": []}

    async def test_bad_version_on_v3_falls_back_to_v2_and_still_decodes(self):
        state = self.state
        hb_count = {"n": 0}

        async def data_handler(reader, writer):
            try:
                kind, flags, payload = await read_frame(reader)
                state["dhello"].append((kind, flags, p.parse_text(payload)))
                p.send_frame(writer, p.DACK, ok=1, code=0, t1=111, mode=1, mver=5)
                await writer.drain()
                await read_frame(reader)  # DSTART
                writer.write(fx.frame(p.META, fx.meta_payload([
                    (0, 1, 7, ["Pilot Two", "veh-2", "exp_tank"]),
                ])))
                writer.write(fx.frame(p.SNAP, fx.snapshot_payload(
                    version=2, seq=7,
                    players=[fx.entity_row(2, slot=1, rev=7)],
                ), 0))
                await writer.drain()
                while not self.stop.is_set():
                    try:
                        kind, flags, payload = await asyncio.wait_for(read_frame(reader), 0.1)
                    except TimeoutError:
                        continue
                    except (asyncio.IncompleteReadError, ConnectionError, OSError):
                        break
                    if kind == p.DBYE:
                        break
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                pass
            finally:
                writer.close()

        data_server = await asyncio.start_server(data_handler, "127.0.0.1", 0)
        data_port = port_of(data_server)

        async def hb_handler(reader, writer):
            try:
                kind, flags, payload = await read_frame(reader)
                fields = p.parse_text(payload)
                state["hello"].append(fields)
                hb_count["n"] += 1
                if hb_count["n"] == 1:
                    writer.write(fx.frame(p.BYE, b"code=1"))
                    await writer.drain()
                    return
                p.send_frame(
                    writer, p.WELCOME, v=2, sid="deadbeef", tok=TOKEN, ttl=60000,
                    mode=1, mver=5, t=111, hb=300,
                    srv=f"1,127.0.0.1,{data_port},4,0",
                )
                await writer.drain()
                while not self.stop.is_set():
                    try:
                        kind, flags, payload = await asyncio.wait_for(read_frame(reader), 0.1)
                    except TimeoutError:
                        continue
                    except (asyncio.IncompleteReadError, ConnectionError, OSError):
                        break
                    if kind == p.PING:
                        kv = p.parse_text(payload)
                        p.send_frame(writer, p.PONG, t0=kv["t0"], t1=222)
                        await writer.drain()
                    elif kind == p.STATS:
                        state["stats"].append(p.parse_text(payload))
                    elif kind == p.BYE:
                        break
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                pass
            finally:
                writer.close()

        hb_server = await asyncio.start_server(hb_handler, "127.0.0.1", 0)
        try:
            published = []
            sess = Session(
                cfg_for(port_of(hb_server)),
                lambda status, snapshot: published.append((status, snapshot)),
                nick_provider=lambda: "Pilot Two",
            )
            wake = asyncio.Event()
            task = asyncio.create_task(sess.run(wake))
            try:
                await wait_until(
                    lambda: any(s is not None and s.seq == 7 for _, s in published),
                    message="v2 回退后未收到快照",
                )
                snap = next(s for _, s in published if s is not None and s.seq == 7)
                self.assertEqual(snap.version, 2)
                self.assertEqual(snap.players[0].player_id, "Pilot Two")
                self.assertIsNone(snap.players[0].observer_count)
                self.assertIsNone(snap.players[0].confidence_flags)

                self.assertEqual(len(state["hello"]), 2)
                first, second = state["hello"]
                self.assertEqual(first["v"], "3")
                self.assertEqual(first["lz4"], "1")
                self.assertEqual(second["v"], "2")
                self.assertNotIn("lz4", second)
                self.assertEqual(second["nick"], "Pilot%20Two")

                self.assertEqual(len(state["dhello"]), 1)
                _, _, dhello = state["dhello"][0]
                self.assertEqual(dhello["v"], "2")
                self.assertNotIn("lz4", dhello)
                self.assertTrue(
                    any(
                        st.protocol_version == 2 and not st.lz4 and st.data_connected
                        for st, _ in published
                    )
                )
            finally:
                wake.set()
                await asyncio.wait_for(task, 5)
        finally:
            self.stop.set()
            hb_server.close()
            data_server.close()
            await hb_server.wait_closed()
            await data_server.wait_closed()

    async def test_v2_also_rejected_stops_session_with_bad_version(self):
        hellos = []

        async def hb_handler(reader, writer):
            try:
                kind, flags, payload = await read_frame(reader)
                hellos.append(p.parse_text(payload))
                writer.write(fx.frame(p.BYE, b"code=1"))
                await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError, OSError):
                pass
            finally:
                writer.close()

        server = await asyncio.start_server(hb_handler, "127.0.0.1", 0)
        try:
            sess = Session(cfg_for(port_of(server)), lambda *_: None)
            with self.assertRaises(p.ServerError) as ctx:
                await asyncio.wait_for(sess.run(asyncio.Event()), 5)
            self.assertEqual(ctx.exception.code, 1)
            await wait_until(lambda: len(hellos) == 2)
            self.assertEqual([h["v"] for h in hellos], ["3", "2"])
            self.assertNotIn("lz4", hellos[1])
        finally:
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    unittest.main()
