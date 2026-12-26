"""数据链线协议（AGY-WIRE-SPEC.md）的 PC 端解码回归测试。"""
from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path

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


class SnapshotV2Tests(unittest.TestCase):
    def test_v2_ground_rows_keep_legacy_layout_and_no_v3_fields(self):
        meta = fx.meta_payload([
            (0, 1, 7, ["Pilot", "veh-1", "exp_tank"]),
            (2, 1, 9, ["R-73"]),
        ])
        decoder = p.Decoder(version=2)
        self.assertIsNone(decoder.feed(p.META, meta))
        payload = fx.snapshot_payload(
            version=2,
            seq=5,
            flags=0x01,
            players=[fx.entity_row(2, slot=1, rev=7)],
            rockets=[fx.ammo_row(2, slot=1, rev=9)],
        )
        snapshot = decoder.feed(p.SNAP, payload, 0)
        self.assertEqual(snapshot.version, 2)
        self.assertEqual(snapshot.seq, 5)
        player = snapshot.players[0]
        self.assertEqual(player.player_id, "Pilot")
        self.assertEqual(player.vehicle_type, "exp_tank")
        self.assertEqual(player.pos, (10.0, 20.0, 30.0))
        self.assertEqual(player.yaw, 0x1234)
        self.assertIsNone(player.observer_count)
        self.assertIsNone(player.confidence_flags)
        rocket = snapshot.rockets[0]
        self.assertEqual(rocket.id, "R-73")
        self.assertIsNone(rocket.observer_count)
        self.assertIsNone(rocket.confidence_flags)

    def test_v2_air_rows_are_45_and_34_bytes(self):
        decoder = p.Decoder(version=2)
        payload = fx.snapshot_payload(
            version=2,
            air=True,
            players=[fx.entity_row(2, air=True, slot=2, rev=7)],
            bombs=[fx.ammo_row(2, slot=2, rev=9)],
        )
        self.assertEqual(len(payload), 33 + 45 + 34)
        snapshot = decoder.feed(p.SNAP, payload, 0)
        self.assertTrue(snapshot.air_mode)
        self.assertEqual(snapshot.players[0].air_vel, (1.0, 2.0, 3.0))

    def test_old_v2_only_contract_still_rejects_unknown_version(self):
        decoder = p.Decoder(version=2)
        payload = fx.snapshot_payload(version=3, players=[fx.entity_row(3, slot=1)])
        with self.assertRaises(p.ServerError) as ctx:
            decoder.feed(p.SNAP, payload, 0)
        self.assertEqual(ctx.exception.code, 1)


class SnapshotV3Tests(unittest.TestCase):
    def _meta(self):
        return fx.meta_payload([
            (0, 1, 7, ["Pilot One", "veh-1", "exp_tank"]),
            (1, 2, 8, ["", "drone-1", "exp_fighter"]),
            (2, 3, 9, ["R-73"]),
            (3, 4, 10, ["FAB-500"]),
        ])

    def test_v3_ground_rows_are_35_and_36_bytes_with_confidence(self):
        decoder = p.Decoder(version=3)
        decoder.feed(p.META, self._meta())
        payload = fx.snapshot_payload(
            version=3,
            seq=11,
            players=[fx.entity_row(3, slot=1, rev=7, observer=3, confidence=0x02)],
            units=[fx.entity_row(3, slot=2, rev=8, observer=1, confidence=0x01)],
            rockets=[fx.ammo_row(3, slot=3, rev=9, observer=2, confidence=0x03)],
            bombs=[fx.ammo_row(3, slot=4, rev=10, observer=1, confidence=0x00)],
        )
        self.assertEqual(len(payload), 33 + 35 + 35 + 36 + 36)
        snapshot = decoder.feed(p.SNAP, payload, 0)
        self.assertEqual(snapshot.version, 3)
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

    def test_v3_air_rows_are_47_bytes_and_cover_both_sections(self):
        decoder = p.Decoder(version=3)
        payload = fx.snapshot_payload(
            version=3,
            air=True,
            players=[fx.entity_row(3, air=True, slot=1, rev=7)],
            units=[fx.entity_row(3, air=True, slot=2, rev=8)],
            rockets=[fx.ammo_row(3, slot=3, rev=9)],
        )
        self.assertEqual(len(payload), 33 + 47 + 47 + 36)
        snapshot = decoder.feed(p.SNAP, payload, 0)
        self.assertTrue(snapshot.air_mode)
        for row in (*snapshot.players, *snapshot.units):
            self.assertEqual(len(row.air_vel), 3)
            self.assertEqual(row.confidence_flags, 0x02)
            self.assertEqual(row.observer_count, 3)
        with self.assertRaises(p.ServerError) as ctx:
            p.Decoder(version=2).feed(p.SNAP, payload, 0)
        self.assertEqual(ctx.exception.code, 1)

    def test_v3_lz4_is_chosen_by_frame_flags_per_frame(self):
        decoder = p.Decoder(version=3)
        raw = fx.snapshot_payload(
            version=3,
            seq=1,
            players=[fx.entity_row(3, slot=1, rev=7, confidence=0x01)],
        )
        compressed = fx.lz4_wrap(raw)
        self.assertLess(len(compressed), len(raw))
        first = decoder.feed(p.SNAP, compressed, p.FRAME_FLAG_LZ4)
        self.assertEqual(first.seq, 1)
        self.assertEqual(first.players[0].confidence_flags, 0x01)
        raw2 = fx.snapshot_payload(
            version=3,
            seq=2,
            players=[fx.entity_row(3, slot=1, rev=7, confidence=0x00)],
        )
        second = decoder.feed(p.SNAP, raw2, 0)
        self.assertEqual(second.seq, 2)
        self.assertEqual(second.players[0].confidence_flags, 0x00)

    def test_meta_is_never_compressed_and_row_counts_are_bounded(self):
        decoder = p.Decoder(version=3)
        with self.assertRaises(ValueError):
            decoder.feed(p.META, fx.meta_payload([]), p.FRAME_FLAG_LZ4)
        with self.assertRaises(ValueError):
            decoder.feed(p.SNAP, fx.snapshot_payload(version=3), 0x01)
        with self.assertRaises(ValueError):
            decoder.feed(p.META, b"\x00\x00\x00", 0)
        # 只有 1 条 v3 记录却声明 2 条：长度必须严格一致
        raw = fx.snapshot_payload(version=3, players=[fx.entity_row(3)])
        bad = bytearray(raw)
        struct.pack_into("<H", bad, 25, 2)
        with self.assertRaises(ValueError):
            decoder.feed(p.SNAP, bytes(bad), 0)

    def test_v3_fallback_players_only(self):
        decoder = p.Decoder(fallback=True, version=3)
        payload = fx.snapshot_payload(
            version=3,
            flags=0x01 | 0x02,
            players=[fx.entity_row(3, slot=1, rev=7)],
        )
        snap = decoder.feed(p.SNAP, fx.lz4_wrap(payload), p.FRAME_FLAG_LZ4)
        self.assertTrue(snap.fallback)
        self.assertTrue(snap.keyframe)
        self.assertEqual(len(snap.players), 1)
        extra = fx.snapshot_payload(
            version=3,
            flags=0x01 | 0x02,
            players=[fx.entity_row(3, slot=1, rev=7)],
            units=[fx.entity_row(3, slot=2, rev=8)],
        )
        with self.assertRaises(ValueError):
            decoder.feed(p.SNAP, extra, 0)


if __name__ == "__main__":
    unittest.main()
