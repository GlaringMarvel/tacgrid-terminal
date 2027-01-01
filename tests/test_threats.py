"""标准交接视图、布局 2 边界和 PC 陆空默认值分开断言。"""
import struct
import unittest

from src.ui.dma_mode import ammo_info, gun_threat, missile_threat, player_info
from src.ui.dma_mode.warning_options import AIR, AIM, aim_options, missile_options
from v4_samples import EXPECTED, replay, sample, snapshots, vector


GROUND_TEST = dict(q_near_m=5, q_cyan_m=10, q_outer_m=15, red_km=3, orange_km=5, yellow_km=7)


class ThreatTests(unittest.TestCase):
    def test_all_standard_views(self):
        for number in (int(k[:2]) for k, v in EXPECTED.items() if "reject" not in v):
            events = (f for f in sample(number)[0]["frames"] if "header" in f)
            for frame, event in zip(snapshots(number), events, strict=True):
                for view in event["suggested_views"]:
                    with self.subTest(number=number, seq=frame.seq, nick=view["nick"]):
                        me, _ = player_info.identify(frame, view["nick"])
                        self.assertEqual(me and me.entity_id, view["me_id"])
                        result = missile_threat.evaluate(frame, me, {"air": AIR, "ground": AIR})
                        self.assertEqual(result.lock_count, view["lock_count"])
                        self.assertEqual(len(result.rockets), len(view["rockets"]))
                        for r in view["rockets"]:
                            h = result.rockets["rocket", r["rocket_id"]]
                            self.assertEqual(h.level, r["level"])
                            self.assertEqual(h.rgb, tuple(r["rgb"]) if r["rgb"] else None)
                            self.assertAlmostEqual(h.d_m, r["d_m"], places=5)
                            self.assertAlmostEqual(h.e_m, r["e_m"], places=5)
                        if me is None:
                            continue  # 即使没有本人，仍可独立显示敌方炮口。
                        guns = gun_threat.evaluate(frame, me, AIM)
                        self.assertEqual(len(guns), len(view["guns"]))
                        for g in view["guns"]:
                            h = guns["p", g["entity_id"]]
                            self.assertEqual(g["horizontal"], h.horizontal)
                            self.assertAlmostEqual(g["rho"], None if h.distance is None else h.distance / 10)
                            self.assertAlmostEqual(g["strength"], h.strength)

    def test_personal_wire_variants(self):
        m2, w1 = vector("M2"), vector("W1")
        cfg = missile_options({"ground": GROUND_TEST})
        released = w1[:109] + b"\x06" + w1[110:]
        q_only = struct.pack("<I", 118) + w1[4:109] + b"\x04" + w1[114:]
        missing = w1[:110] + struct.pack("<I", 99) + w1[114:]
        bad_q = w1[:114] + struct.pack("<f", float("nan")) + w1[118:]
        far_q = w1[:114] + struct.pack("<f", 5000) + w1[118:]
        for wire, level, locks, e in (
                (w1, "confirmed", 1, 5), (released, "released", 0, 5),
                (q_only, "near_q", 0, 5), (missing, "near_q", 0, 5),
                (bad_q, "confirmed", 1, None), (far_q, "confirmed", 1, 5000)):
            with self.subTest(level=level, e=e, size=len(wire)):
                frame = replay(m2, wire)
                me, _ = player_info.identify(frame, "Pilot")
                self.assertEqual(me.vehicle_type, "exp_tank")
                result = missile_threat.evaluate(frame, me, cfg)
                hint = result.rockets["rocket", 9]
                self.assertEqual((result.lock_count, hint.level, hint.d_m, hint.e_m), (locks, level, 3000, e))
                self.assertEqual(hint.rgb, missile_threat.RED)
                self.assertIsNone(missile_threat.evaluate(frame, me._replace(), cfg).lock_count)

    def test_vehicle_boundaries_in_ground_match(self):
        frame = replay(vector("M2"), vector("W1"))
        cfg = missile_options({"ground": GROUND_TEST})
        ground = ("exp_tank", "exp_heavy_tank", "exp_tank_destroyer", "exp_SPAA")
        air = ("exp_fighter", "exp_assault", "exp_bomber", "exp_helicopter")
        for vehicles, near, cyan, outer, red, orange, yellow in (
                (ground, 5, 10, 15, 3000, 5000, 7000),
                (air, 500, 750, 1000, 7000, 20000, 25000)):
            for vehicle in vehicles:
                me = frame.players[0]._replace(vehicle_type=vehicle)
                for d, e, level, rgb in (
                        (red, near, "near_q", missile_threat.RED),
                        (orange, near, "near_q", missile_threat.ORANGE),
                        (yellow, near, "near_q", missile_threat.YELLOW),
                        (red, cyan, "outer_q", missile_threat.CYAN),
                        (red, outer, "outer_q", missile_threat.BLUE),
                        (red, outer + 0.01, "none", None)):
                    with self.subTest(vehicle=vehicle, d=d, e=e):
                        rocket = frame.rockets[0]._replace(
                            tracking_flags=4, target_entity_id=None, pos=(0, d, 0), reference_point=(0, e, 0))
                        current = frame._replace(players=(me,), rockets=(rocket,))
                        result = missile_threat.evaluate(current, me, cfg)
                        h = result.rockets["rocket", 9]
                        self.assertEqual((result.lock_count, h.level, h.rgb), (0, level, rgb))

        cfg["air"]["q_outer_m"] = 2000
        for vehicle in (None, "", "unknown", "exp_helicopter"):
            me = frame.players[0]._replace(vehicle_type=vehicle)
            rocket = frame.rockets[0]._replace(tracking_flags=4, target_entity_id=None, reference_point=(1500, 0, 0))
            current = frame._replace(players=(me,), rockets=(rocket,))
            result = missile_threat.evaluate(current, me, cfg)
            self.assertEqual(result.rockets["rocket", 9].level, "outer_q" if vehicle == "exp_helicopter" else "none")

    def test_vehicle_not_wire_layout_selects_profile(self):
        frame = snapshots(11)[0]
        options = missile_options({})
        for vehicle in ("exp_tank", "exp_SPAA", "exp_fighter", "exp_helicopter", None):
            me = frame.players[0]._replace(vehicle_type=vehicle)
            f = frame._replace(players=(me, *frame.players[1:]))
            result = missile_threat.evaluate(f, me, options)
            self.assertEqual(result.lock_count, 2)
            self.assertFalse(f.air_mode)
            forced = [eid for (_, eid), hint in result.rockets.items() if hint.force_icon]
            if vehicle in ("exp_tank", "exp_SPAA"):
                self.assertEqual(forced, [4, 5, 11])
                self.assertEqual(result.rockets["rocket", 5].rgb, missile_threat.ORANGE)
            else:
                self.assertEqual(forced, [4, 5, 6, 9, 11])
                self.assertEqual([h.style for h in result.rockets.values()],
                                 [None, "solid", "solid", "dash", "dot", "dot", "dash", None, "solid"])

    def test_withdrawal_and_identity(self):
        cfg = missile_options({})
        frames = snapshots(3)
        results = [missile_threat.evaluate(f, player_info.identify(f, "一号")[0], cfg) for f in frames]
        self.assertEqual([r.lock_count for r in results], [1, 0, 0, None])
        self.assertIn(("near_q", "solid"), [(h.level, h.style) for h in results[1].rockets.values()])
        self.assertFalse(any(h.force_icon for h in results[2].rockets.values()))
        f = frames[0]
        me = f.players[0]
        for invalid in (me._replace(entity_id=0), me._replace(state=1), me._replace(pos=(0, float("nan"), 0))):
            new = f._replace(players=(invalid,))
            self.assertIsNone(missile_threat.evaluate(new, invalid, cfg).lock_count)
        self.assertIsNone(missile_threat.evaluate(f._replace(ambiguous_entity_ids={me.entity_id}), me, cfg).lock_count)
        self.assertIsNone(player_info.identify(f._replace(players=(me, me)), "一号")[0])

    def test_distance_boundaries(self):
        f = snapshots(11)[0]
        me = f.players[0]._replace(pos=(0, 0, 0))
        row = f.rockets[0]._replace(tracking_flags=4)

        def hint(d, e=500):
            return missile_threat.classify(row._replace(pos=(0, d, 0), reference_point=(0, e, 0)), me, AIR)

        for d, rgb in ((6999, (255, 64, 64)), (7000, (255, 64, 64)),
                       (20000, (255, 158, 48)), (22500, (255, 207, 24)), (25000, (255, 255, 0))):
            h = hint(d)
            self.assertEqual(h.rgb, rgb)
            self.assertTrue(h.force_icon)
        self.assertEqual(hint(20000).style, "solid")
        self.assertEqual(hint(20000.001).style, "dash")
        self.assertEqual(hint(100, 500.001).style, "dot")
        self.assertEqual(hint(100, 750).rgb, missile_threat.CYAN)
        self.assertEqual(hint(100, 1000).rgb, missile_threat.BLUE)
        self.assertIsNone(hint(100, 1000.001).style)

    def test_gun_geometry_and_independent_heading(self):
        frame = snapshots(15)[0]
        me = frame.players[0]
        hints = gun_threat.evaluate(frame, me, AIM)
        self.assertEqual([h.strength for h in hints.values()], [1, 1, .5, 0, 0, 1])
        self.assertEqual(gun_threat.opacity(AIM, .5), .55)
        self.assertFalse(hints["p", 7].horizontal)
        self.assertTrue(all(h.strength == 0 for h in gun_threat.evaluate(frame, None, AIM).values()))
        self.assertFalse(gun_threat.evaluate(frame._replace(air_mode=True), me, AIM))
        enemy = frame.players[1]
        self.assertEqual(gun_threat.assess(enemy._replace(pos=me.pos), me, AIM).strength, 0)
        self.assertIsNone(gun_threat.assess(enemy._replace(gun_direction=(0, 0, 0)), me, AIM))
        vertical = enemy._replace(gun_direction=(0, -1, 1e-7))
        self.assertFalse(gun_threat.assess(vertical, me, AIM).horizontal)
        for dy, strength in [(20, 1), (35, .5), (50, 0)]:
            row = frame.players[1]._replace(pos=(200, 20 + dy, 300))
            self.assertEqual(gun_threat.assess(row, me, AIM).strength, strength)

    def test_settings_survive_and_ignore_bad_ranges(self):
        defaults = missile_options({})
        self.assertEqual(defaults["ground"], dict(q_near_m=100, q_cyan_m=150, q_outer_m=200,
                                                  red_km=1.4, orange_km=4, yellow_km=5))
        self.assertEqual(defaults["air"], dict(q_near_m=500, q_cyan_m=750, q_outer_m=1000,
                                               red_km=7, orange_km=20, yellow_km=25))
        cfg = ammo_info.options({"rocket": {"draw": False}, "missile_warning": {
            "air": {"red_km": 3}, "ground": {"q_outer_m": 99}, "line_px": float("nan")}})
        warn = cfg["missile_warning"]
        self.assertFalse(cfg["rocket"]["draw"])
        self.assertEqual(warn["ground"]["q_outer_m"], 200)
        self.assertEqual(warn["ground"]["red_km"], 1.4)
        self.assertEqual(warn["air"]["red_km"], 3)
        self.assertEqual(warn["line_px"], 1.5)
        self.assertEqual(aim_options({"start_m": 1, "min_opacity_pct": 99}), AIM)
        opt = player_info.options({"default": {"heading": True}})
        self.assertTrue(opt["default"]["heading"])
        self.assertFalse(opt["default"]["gun_heading"])
        self.assertTrue(opt["circle"]["gun_heading"])
        self.assertFalse(opt["aim_warning"]["enabled"])
