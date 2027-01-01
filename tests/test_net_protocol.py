"""数据链 V4 布局 2 观看口解码回归测试。"""
from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import net_fixtures as fx
from net_env import protocol as p


class TextAndLz4Tests(unittest.TestCase):
    def test_text_kv_skips_repeated_spaces_and_first_key_wins(self):
        payload = b" v=3  v=2 key=abc  cid=xx=yy noequals  lz4=1 "
        self.assertEqual(
            p.parse_text(payload),
            {"v": "3", "key": "abc", "cid": "xx=yy", "lz4": "1"},
        )

    def test_text_kv_only_splits_on_literal_space(self):
        # Hub ParseKV 只认字面空格；tab 属于值的一部分。
        self.assertEqual(
            p.parse_text(b"a=1\tb=2 c=3"),
            {"a": "1\tb=2", "c": "3"},
        )
        self.assertEqual(p.parse_text(b""), {})

    def test_unique_negotiation_before_first_wins(self):
        for data in (False, True):
            prefix = b"ok=1 " if data else b""
            for good in (b"v=4 snap_layout=2", b" snap_layout=2  lz4=0 v=4 ", b"lz4=1 v=4 snap_layout=2"):
                payload = prefix + good + b" other=one other=two nick="
                fields = p.parse_handshake(payload, data=data, lz4_requested=True)
                self.assertEqual((fields["other"], fields["nick"]), ("one", ""))
            for bad in (b"v=4", b"snap_layout=2", b"snap_v=4 snap_layout=2", b"v=04 snap_layout=2",
                        b"v=4 snap_layout=02", b"v=4 snap_layout=2\t", b"v=3 snap_layout=2",
                        b"v=2 snap_layout=2", b"v=4 snap_layout=1", b"v=4 snap_layout=",
                        b"v=4 snap_layout=2 v", b"v=4 snap_layout=2 v=4", b"v=4 snap_layout=2 snap_layout=2",
                        b"v=4 snap_layout=2 lz4", b"v=4 snap_layout=2 lz4=", b"v=4 snap_layout=2 lz4=01",
                        b"v=4 snap_layout=2 lz4=2", b"v=4 snap_layout=2 lz4=0 lz4=0"):
                with self.subTest(bad=bad, data=data), self.assertRaises((ValueError, p.ServerError)):
                    p.parse_handshake(prefix + bad, data=data, lz4_requested=True)
            with self.assertRaises(ValueError):
                p.parse_handshake(prefix + b"v=4 snap_layout=2 lz4=1", data=data, lz4_requested=False)
        for ack in (b"", b"code=0", b"ok=01", b"ok=1 ok=1", b"ok=1 code=0 code=0",
                    b"ok=1 code=00", b"ok=1 code", b"ok=1 code=1", b"ok=1 code="):
            with self.subTest(ack=ack), self.assertRaises(ValueError):
                p.parse_handshake(b"v=4 snap_layout=2 " + ack, data=True, lz4_requested=True)
        with self.assertRaises(p.ServerError) as ctx:
            p.parse_handshake(b"ok=0 code=3", data=True, lz4_requested=True)
        self.assertEqual(ctx.exception.code, 3)

    def test_nick_percent_encoding_matches_hub_path_unescape(self):
        from urllib.parse import unquote

        for nick in ("Simple", "Test Pilot+1", "空格 与 + 号", "a/b?c=d&e%f", "玩家_123"):
            encoded = p.encode_nick(nick)
            self.assertNotIn(" ", encoded)
            self.assertNotIn("/", encoded)
            self.assertNotIn("?", encoded)
            self.assertEqual(unquote(encoded), nick)
        self.assertEqual(p.encode_nick("Test Pilot+1"), "Test%20Pilot+1")

    def test_lz4_wrapper_roundtrip_c_and_pure_python(self):
        raw = (b"player-01 pos=10,20,30 " * 40) + bytes(range(64))
        wrapped = fx.lz4_wrap(raw)
        self.assertEqual(p.decompress_lz4_block(wrapped), raw)
        self.assertEqual(
            p._lz4_block_decompress(wrapped[4:], len(raw)),
            raw,
        )

    def test_lz4_overlapping_match_is_decoded(self):
        # "abcabcabcabc..."：字面量 abc 后跟 offset=3 的重叠匹配。
        import lz4.block

        raw = b"abc" * 4000
        block = lz4.block.compress(raw, store_size=False)
        self.assertEqual(p._lz4_block_decompress(block, len(raw)), raw)

    def test_lz4_rejects_oversized_and_corrupt_headers(self):
        with self.assertRaises(ValueError):
            p.decompress_lz4_block(b"")
        with self.assertRaises(ValueError):
            p.decompress_lz4_block(p.U32.pack(0) + b"\x00")
        with self.assertRaises(ValueError):
            p.decompress_lz4_block(p.U32.pack(p.MAX_BODY + 1) + b"\x00")
        # 声明 100 字节但只给出一个空 token 块
        with self.assertRaises(ValueError):
            p.decompress_lz4_block(p.U32.pack(100) + b"\x00")
        raw = b"z" * 512
        wrapped = fx.lz4_wrap(raw)
        with self.assertRaises(ValueError):
            p.decompress_lz4_block(wrapped[:-3])

    def test_lz4_rejects_bad_blocks_with_and_without_extension(self):
        for raw_len, block in (
                (4, b""), (1, b"\x20ab"), (3, b"\x20ab"),
                (20, b"\x10a\x00\x00"), (20, b"\x10a\x02\x00"),
                (5, b"\x10a\x01\x00"),  # 仅靠一次匹配填满声明长度，缺块尾字面量
                (20, b"\x1fa\x01\x00\xff")):
            payload = p.U32.pack(raw_len) + block
            with self.subTest(size=raw_len, block=block):
                with self.assertRaises(ValueError):
                    p.decompress_lz4_block(payload)
                with patch.dict(sys.modules, {"lz4.block": None}), self.assertRaises(ValueError):
                    p.decompress_lz4_block(payload)


