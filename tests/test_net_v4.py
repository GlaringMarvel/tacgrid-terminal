"""从观看口完整 TCP 帧到不可变快照的回归测试。"""

import asyncio
import hashlib
import struct
import sys
import unittest
from unittest.mock import patch

from src.ui.dma_mode.net import protocol as p
import net_fixtures as fx
from v4_samples import ROOT, EXPECTED, decoder, replay, sample, vector


class ViewerVectors(unittest.TestCase):
    def test_ground_and_compressed(self):
        m1, d1, z1 = map(vector, ("M1", "D1", "Z1"))
        self.assertEqual((len(m1), len(d1), len(z1)), (56, 174, 152))
        self.assertEqual(d1[51:53], b"\x01\x36")
        self.assertEqual(struct.unpack_from("<I", z1, 6)[0], 168)
        self.assertEqual(p.decompress_lz4_block(z1[6:]), d1[6:])
        with patch.dict(sys.modules, {"lz4.block": None}):
            self.assertEqual(p.decompress_lz4_block(z1[6:]), d1[6:])
        with self.assertRaises(ValueError):
            replay(m1, z1)
        s = replay(m1, d1)
        compressed = replay(m1, z1, lz4=True)
        self.assertEqual(s, compressed._replace(received_time=s.received_time))
        self.assertEqual((s.seq, s.backend_time, s.mode_version), (0x01020304, 100, 0x100000001))
        self.assertFalse(s.keyframe)
        player, = s.players
        self.assertEqual((player.slot, player.entity_id, player.rev), (7, 0x12345678, 0x11223344))
        self.assertEqual((player.player_id, player.vehicle_id, player.vehicle_type), ("Enemy", "T1", "exp_tank"))
        self.assertEqual((player.protect, player.flags, player.super_time, player.pos, player.yaw),
                         (1, 0x36, 0.5, (1, 2, 3), 0x4000))
        self.assertEqual((player.observer_count, player.confidence_flags, player.gun_direction), (1, 0, (0, 1, 0)))
        self.assertFalse(hasattr(player, "reload"))
        rocket, = s.rockets
        self.assertEqual((rocket.id, rocket.tracking_flags, rocket.target_entity_id, rocket.reference_point),
                         ("R1", 5, player.entity_id, (1, 2, 3)))
        self.assertEqual((s.bombs[0].id, s.bombs[0].pos), ("B1", (40, 50, 60)))

    def test_fallback_and_air(self):
        f1, d2 = vector("F1"), vector("D2")
        self.assertEqual((len(f1), len(d2), d2[83:]), (73, 85, b"\x01\x00"))
        with self.assertRaises(ValueError):
            replay(f1)
        f = replay(f1, fallback=True)
        self.assertEqual((f.players[0].flags, f.players[0].player_id, f.players[0].gun_direction),
                         (0x16, None, None))
        s = replay(d2)
        r, = s.players
        self.assertEqual((s.air_mode, s.mode, r.flags, r.air_vel, r.gun_direction),
                         (True, 1, 0x17, (4, 5, 6), None))
        self.assertEqual((r.observer_count, r.confidence_flags), (1, 0))

    def test_personal_keyframe(self):
        m2, w1 = vector("M2"), vector("W1")
        self.assertEqual((len(m2), len(w1)), (45, 126))
        s = replay(m2, w1)
        me, = s.players
        rocket, = s.rockets
        self.assertEqual((s.keyframe, s.seq, me.enemy, me.entity_id, me.player_id, me.pos),
                         (True, 7, False, 8, "Pilot", (0, 0, 0)))
        self.assertEqual((rocket.entity_id, rocket.target_entity_id, rocket.reference_point),
                         (9, 8, (5, 0, 0)))
        with self.assertRaises(ValueError):
            replay(m2, w1[:52] + b"\x1e" + w1[53:])


