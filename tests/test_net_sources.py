"""Hub / FRP 两套临时配置，两个动态回环端口，不接入真实服务。"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import net_fixtures as fx
from test_net_session import cfg_for, port_of, read_frame, wait_until, TOKEN
from src.ui.dma_mode.net import NetClient, NetworkStatus, protocol as p
from src.ui.dma_mode.net.config import SOURCES
from src.ui.dma_mode.net.session import Session
from v4_samples import sample, snapshots, vector


class ViewerServers(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.hellos, self.data_hellos, self.commands, self.errors = [], [], [], []
        self.hb_lz4, self.data_lz4 = True, True
        self.sid = "1234abcd"
        self.welcome = b"v=4 snap_layout=2"
        self.acks = {}
        self.fallback_replies = []
        self.starts = []
        self.stats = []
        self.extra_server = ""
        self.data_error = None
        self.hb = await self.enterAsyncContext(await asyncio.start_server(self.handle, "127.0.0.1", 0))
        self.data = await self.enterAsyncContext(await asyncio.start_server(self.handle, "127.0.0.1", 0))
        self.keys = {"hub": "aB" * 16, "frp": "CD" * 16}
        self.client = NetClient(self.root, self.root / "data", nick_provider=lambda: "一号")

    async def asyncTearDown(self):
        await asyncio.to_thread(self.client.stop)
        self.assertEqual(self.errors, [])

    def config(self, source, auto=False):
        raw = dict(heartbeat_host="127.0.0.1", heartbeat_port=port_of(self.hb),
                   client_key=self.keys[source], auto_connect=auto, preferred_server=1)
        (self.root / SOURCES[source]).write_text(json.dumps(raw), encoding="utf-8-sig")

    async def handle(self, reader, writer):
        try:
            kind, flags, payload = await read_frame(reader)
            self.assertEqual(flags, 0)
            for key, exact in ((b"v=", b"v=4"), (b"snap_layout=", b"snap_layout=2")):
                self.assertEqual([i for i in payload.split(b" ") if i.startswith(key)], [exact])
            fields = p.parse_text(payload)
            if kind == p.HELLO:
                self.hellos.append(fields)
                self.assertEqual(fields.get("lz4"), "1")
                self.hb_writer = writer
                srv = f"1,127.0.0.1,{port_of(self.data)},4,0" + self.extra_server
                body = f" sid={self.sid} tok={TOKEN} ttl=60000 hb=300 mver=0 srv={srv}"
                if self.hb_lz4:
                    body += " lz4=1"
                writer.write(fx.frame(p.WELCOME, self.welcome + body.encode()))
                while True:
                    kind, _, payload = await read_frame(reader)
                    self.commands.append(kind)
                    if kind == p.PING:
                        p.send_frame(writer, p.PONG, t0=p.parse_text(payload)["t0"])
                    elif kind == p.STATS:
                        self.stats.append(p.parse_text(payload))
                    elif kind == p.FB_ON:
                        if self.fallback_replies:
                            writer.write(self.fallback_replies.pop(0))
                        elif self.hb_lz4:
                            raw = fx.snapshot_payload(air=True, flags=2, players=[
                                fx.entity_row(air=True, slot=i, entity_id=i+1) for i in range(3)])
                            writer.write(fx.frame(p.SNAP, fx.lz4_wrap(raw), 128))
                        else:
                            writer.write(sample(6)[1])
                    elif kind == p.FB_OFF:
                        writer.write(sample(6)[1])  # 正式流已接管，忽略迟到降级帧
                        p.send_frame(writer, p.CTRL, cmd="fb_off_ack")
                    elif kind == p.BYE:
                        return
            else:
                self.assertEqual(kind, p.DHELLO)
                self.data_hellos.append(fields)
                if self.data_error == "bye":
                    p.send_frame(writer, p.DBYE, code=1)
                    return
                ack = b"ok=1 code=0 v=4 snap_layout=2"
                if self.data_lz4:
                    ack += b" lz4=1"
                writer.write(fx.frame(p.DACK, self.acks.get(fields["srv"], ack)))
                kind, flags, payload = await read_frame(reader)
                if kind == p.DBYE:
                    return
                self.assertEqual((kind, flags, payload), (p.DSTART, 0, b""))
                self.starts.append(fields["srv"])
                if self.data_error == "snap":
                    writer.write(fx.frame(p.SNAP, fx.snapshot_payload(3)))
                    return
                if self.data_error == "quota":
                    p.send_frame(writer, p.DBYE, code=4)
                    return
                self.data_writer = writer
                if self.data_error == "ordinary":
                    writer.write(vector("M1") + vector("D1"))
                elif self.data_error == "meta":
                    writer.write(vector("M2"))
                else:
                    writer.write(sample(2 if self.data_lz4 or self.data_error == "compressed" else 1)[1])
                await reader.read()
        except (EOFError, ConnectionError):
            pass
        except Exception as exc:
            self.errors.append(exc)
        finally:
            writer.close()

    async def test_switch_profiles_negotiation_and_generation(self):
        c = self.client
        self.config("hub")
        c.start()
        await wait_until(lambda: c.get_network_status().status_text == "自动连接已关闭")
        self.assertFalse(self.hellos)
        self.assertFalse(c.reconnect())
        await wait_until(lambda: c.get_latest_snapshot() is not None)
        initial = c.get_latest_snapshot()
        self.assertIn("缺少", c.switch_source("frp"))
        (self.root / SOURCES["frp"]).write_text("{", encoding="ascii")
        self.assertIn("格式错误", c.switch_source("frp"))
        self.assertIs(c.get_latest_snapshot(), initial)
        self.config("frp")
        for hb, data in [(0, 0), (1, 1), (1, 0)]:
            self.hb_lz4, self.data_lz4 = hb, data
            for source in ("frp", "hub"):
                with self.subTest(source=source, hb=hb, data=data):
                    n = len(self.hellos)
                    self.assertFalse(c.switch_source(source))
                    c._publish(NetworkStatus("old"), initial, generation=initial.stream_epoch[0])
                    self.assertIsNone(c.get_latest_snapshot())
                    await wait_until(lambda: c.get_latest_snapshot() is not None, timeout=4)
                    status, s = c.get_state()
                    self.assertEqual((status.source, status.protocol_version, s.version),
                                     (source, 4, 4))
                    self.assertEqual((status.heartbeat_lz4, status.data_lz4), (hb, data))
                    self.assertEqual([h["v"] for h in self.hellos[n:]], ["4"])
                    self.assertEqual(self.hellos[-1]["key"], self.keys[source])
                    self.assertEqual(self.data_hellos[-1].get("lz4"), "1" if hb else None)
                    self.assertEqual(s.viewer_nick, "一号")
        self.assertEqual(len({h["cid"] for h in self.hellos}), 1)
        self.assertFalse(c.switch_source("frp"))
        self.assertFalse(c.switch_source("hub"))
        await wait_until(lambda: c.get_latest_snapshot() is not None)
        self.assertEqual(c.get_network_status().source, "hub")
        self.assertEqual(NetClient(self.root, self.root / "data").get_network_status().source, "hub")

    async def test_old_hub_and_frp_wait_for_manual_retry(self):
        self.welcome = b"v=4"
        self.config("hub", auto=True)
        self.config("frp")
        self.client.start()
        for i, source in enumerate(("hub", "frp"), 1):
            if i == 2:
                self.assertFalse(self.client.switch_source(source))
            await wait_until(lambda: self.client.get_network_status().status_text == "连接验证失败")
            status, frame = self.client.get_state()
            self.assertEqual(status.source, source)
            self.assertIn("V4 布局 2", status.last_error)
            self.assertIsNone(frame)
            self.assertEqual(len(self.hellos), i)
            self.assertFalse(self.data_hellos)
        self.welcome = b"v=4 snap_layout=2"
        self.assertFalse(self.client.reconnect())
        await wait_until(lambda: self.client.get_latest_snapshot() is not None)
        self.assertEqual(self.client.get_network_status().source, "frp")

    async def session(self, nick_provider=None):
        stop = asyncio.Event()
        session = Session(cfg_for(port_of(self.hb)), lambda *_: None, nick_provider=nick_provider)
        task = asyncio.create_task(session.run(stop))

        async def cleanup():
            stop.set()
            await task

        self.addAsyncCleanup(cleanup)
        return session

    async def test_data_errors_do_not_downgrade_fallback_then_restore(self):
        self.data_error = "bye"
        s = await self.session()
        await wait_until(lambda: s.fb_state == "on")
        self.assertTrue(s.snapshot.fallback)
        self.assertTrue(s.snapshot.air_mode)
        self.assertEqual(len(s.snapshot.players), 3)
        self.assertFalse(s.snapshot.rockets)
        epoch = s.snapshot.stream_epoch
        for error in ("snap", "ordinary", "quota"):
            self.data_error = error
            n = len(self.data_hellos)
            s.next_probe = 0
            await wait_until(lambda: len(self.data_hellos) > n and s.data_task is None)
            self.assertEqual(s.protocol_version, 4)
            self.assertTrue(s.snapshot.fallback)
        self.data_error = "meta"
        p.send_frame(self.hb_writer, p.CTRL, cmd="token", tok="2" * 32, ttl=60000)
        await wait_until(lambda: s.token == "2" * 32)
        s.next_probe = 0
        await wait_until(lambda: s.waiting_first and self.data_hellos[-1]["tok"] == "2"*32)
        self.assertEqual(s.fb_state, "on")
        self.assertTrue(s.snapshot.fallback)
        self.assertNotIn(p.FB_OFF, self.commands)
        self.data_writer.write(vector("W1"))
        await wait_until(lambda: s.server_id == 1 and s.fb_state == "off")
        self.assertEqual(self.data_hellos[-1]["tok"], "2" * 32)
        self.assertNotEqual(s.snapshot.stream_epoch, epoch)
        self.assertFalse(s.snapshot.fallback)
        self.assertEqual(s.snapshot.players[0].player_id, "Pilot")
        self.assertIsNone(s.fb_decoder)
        self.assertIn(p.FB_OFF, self.commands)
        self.assertEqual(len(self.hellos), 1)

    async def test_single_incompatible_node_does_not_block_other_nodes(self):
        self.extra_server = f";2,127.0.0.1,{port_of(self.data)},4,0"
        self.acks["2"] = b"ok=1 v=4"
        s = await self.session()
        await wait_until(lambda: s.server_id == 1)
        self.assertEqual(s.snapshot.version, 4)
        self.assertEqual({h["srv"] for h in self.data_hellos}, {"1", "2"})
        self.assertEqual(self.starts, ["1"])
        self.assertEqual(len(self.hellos), 1)

    async def test_bad_ack_or_unsolicited_lz4_never_starts_data(self):
        self.hb_lz4 = False
        s = await self.session()
        await wait_until(lambda: s.fb_state == "on")
        self.assertNotIn("lz4", self.data_hellos[0])
        self.assertTrue(s.snapshot.fallback)
        self.assertFalse(s.lz4_enabled)
        for ack in (b"ok=1 snap_layout=2", b"ok=1 v=2 snap_layout=2", b"ok=1 v=3 snap_layout=2",
                    b"ok=1 v=4 snap_layout=2 ok=1", b"ok=1 v=4 snap_layout=2 snap_layout=2",
                    b"ok=1 v=4 snap_layout=2 lz4=", b"ok=1 v=4 snap_layout=2 code=00"):
            with self.subTest(ack=ack):
                self.acks["1"] = ack
                before = len(self.data_hellos)
                s.next_probe = 0
                await wait_until(lambda: len(self.data_hellos) > before and s.data_task is None)
                self.assertFalse(self.starts)
                self.assertTrue(s.snapshot.fallback)
        self.acks["1"] = b"ok=1 v=4 snap_layout=2"
        self.data_lz4 = False
        s.next_probe = 0
        await wait_until(lambda: s.server_id == 1)
        self.assertEqual(self.starts, ["1"])
        self.assertFalse(s.data_lz4)

    async def test_compression_is_local_to_heartbeat_and_each_data_socket(self):
        self.extra_server = f";2,127.0.0.1,{port_of(self.data)},4,0"
        self.acks["2"] = b"ok=1 v=4"
        self.data_lz4 = False
        self.data_error = "compressed"
        s = await self.session()
        await wait_until(lambda: s.fb_state == "on")
        self.assertTrue(s.lz4_enabled)
        self.assertTrue(s.snapshot.air_mode)
        self.assertFalse(s.data_lz4)
        self.data_error = None
        s.next_probe = 0
        await wait_until(lambda: s.server_id == 1 and s.fb_state == "off")
        self.assertFalse(s.data_lz4)
        self.assertIsNone(s.fb_decoder)
        self.data_lz4 = True
        self.acks = {"1": b"ok=1 v=4"}
        p.send_frame(self.data_writer, p.DBYE, code=4)
        await wait_until(lambda: s.server_id == 2)
        self.assertTrue(s.data_lz4)
        self.assertEqual(self.starts, ["1", "1", "2"])
        self.assertEqual(len(self.hellos), 1)

    async def test_reconnect_reprobes_on_permission_or_session_change(self):
        s = await self.session()
        await wait_until(lambda: s.server_id == 1)
        self.assertTrue(s.data_lz4)
        for i, sid in enumerate((self.sid, "new-session"), 2):
            prev = s.snapshot
            self.sid = sid
            self.hb_lz4 = self.data_lz4 = False
            p.send_frame(self.hb_writer, p.BYE, code=0)
            await wait_until(lambda: len(self.starts) == i and s.server_id == 1)
            self.assertEqual(self.data_hellos[-1]["sid"], sid)
            self.assertNotIn("lz4", self.data_hellos[-1])
            self.assertFalse(s.data_lz4)
            self.assertNotEqual(prev.stream_epoch, s.snapshot.stream_epoch)
        self.assertEqual(len({h["cid"] for h in self.hellos}), 1)

    async def test_stats_switch_waits_for_new_keyframe(self):
        nick = ["一号"]
        s = await self.session(lambda: nick[0])
        await wait_until(lambda: s.server_id == 1)
        initial = s.snapshot
        nick[0] = "Pilot"
        await wait_until(lambda: self.stats == [{"nick": "Pilot"}])
        self.assertIsNone(s.snapshot)
        self.assertTrue(s.wait_keyframe)
        self.data_writer.write(vector("M1") + vector("D1") + vector("M2") + vector("W1"))
        await wait_until(lambda: s.snapshot is not None)
        self.assertEqual((s.snapshot.players[0].player_id, s.snapshot.viewer_nick), ("Pilot", "Pilot"))
        self.assertNotEqual(initial.stream_epoch, s.snapshot.stream_epoch)
        nick[0] = ""
        await wait_until(lambda: self.stats[-1] == {"nick": ""})
        self.assertIsNone(s.snapshot)
        self.data_writer.write(vector("W1"))
        await wait_until(lambda: s.snapshot is not None)
        self.assertIsNone(s.snapshot.players[0].player_id)
        self.assertEqual(s.snapshot.viewer_nick, "")

    async def test_rename_before_first_snap_abandons_old_probe(self):
        self.data_error = "meta"
        nick = ["Pilot"]
        s = await self.session(lambda: nick[0])
        await wait_until(lambda: self.starts and s.waiting_first)
        old_writer = self.data_writer
        self.data_error = None
        nick[0] = "一号"
        await wait_until(lambda: self.stats == [{"nick": p.encode_nick(nick[0])}])
        await wait_until(lambda: s.server_id == 1, timeout=2)
        self.assertIsNot(old_writer, self.data_writer)
        self.assertTrue(old_writer.is_closing())
        self.assertEqual(s.snapshot.players[0].player_id, nick[0])
        self.assertEqual(s.snapshot.viewer_nick, nick[0])

    async def test_rename_reopens_fallback_without_old_names(self):
        self.data_error = "bye"
        meta = fx.meta_payload([(0, 7, 0x11223344, ["Old", "T1", "exp_tank"])])
        self.fallback_replies = [fx.frame(p.META, meta) + vector("F1"), vector("F1")]
        nick = ["old"]
        s = await self.session(lambda: nick[0])
        await wait_until(lambda: s.fb_state == "on")
        self.assertEqual(s.snapshot.players[0].player_id, "Old")
        epoch = s.snapshot.stream_epoch
        nick[0] = "new"
        await wait_until(lambda: self.commands.count(p.FB_ON) == 2 and s.fb_state == "on")
        self.assertEqual([c for c in self.commands if c in (p.FB_ON, p.FB_OFF)],
                         [p.FB_ON, p.FB_OFF, p.FB_ON])
        self.assertNotEqual(s.snapshot.stream_epoch, epoch)
        self.assertEqual(s.snapshot.viewer_nick, "new")
        self.assertIsNone(s.snapshot.players[0].player_id)

    async def test_compatible_heartbeat_reconnect_preserves_live_data(self):
        s = await self.session()
        await wait_until(lambda: s.server_id == 1)
        prev = s.snapshot
        p.send_frame(self.hb_writer, p.BYE, code=1)  # 已完成 Hello
        await wait_until(lambda: len(self.hellos) == 2 and s.hb_writer is not None)
        self.assertEqual([h["v"] for h in self.hellos], ["4", "4"])
        self.assertEqual(len(self.data_hellos), 1)
        published = []
        s.publish = lambda status, snapshot: published.append(snapshot)
        s._report()
        self.assertIsNone(published[-1])
        row = prev.players[0]
        raw = fx.snapshot_payload(4, seq=prev.seq+1, flags=0, mode=prev.mode, mver=prev.mode_version,
                                  players=[fx.entity_row(4, slot=row.slot, rev=row.rev)])
        self.data_writer.write(fx.frame(p.SNAP, raw))
        await wait_until(lambda: s.snapshot is not prev)
        self.assertEqual(s.snapshot.players[0].player_id, row.player_id)
        self.assertEqual(s.snapshot.stream_epoch, prev.stream_epoch)
        s._report()
        self.assertIs(published[-1], s.snapshot)


class SessionBoundaries(unittest.IsolatedAsyncioTestCase):
    async def test_high_revision_and_grace_expiry(self):
        s = Session(cfg_for(1), lambda *_: None)
        s.server_id = 3
        s.data_lz4 = True
        s.hb_writer = unittest.mock.Mock()
        s.token = TOKEN
        first = snapshots(1)[0]
        s._accept(first)
        s._accept(first._replace(keyframe=False, mode_version=first.mode_version + (1 << 32)))
        self.assertEqual(s.snapshot.stream_epoch, (0, 2))
        await s._heartbeat_lost(EOFError())
        self.assertIsNone(s.token)
        s.next_heartbeat = s.grace_until + 1
        with patch("src.ui.dma_mode.net.session.clock", return_value=s.grace_until - .01):
            await s._tick()
            self.assertEqual(s.server_id, 3)
        with patch("src.ui.dma_mode.net.session.clock", return_value=s.grace_until):
            await s._tick()
            self.assertIsNone(s.server_id)
            self.assertFalse(s.data_lz4)
            self.assertIsNone(s.snapshot)

    async def test_pending_meta_cannot_cross_nick_change(self):
        nick = ["old"]
        s = Session(cfg_for(1), lambda *_: None, nick_provider=lambda: nick[0])
        s.hb_writer = unittest.mock.Mock()
        s.hb_writer.is_closing.return_value = False
        s.announced_nick = nick[0]
        s.server_id = 1
        reader, dec = asyncio.StreamReader(), p.Decoder()
        task = asyncio.create_task(s._next_snapshot(reader, dec, snapshots(1)[0]))
        reader.feed_data(vector("M2"))
        await wait_until(lambda: dec.pending_meta)
        nick[0] = "new"
        s._sync_nick()
        reader.feed_data(vector("W1"))
        frame = await task
        self.assertIsNone(frame.players[0].player_id)
        self.assertFalse(dec.meta)

    async def test_room_switch_wire_and_expiry(self):
        feed = []
        s = Session(cfg_for(1), lambda status, frame: feed.append(frame), generation=6)
        reader = asyncio.StreamReader()
        reader.feed_data(sample(10)[1])
        dec = p.Decoder(version=4)
        s._accept(await s._next_snapshot(reader, dec))
        first = s.snapshot
        s._accept(await s._next_snapshot(reader, dec, first))
        second = s.snapshot
        self.assertEqual((first.seq, second.seq), (1, 1))
        self.assertEqual(second.players[0].player_id, "三号")
        self.assertEqual(second.stream_epoch, (6, 2))
        s._accept(second._replace(keyframe=False, received_time=second.received_time + 2))
        self.assertIs(s.snapshot, second)
        for elapsed in (2.999, 3.0):
            with patch("src.ui.dma_mode.net.session.clock", return_value=second.received_time + elapsed):
                s._report()
        self.assertEqual(feed, [second, None])
        s._accept(second._replace(keyframe=False, seq=6))
        self.assertEqual(s.snapshot.stream_epoch, (6, 2))
        s._accept(second._replace(keyframe=False, seq=0))
        self.assertEqual(s.snapshot.stream_epoch, (6, 3))

    async def test_only_initial_hb_bye_is_a_version_rejection(self):
        for error in (p.ServerError(1, p.DBYE), p.ServerError(1), p.ServerError(1, p.BYE),
                      TimeoutError(), ValueError()):
            s = Session(cfg_for(1), lambda *_: None)
            await s._heartbeat_lost(error)
            self.assertEqual(s.protocol_version, 4)
        with self.assertRaises(p.ServerError):
            await s._heartbeat_lost(p.ServerError(2, p.BYE))

    async def test_nick_clear_vs_unavailable(self):
        nick = ["old"]
        s = Session(cfg_for(1), lambda *_: None, nick_provider=lambda: nick[0])
        s.hb_writer = unittest.mock.Mock()
        s.hb_writer.is_closing.return_value = False
        s.announced_nick = "old"
        s.server_id = 1
        s._accept(snapshots(10)[0])
        for invalid in (None, "长" * 22):
            nick[0] = invalid
            s._sync_nick()
            self.assertIsNotNone(s.snapshot)
        nick[0] = ""
        s._sync_nick()
        self.assertTrue(s.hb_writer.write.call_args.args[0].endswith(b"nick="))
        self.assertIsNone(s.snapshot)
        self.assertTrue(s.wait_keyframe)