class SnapshotLayoutTests(unittest.TestCase):
    def test_only_layout_2_and_version_four(self):
        self.assertEqual((p.VERSION, p.SNAP_LAYOUT, p.VERSIONS), (4, 2, (4,)))
        self.assertEqual((p.SNAP_HEADER.size, p.ENTITY_BASE.size, p.ENTITY_AIR.size,
                          p.OBSERVATION.size, p.OBJECT_ROW.size), (33, 32, 44, 2, 34))
        for v in (2, 3, 5):
            with self.assertRaises(ValueError):
                p.Decoder(version=v)
            for dec in (p.Decoder(), p.Decoder(version=None), p.Decoder(version=4)):
                with self.assertRaises(p.ServerError) as ctx:
                    dec.feed(p.SNAP, fx.snapshot_payload(version=v))
                self.assertEqual(ctx.exception.code, 1)

    def test_optional_values_and_air_alignment(self):
        rows = [
            fx.entity_row(air=True, slot=0, row_flags=0x16, protect=0, super_time=0, yaw=0),
            fx.entity_row(air=True, slot=1, row_flags=0, protect=7, super_time=8, yaw=9),
            fx.entity_row(air=True, slot=2, rev=0xffffffff, super_time=float("inf"),
                          air_vel=(0, float("nan"), 0)),
            fx.entity_row(air=True, slot=3, rev=0, air_vel=(0, 0, 0)),
        ]
        dec = p.Decoder()
        dec.feed(p.META, fx.meta_payload([(0, 2, 0xffffffff, ["High", "", ""]),
                                          (0, 3, 0, ["Zero", "", ""])]))
        a, b, c, d = dec.feed(p.SNAP, fx.snapshot_payload(air=True, players=rows)).players
        self.assertEqual((a.protect, a.super_time, a.yaw, a.air_vel), (0, 0, 0, None))
        self.assertEqual((b.protect, b.super_time, b.yaw, b.air_vel), (None,)*4)
        self.assertEqual((c.player_id, c.super_time, c.air_vel), ("High", None, None))
        self.assertEqual((d.player_id, d.air_vel), ("Zero", (0, 0, 0)))

    def test_reject_wrong_mask_layout_and_extra_byte(self):
        row = fx.entity_row(row_flags=0)
        old = row[:12] + bytes(1) + row[12:]
        for bad in (old, row[:-1], row + bytes(1), fx.entity_row(enemy=2),
                    *(fx.entity_row(row_flags=f) for f in (0x08, 0x18, 0x38, 0x40, 0x80))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                p.Decoder().feed(p.SNAP, fx.snapshot_payload(players=[bad]))
        gun = fx.entity_row(row_flags=0x20) + struct.pack("<3f", 0, 0, 1)
        with self.assertRaises(ValueError):
            p.Decoder(fallback=True).feed(p.SNAP, fx.snapshot_payload(flags=2, players=[gun]))
        with self.assertRaises(ValueError):
            p.Decoder().feed(p.SNAP, bytes(9) + fx.snapshot_payload())
        for bad in (3, 7, 8):
            with self.assertRaises(ValueError):
                p.Decoder().feed(p.SNAP, fx.snapshot_payload(rockets=[fx.ammo_row() + bytes([bad])]))

    def test_mixed_rows_and_zero_ids(self):
        gun = fx.entity_row(slot=2, entity_id=3, row_flags=0x37) + struct.pack("<3f", 0, 1, 0)
        rockets = [
            fx.ammo_row(slot=0) + bytes(1),
            fx.ammo_row(slot=1) + struct.pack("<BI", 1, 1),
            fx.ammo_row(slot=2) + struct.pack("<B3f", 4, 7, 8, 9),
            fx.ammo_row(slot=3) + struct.pack("<BI3f", 6, 1, 1, 2, 3),
        ]
        raw = fx.snapshot_payload(players=[fx.entity_row(), gun], units=[fx.entity_row(entity_id=2)],
                                  rockets=rockets, bombs=[fx.ammo_row()])
        self.assertEqual(len(fx.frame(fx.SNAP, raw)), 369)
        s = p.Decoder().feed(p.SNAP, raw)
        self.assertEqual([r.tracking_flags for r in s.rockets], [0, 1, 4, 6])
        self.assertEqual((s.bombs[0].slot, s.bombs[0].tracking_flags), (0, 0))
        for eid, target, state in ((0, 1, 0), (1, 0, 0), (1, 1, 1)):
            invalid = fx.ammo_row(entity_id=eid) + struct.pack("<BI3f", 5, target, 1, 2, 3)
            s = p.Decoder().feed(p.SNAP, fx.snapshot_payload(
                players=[fx.entity_row(state=state)], rockets=[invalid, rockets[2]]))
            self.assertEqual([r.tracking_flags for r in s.rockets], [4, 4])
            self.assertEqual(s.rockets[1].reference_point, (7, 8, 9))

    def test_capacity_and_fallback_lengths(self):
        for air, fallback, size in ((False, False, 120231), (True, False, 129447),
                                    (False, True, 2215), (True, True, 2983)):
            with self.subTest(air=air, fallback=fallback):
                gun = not (air or fallback)
                players = [fx.entity_row(air=air, slot=i, entity_id=i+1, row_flags=0x37 if gun else 0x17)
                           + (struct.pack("<3f", 1, 0, 0) if gun else b"") for i in range(64)]
                units, rockets, bombs = [], [], []
                if not fallback:
                    units = [fx.entity_row(air=air, slot=i, entity_id=i+65) for i in range(768)]
                    bombs = [fx.ammo_row(slot=i, entity_id=i+1000) for i in range(1024)]
                    rockets = [r + struct.pack("<BI3f", 5, 1, 1, 2, 3) for r in bombs]
                raw = fx.snapshot_payload(air=air, flags=2 if fallback else 1, players=players,
                                          units=units, rockets=rockets, bombs=bombs)
                self.assertEqual(len(fx.frame(fx.SNAP, raw)), size)
                s = p.Decoder(fallback=fallback).feed(p.SNAP, raw)
                self.assertEqual((len(s.players), len(s.units), len(s.rockets), len(s.bombs)),
                                 (64, 0, 0, 0) if fallback else (64, 768, 1024, 1024))
                self.assertEqual(s.players[-1].slot, 63)
                if not fallback:
                    self.assertEqual(s.rockets[-1].target_entity_id, 1)
                    self.assertEqual(s.bombs[-1].slot, 1023)

    def _meta(self):
        return fx.meta_payload([
            (0, 1, 7, ["Pilot One", "veh-1", "exp_tank"]),
            (1, 2, 8, ["", "drone-1", "exp_fighter"]),
            (2, 3, 9, ["R-73"]),
            (3, 4, 10, ["FAB-500"]),
        ])

    def test_v4_ground_rows_are_34_37_and_36_bytes_with_confidence(self):
        decoder = p.Decoder(version=4)
        decoder.feed(p.META, self._meta())
        payload = fx.snapshot_payload(
            version=4,
            seq=11,
            players=[fx.entity_row(4, slot=1, rev=7, observer=3, confidence=0x02)],
            units=[fx.entity_row(4, slot=2, rev=8, observer=1, confidence=0x01)],
            rockets=[fx.ammo_row(4, slot=3, rev=9, observer=2, confidence=0x03) + bytes(1)],
            bombs=[fx.ammo_row(4, slot=4, rev=10, observer=1, confidence=0x00)],
        )
        self.assertEqual(len(payload), 33 + 34 + 34 + 37 + 36)
        snapshot = decoder.feed(p.SNAP, payload, 0)
        self.assertEqual(snapshot.version, 4)
        self.assertFalse(snapshot.air_mode)
        player = snapshot.players[0]
        self.assertEqual(player.player_id, "Pilot One")
        self.assertEqual(player.observer_count, 3)
        self.assertEqual(player.confidence_flags, 0x02)
        self.assertEqual(snapshot.units[0].observer_count, 1)
        self.assertEqual(snapshot.units[0].confidence_flags, 0x01)
        self.assertEqual(snapshot.units[0].vehicle_type, "exp_fighter")
        self.assertEqual(snapshot.rockets[0].id, "R-73")
        self.assertEqual(snapshot.rockets[0].observer_count, 2)
        self.assertEqual(snapshot.rockets[0].confidence_flags, 0x03)
        self.assertEqual(snapshot.bombs[0].id, "FAB-500")
        self.assertEqual(snapshot.bombs[0].confidence_flags, 0x00)

    def test_v4_air_rows_are_46_bytes_and_cover_both_sections(self):
        decoder = p.Decoder(version=4)
        payload = fx.snapshot_payload(
            version=4,
            air=True,
            players=[fx.entity_row(4, air=True, slot=1, rev=7)],
            units=[fx.entity_row(4, air=True, slot=2, rev=8)],
            rockets=[fx.ammo_row(4, slot=3, rev=9) + bytes(1)],
        )
        self.assertEqual(len(payload), 33 + 46 + 46 + 37)
        snapshot = decoder.feed(p.SNAP, payload, 0)
        self.assertTrue(snapshot.air_mode)
        for row in (*snapshot.players, *snapshot.units):
            self.assertEqual(len(row.air_vel), 3)
            self.assertEqual(row.confidence_flags, 0x02)
            self.assertEqual(row.observer_count, 3)

    def test_v4_lz4_is_chosen_by_frame_flags_per_frame(self):
        decoder = p.Decoder(version=4, lz4_enabled=True)
        raw = fx.snapshot_payload(
            version=4,
            seq=1,
            players=[fx.entity_row(4, slot=1, rev=7, confidence=0x01)],
        )
        compressed = fx.lz4_wrap(raw)
        self.assertLess(len(compressed), len(raw))
        first = decoder.feed(p.SNAP, compressed, p.FRAME_FLAG_LZ4)
        self.assertEqual(first.seq, 1)
        self.assertEqual(first.players[0].confidence_flags, 0x01)
        raw2 = fx.snapshot_payload(
            version=4,
            seq=2,
            players=[fx.entity_row(4, slot=1, rev=7, confidence=0x00)],
        )
        second = decoder.feed(p.SNAP, raw2, 0)
        self.assertEqual(second.seq, 2)
        self.assertEqual(second.players[0].confidence_flags, 0x00)

    def test_meta_is_never_compressed_and_row_counts_are_bounded(self):
        decoder = p.Decoder(version=4)
        with self.assertRaises(ValueError):
            decoder.feed(p.META, fx.meta_payload([]), p.FRAME_FLAG_LZ4)
        with self.assertRaises(ValueError):
            decoder.feed(p.SNAP, fx.snapshot_payload(version=4), 0x01)
        with self.assertRaises(ValueError):
            decoder.feed(p.META, b"\x00\x00\x00", 0)
        # 只有 1 条 v4 记录却声明 2 条：长度必须严格一致
        raw = fx.snapshot_payload(version=4, players=[fx.entity_row()])
        bad = bytearray(raw)
        struct.pack_into("<H", bad, 25, 2)
        with self.assertRaises(ValueError):
            decoder.feed(p.SNAP, bytes(bad), 0)

    def test_v4_fallback_players_only(self):
        decoder = p.Decoder(fallback=True, version=4, lz4_enabled=True)
        payload = fx.snapshot_payload(
            version=4,
            flags=0x01 | 0x02,
            players=[fx.entity_row(4, slot=1, rev=7)],
        )
        snap = decoder.feed(p.SNAP, fx.lz4_wrap(payload), p.FRAME_FLAG_LZ4)
        self.assertTrue(snap.fallback)
        self.assertTrue(snap.keyframe)
        self.assertEqual(len(snap.players), 1)
        extra = fx.snapshot_payload(
            version=4,
            flags=0x01 | 0x02,
            players=[fx.entity_row(4, slot=1, rev=7)],
            units=[fx.entity_row(4, slot=2, rev=8)],
        )
        with self.assertRaises(ValueError):
            decoder.feed(p.SNAP, extra, 0)


if __name__ == "__main__":
    unittest.main()