class ViewerStreams(unittest.IsolatedAsyncioTestCase):
    async def test_wire_rejects_invalid_lengths_and_flags(self):
        for data in (p.U32.pack(1), p.U32.pack(p.MAX_BODY + 1),
                     fx.frame(p.WELCOME, b"v=4 snap_layout=2", 128),
                     fx.frame(p.META, b"", 128), fx.frame(p.SNAP, b"", 129)):
            reader = asyncio.StreamReader()
            reader.feed_data(data)
            reader.feed_eof()
            with self.subTest(frame=data), self.assertRaises(ValueError):
                await p.Wire().receive(reader, p.WELCOME, p.META, p.SNAP)

    async def test_corpus(self):
        self.assertEqual(set(EXPECTED), {p.relative_to(ROOT).as_posix()
                                         for group in (ROOT, ROOT / "invalid") for p in group.glob("*.bin")})
        for name, info in EXPECTED.items():
            with self.subTest(stream=name):
                data = (ROOT / name).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), info["sha256"])
                self.assertEqual(len(data), info["wire_bytes"])
                wire, reader = p.Wire(), asyncio.StreamReader()
                reader.feed_data(data[:3])
                asyncio.get_running_loop().call_soon(reader.feed_data, data[3:])
                asyncio.get_running_loop().call_soon(reader.feed_eof)
                if "reject" in info:
                    dec = p.Decoder(version=4, fallback="fallback-" in name, lz4_enabled=True)
                    kind, flags, payload = await wire.receive(reader, p.META, p.SNAP)
                    if info["reject"] == "version":
                        self.assertEqual(kind, p.META)
                        dec.feed(kind, payload, flags)
                        kind, flags, payload = await wire.receive(reader, p.SNAP)
                    error = p.ServerError if info["reject"] == "version" else ValueError
                    with self.assertRaises(error):
                        dec.feed(kind, payload, flags)
                    self.assertEqual(dec.meta, {})
                    self.assertEqual(dec.pending_meta, {})
                    self.assertTrue(reader.at_eof())
                    continue
                self.assertEqual((info["version"], info["snap_layout"]), (4, 2))
                dec = decoder(info)
                for event in info["frames"]:
                    self.assertEqual(wire.received_bytes, event["wire_offset"])
                    kind, flags, payload = await wire.receive(reader, p.META, p.SNAP)
                    self.assertEqual((kind, flags), (event["type"], event["flags"]))
                    self.assertEqual(len(payload) + 6, event["wire_bytes"])
                    frame = dec.feed(kind, payload, flags)
                    raw = p.decompress_lz4_block(payload) if flags else payload
                    self.assertEqual(len(raw), event["raw_payload_bytes"])
                    if kind == p.META:
                        self.assertIsNone(frame)
                        for entry in event["meta"]:
                            self.assertEqual(dec.pending_meta[entry["section"], entry["slot"]],
                                             (entry["rev"], tuple(entry["strings"])))
                    else:
                        self.check_snapshot(frame, event, raw)
                self.assertEqual(wire.received_bytes, len(data))
                self.assertTrue(reader.at_eof())

    def check_snapshot(self, s, event, raw):
        h = event["header"]
        self.assertEqual((s.seq, s.version, s.backend_time, s.mode, s.mode_version),
                         (h["seq"], h["version"], h["time_ms"], h["mode"], h["revision"]))
        self.assertEqual(s.keyframe + 2*s.fallback + 4*s.air_mode, h["snap_flags"])
        offset = 33
        for i, section in enumerate(("players", "units", "rockets", "bombs")):
            rows = getattr(s, section)
            self.assertEqual(len(rows), h["counts"][i])
            for row, expected in zip(rows, event[section], strict=True):
                self.assertEqual(offset, expected["offset"])
                names = ([row.player_id, row.vehicle_id, row.vehicle_type]
                         if i < 2 else [row.id])
                self.assertEqual(names, expected["strings"])
                for field, value in expected.items():
                    if field not in ("offset", "row_bytes", "strings"):
                        actual = getattr(row, "flags" if field == "row_flags" else field)
                        self.assertEqual(actual, tuple(value) if isinstance(value, list) else value)
                # 线上扩展按原始位计数，即使无效方向、目标或 Q 已被语义校验清除。
                size = (32 + 12*s.air_mode if i < 2 else 34) + 2
                if i == 0 and raw[offset + 13] & 0x20:
                    size += 12
                if i == 2:
                    track = raw[offset + 36]
                    size += 1 + 4*bool(track & 3) + 12*bool(track & 4)
                self.assertEqual(size, expected["row_bytes"])
                offset += size
        self.assertEqual(offset, event["raw_payload_bytes"])


class DecoderEdges(unittest.TestCase):
    def test_keyframe_keeps_only_matching_names_then_slot_changes_entity(self):
        dec = p.Decoder()
        dec.feed(p.META, fx.meta_payload([(0, 0, 7, ["Old", "", ""]),
                                          (0, 1, 7, ["Absent", "", ""]),
                                          (0, 2, 8, ["Wrong rev", "", ""])]))
        s = dec.feed(p.SNAP, fx.snapshot_payload(players=[fx.entity_row(), fx.entity_row(slot=2, entity_id=2)]))
        self.assertEqual([r.player_id for r in s.players], ["Old", None])
        self.assertEqual(set(dec.meta), {(0, 0)})
        dec.feed(p.META, fx.meta_payload([(0, 0, 8, ["New", "", ""])]))
        s = dec.feed(p.SNAP, fx.snapshot_payload(flags=0, seq=2, players=[
            fx.entity_row(entity_id=10, rev=8), fx.entity_row(slot=1), fx.entity_row(slot=2, rev=8)]))
        self.assertEqual(s.players[0].entity_id, 10)
        self.assertEqual([r.player_id for r in s.players], ["New", None, None])
        for name in ("Bad1", "Bad2"):
            dec.feed(p.META, fx.meta_payload([(0, 0, 8, [name, "", ""])]))
        with self.assertRaises(ValueError):
            dec.feed(p.SNAP, fx.snapshot_payload(players=[fx.entity_row(row_flags=8)]))
        self.assertFalse(dec.pending_meta)
        self.assertEqual(dec.meta[0, 0][1][0], "New")

    def test_meta_commit_and_boundary(self):
        d = p.Decoder(version=4)
        row = fx.entity_row(4)
        for nick in ("Old", "New"):
            d.feed(p.META, fx.meta_payload([(0, 0, 7, [nick, "", ""])]))
        s = d.feed(p.SNAP, fx.snapshot_payload(4, players=[row]))
        self.assertEqual(s.players[0].player_id, "New")
        d.feed(p.META, fx.meta_payload([(0, 0, 7, ["Broken", "", ""])]))
        with self.assertRaises(ValueError):
            d.feed(p.SNAP, fx.snapshot_payload(4, players=[row]) + b"x")
        self.assertEqual(d.feed(p.SNAP, fx.snapshot_payload(4, flags=0, players=[row])).players[0].player_id, "New")
        self.assertIsNone(d.feed(p.SNAP, fx.snapshot_payload(4, players=[row])).players[0].player_id)

    def test_invalid_fields_are_independent(self):
        for bad in (dict(state=2), dict(pos=(float("nan"), 0, 0))):
            s = p.Decoder(version=4).feed(p.SNAP, fx.snapshot_payload(
                4, players=[fx.entity_row(4)], units=[fx.entity_row(4, **bad)],
                rockets=[fx.ammo_row(4) + struct.pack("<BI3f", 5, 1, 0, 0, 0)]))
            self.assertEqual(s.ambiguous_entity_ids, {1})
            self.assertEqual(s.rockets[0].tracking_flags, 4)
            self.assertIsNone(s.rockets[0].target_entity_id)
            self.assertEqual(s.rockets[0].reference_point, (0, 0, 0))
        s = p.Decoder(version=4).feed(p.SNAP, fx.snapshot_payload(
            4, players=[fx.entity_row(4, row_flags=32) + struct.pack("<3f", 5, 0, 0)],
            rockets=[fx.ammo_row(4) + struct.pack("<BI3f", 5, 1, float("inf"), 0, 0)]))
        self.assertIsNone(s.players[0].gun_direction)
        self.assertEqual(s.rockets[0].tracking_flags, 1)
        self.assertIsNone(s.rockets[0].reference_point)

    def test_layout_and_unnegotiated_lz4(self):
        for raw in (fx.snapshot_payload(4, flags=8),
                    fx.snapshot_payload(4, players=[fx.entity_row(4, row_flags=64)]),
                    fx.snapshot_payload(4, units=[fx.entity_row(4, row_flags=32)]),
                    fx.snapshot_payload(4, air=True, players=[fx.entity_row(4, air=True, row_flags=32)])):
            with self.assertRaises(ValueError):
                p.Decoder(version=4).feed(p.SNAP, raw)
        info, data = sample(2)
        with self.assertRaises(ValueError):
            p.Decoder(version=4).feed(p.SNAP, data[info["frames"][1]["wire_offset"]+6:], 128)
