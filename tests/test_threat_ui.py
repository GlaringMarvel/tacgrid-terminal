"""使用临时地图库、隔离偏好和真实 QPainter，禁用外部连接。"""
import json
from dataclasses import replace
from unittest.mock import patch

from test_map_grid import MapWindowCase, UiPrefs
from PySide6.QtCore import QPointF, QRectF, QTimer
from PySide6.QtGui import QColor, QImage, QPainter

from src.ui.dma_mode import ammo_layer, map_layer, player_info, threat_paint
from src.ui.dma_mode.missile_threat import MissileHint
from src.ui.dma_mode.net.session import NetworkStatus, Session
from test_net_session import cfg_for
from v4_samples import replay, snapshots, vector


class ThreatUI(MapWindowCase):
    def setUp(self):
        super().setUp()
        self.show_pair()
        self.win.cfg.identity.my_nick = "一号"
        self.net = self.win.dma_mode.net
        self.latest = self.enterContext(patch.object(self.net, "get_latest_snapshot"))
        self.layer = self.link.layer
        self.ammo = self.layer.ammo
        self.player = self.link.player
        self.win.map_view.viewport().resize(512, 512)
        self.win.ui_prefs.sidebar_collapsed = True
        self.latest.return_value = None

    def tick(self, s):
        self.latest.return_value = s
        n = self.latest.call_count
        self.link.tick()
        self.assertEqual(self.latest.call_count, n + 1)

    def paint(self):
        image = QImage(512, 512, QImage.Format_ARGB32)
        image.fill(0)
        with QPainter(image) as p:
            self.layer.paint(p)
            self.assertEqual(p.opacity(), 1)
        return image

    def test_same_seq_room_and_expiry(self):
        # 用会话实际发布的本地代次驱动目录、图层与跟随。
        session = Session(cfg_for(1), self.net._publish, generation=8)
        first, second = snapshots(10)
        session._accept(first)
        session._report()
        first = self.net.get_state()[1]
        directory = self.link.directory
        self.ammo.opt["missile_warning"]["enabled"] = True
        self.player.opt["follow_enabled"] = True
        self.tick(first)
        self.assertEqual(self.player.me.player_id, "一号")
        self.assertTrue(self.link.follow.matched)
        self.assertTrue(self.ammo.alerts)
        self.assertTrue(self.layer.guns)
        directory.set_mark(2, True)
        epoch = directory.epoch
        self.tick(first)
        self.assertTrue(directory.marks)
        self.assertEqual(epoch, directory.epoch)
        session._accept(second)
        session._report()
        second = self.net.get_state()[1]
        self.tick(second)
        self.assertEqual(directory.epoch, epoch + 1)
        self.assertFalse(directory.marks)
        self.assertEqual([r.name for r in directory.rows], ["三号", "四号"])
        self.assertIs(self.layer.frame, second)
        self.assertIsNone(self.player.me)
        self.assertFalse(self.link.follow.matched)
        self.assertFalse(self.ammo.alerts)
        self.assertFalse(self.layer.guns)
        self.assertTrue(all(a == b for a, b in self.layer.motion.paths.values()))
        with patch("src.ui.dma_mode.player_directory.monotonic", return_value=second.received_time + 2.999):
            self.tick(second)
            self.assertIs(self.layer.frame, second)
        with patch("src.ui.dma_mode.player_directory.monotonic", return_value=second.received_time + 3):
            self.tick(second)
        self.assertTrue(directory.stale)
        self.assertFalse(directory.rows)
        self.assertFalse(self.layer.motion.paths)
        self.assertIsNone(self.layer.frame)
        self.assertTrue(self.link.grid.isVisible())

    def test_missed_keyframe_epoch_and_nickname(self):
        first, second = snapshots(10)
        self.tick(first)
        self.link.directory.set_mark(2, True)
        self.tick(second._replace(keyframe=False, stream_epoch=(1, 2)))
        self.assertFalse(self.link.directory.marks)
        self.assertIsNone(self.player.me)
        self.tick(first._replace(viewer_nick="三号"))
        self.assertIsNone(self.layer.frame)
        self.assertIsNone(self.player.me)

    def test_forced_labels_columns_and_outer_filter(self):
        self.link.entry = replace(self.link.entry, bounds=(-3000, -20000, 40000, 40000))
        frame = snapshots(11)[0]
        me = frame.players[0]._replace(vehicle_type="exp_fighter", air_vel=(0, 0, 0))
        frame = frame._replace(players=(me, frame.players[1]), air_mode=True)
        warning = self.ammo.opt["missile_warning"]
        warning["enabled"] = True
        cfg = self.ammo.opt["rocket"]
        self.ammo.opt["bomb"]["draw"] = False
        cfg["filters"]["distance"]["max_km"] = 1
        cfg["draw"] = False
        self.tick(frame)
        self.assertEqual(self.ammo.assessment.lock_count, 2)
        self.assertEqual([d.row.id for _, d, _ in self.ammo.visible], ["R1", "R2", "R3", "R6", "R8"])
        with patch.object(ammo_layer, "draw_reticle", wraps=ammo_layer.draw_reticle) as marks:
            self.paint()
            colors = [call.args[3].getRgb()[:3] for call in marks.call_args_list]
            self.assertEqual(colors, [h.rgb for h in self.ammo.alerts.values()])
            self.assertIn((255, 207, 24), colors)  # 近区 Q 在橙、黄之间的渐变色
        self.assertEqual(len(self.ammo.labels), 5)
        self.assertTrue(all(len(pics) == 2 for pics in self.ammo.labels.values()))
        self.player.on = True
        self.paint()
        self.assertEqual(len(self.ammo.labels[(("rocket", 4), "hotkey")]), 5)
        cfg["circle"] = dict.fromkeys(cfg["circle"], False)
        self.player.opt["radius_px"] = 4096
        with patch.object(self.player, "circle", return_value=QPointF(250, 250)):
            self.paint()
        self.assertEqual(self.ammo.labels[(("rocket", 4), "circle")], ())
        cfg["draw"] = True
        for k, rule in cfg["filters"].items():
            for name, other in cfg["filters"].items():
                other["on"] = k == name
            self.ammo.rebuild(me)
            self.assertEqual(len(self.ammo.visible), 5)
            self.paint()
            self.assertTrue(self.ammo.labels[(("rocket", 4), "hotkey")])
        for rule in cfg["filters"].values():
            rule["on"] = False
        self.ammo.rebuild(me)
        self.assertEqual(len(self.ammo.alerts), 7)
        self.assertEqual(self.ammo.alerts["rocket", 7].style, "dot")
        with patch.object(ammo_layer, "draw_reticle") as marks:
            self.paint()
            self.assertEqual(marks.call_count, 5)  # 外圈只有点线
        warning["enabled"] = False
        cfg["draw"] = False
        self.ammo.rebuild(me)
        self.assertFalse(self.ammo.visible)
        self.assertFalse(self.ammo.alerts)
        self.assertEqual(self.ammo.assessment.lock_count, 2)

    def test_outside_map_and_withdrawal(self):
        cfg = self.ammo.opt["missile_warning"]
        cfg["enabled"] = True
        self.tick(snapshots(11)[0])
        # 三枚告警弹都在视口右方，边缘提示向右，本人端箭头向左。
        for line, edge in ((True, True), (False, True), (True, False)):
            cfg.update(line_enabled=line, edge_enabled=edge)
            with patch.object(threat_paint, "_triangle", wraps=threat_paint._triangle) as heads:
                self.paint()
                directions = [call.args[2].x() for call in heads.call_args_list]
                self.assertEqual(sum(x > 0 for x in directions), 3 if edge else 0)
                self.assertEqual(sum(x < 0 for x in directions), 3 if line else 0)
        # 屏外火箭弹不画上标，样例中的普通炸弹照常显示。
        self.assertEqual(set(self.ammo.labels), {(("bomb", 12), "default")})
        self.assertEqual(threat_paint.intercept(QRectF(0, 0, 100, 100), QPointF(10, 40), QPointF(200, 40)),
                         QPointF(93, 40))
        for s in snapshots(3):
            self.tick(s)
        self.assertFalse(self.ammo.alerts)
        self.assertFalse(self.layer.guns)
        self.assertIsNone(self.player.me)
        self.assertIsNotNone(self.layer.frame)
        self.tick(None)
        self.assertIsNone(self.layer.frame)

    def test_mixed_mode_switches_and_fallback(self):
        self.link.set_mode(1)
        self.assertFalse(self.link.full)
        cfg = self.ammo.opt["missile_warning"]
        cfg.update(enabled=True, edge_enabled=False, line_enabled=False, arcs_enabled=False)
        self.player.opt["aim_warning"]["enabled"] = True
        self.ammo.opt["rocket"]["draw"] = False
        self.ammo.opt["bomb"]["draw"] = False
        frame = snapshots(1)[0]
        self.tick(frame)
        self.assertNotIn(("p", self.player.me.entity_id), self.layer.tracks.rows)
        self.assertEqual(len(self.ammo.visible), 1)
        with (patch.object(ammo_layer, "missile_line") as line,
              patch.object(ammo_layer, "draw_reticle") as marks,
              patch.object(threat_paint, "aim_line", wraps=threat_paint.aim_line) as aim):
            self.paint()
            line.assert_not_called()
            marks.assert_not_called()
            aim.assert_called_once()
            cfg["line_enabled"] = True
            self.layer.refresh_warnings(self.player)
            self.paint()
            line.assert_called_once()
            # 炮线终点和导弹线的本人端都取数据链本人投影。
            self.assertEqual(aim.call_args.args[2], line.call_args.args[2])
            self.assertEqual(aim.call_args.kwargs["player_radius"], line.call_args.kwargs["player_radius"])
            self.assertEqual(line.call_args.kwargs["source_radius"], 12)
        for frame in (snapshots(6)[0], snapshots(14)[0], None):
            self.tick(frame)
            self.paint()
            self.assertFalse(self.ammo.alerts)
            self.assertIsNone(self.ammo.assessment.lock_count)
            self.assertFalse(self.layer.guns)
            self.assertFalse(self.layer.pulse.isActive())
        self.assertTrue(cfg["enabled"])

    def test_layout2_personal_warning_in_both_modes(self):
        self.win.cfg.identity.my_nick = "Pilot"
        self.player.opt["follow_enabled"] = True
        warning = self.ammo.opt["missile_warning"]
        self.ammo.opt["rocket"]["draw"] = False
        for mode in (0, 1):
            self.link.set_mode(mode)
            frame = replay(vector("M2"), vector("W1"))
            self.tick(frame)
            self.assertEqual(self.player.me.entity_id, 8)
            self.assertEqual(self.ammo.assessment.lock_count, 1)
            self.assertFalse(self.link.follow.matched)  # 样例本人在原点，沿用地图零坐标过滤。
            self.assertFalse(self.ammo.alerts)
            warning["enabled"] = True
            self.layer.refresh_warnings(self.player)
            self.assertEqual(self.ammo.alerts["rocket", 9].level, "confirmed")
            self.paint()
            warning["enabled"] = False
            self.layer.refresh_warnings(self.player)
            self.assertFalse(self.ammo.alerts)
            self.assertFalse(self.ammo.visible)
            self.assertTrue(self.link.grid.isVisible())
            self.tick(None)
            self.assertIsNone(self.ammo.assessment.lock_count)

    def test_player_matrix_migrates_and_reopens_without_reload(self):
        path = self.win.data_root / "ui_state.json"
        old = self.win.ui_prefs.to_dict()
        fields = {"player", "vehicle", "distance", "altitude", "heading", "gun_heading",
                  "invuln", "speed", "closure"}
        groups = ("default", "hotkey", "circle")
        display = {g: dict.fromkeys(fields, False) for g in groups}
        for g in groups:
            display[g]["reload"] = True
        display["hotkey"]["invuln"] = True
        display.update(hotkey_key="F7", follow_zoom=3.5, aim_warning={"enabled": True})
        old["_flags"]["datalink_player_display"] = display
        path.write_text(json.dumps(old), encoding="utf-8")
        loaded = UiPrefs.load(self.win.data_root)
        for g in groups:
            self.assertEqual(set(loaded.datalink_player_display[g]), fields)
            loaded.datalink_player_display[g]["reload"] = True
        self.assertNotIn("reload", json.dumps(loaded.to_dict()))
        self.assertIn("reload", path.read_text(encoding="utf-8"))
        window = self.make_window(self.win.cfg, self.win.root)
        page = window.dma_mode._create_page("dma_func_2")
        self.assertEqual(set(page.checks), {(g, k) for g in groups for k in fields})
        self.assertEqual([k for k, box in page.checks.items() if box.isChecked()], [("hotkey", "invuln")])
        self.assertFalse(player_info.active_fields(page.opt, False, False))
        self.assertFalse(player_info.active_fields(page.opt, True, True))
        page.checks["hotkey", "invuln"].click()
        self.assertFalse(player_info.active_fields(page.opt, True, False))
        self.assertNotIn("reload", path.read_text(encoding="utf-8"))
        page.reset_display()
        reopened = self.make_window(self.win.cfg, self.win.root)
        restored = reopened.dma_mode._create_page("dma_func_2")
        for (g, key), box in restored.checks.items():
            self.assertEqual(box.isChecked(), g != "default" or key in ("player", "distance"))
        self.assertEqual(restored.opt["hotkey_key"], "F7")
        self.assertEqual(restored.opt["follow_zoom"], 3.5)
        self.assertTrue(restored.opt["aim_warning"]["enabled"])
        self.assertNotIn("reload", path.read_text(encoding="utf-8"))

    def test_protection_and_time_are_independent_at_high_dpi(self):
        frame = replay(vector("M1"), vector("D1"))
        self.tick(frame)
        self.assertTrue(self.link.timer.isActive())
        self.assertIsInstance(self.layer.motion.timer, QTimer)
        self.assertIsInstance(self.layer.pulse, QTimer)
        self.assertEqual(self.player.findChildren(QTimer), [])
        for name in ("timer", "bar", "bars"):
            self.assertFalse(hasattr(self.player, name))
        for scale in (1, 2):
            for shield, seconds, enabled in ((1, .5, True), (None, .5, True), (1, None, True), (1, .5, False)):
                with self.subTest(scale=scale, shield=shield, seconds=seconds, enabled=enabled):
                    row = frame.players[0]._replace(protect=shield, super_time=seconds)
                    hits = [(("p", row.entity_id), QPointF(40, 40), row, {"invuln"} if enabled else set())]
                    image = QImage(160*scale, 80*scale, QImage.Format_ARGB32)
                    image.setDevicePixelRatio(scale)
                    image.fill(0)
                    with QPainter(image) as painter:
                        area = QRectF(0, 0, 160, 80)
                        self.player.under(painter, area, hits)
                        self.player.over(painter, area, hits)
                        self.assertFalse(painter.hasClipping())
                    def visible(left, top, right, bottom):
                        return any(image.pixelColor(x, y).alpha()
                                   for x in range(left*scale, right*scale)
                                   for y in range(top*scale, bottom*scale))
                    self.assertEqual(visible(20, 16, 59, 59), enabled and bool(shield))
                    self.assertEqual(visible(60, 16, 160, 59), enabled and bool(seconds))
                    self.assertFalse(visible(20, 60, 59, 65))

    def test_reticle_geometry_and_arrow_gaps(self):
        # 实际绘制一行水平告警，检查两端透明区、线身和箭头方向。
        self.assertIs(ammo_layer.draw_reticle, map_layer.draw_reticle)
        source, me = QPointF(40, 40), QPointF(200, 40)
        area = QRectF(0, 0, 240, 80)
        image = QImage(240, 80, QImage.Format_ARGB32)
        image.fill(0)
        cfg = self.ammo.opt["missile_warning"]
        hint = MissileHint("confirmed", (255, 64, 64), "solid", 500, None)
        with QPainter(image) as p:
            p.setRenderHint(QPainter.Antialiasing)
            map_layer.draw_reticle(p, me, 24)
        self.assertEqual(image.pixelColor(200, 20), QColor("#FFD60A"))
        image.fill(0)
        with QPainter(image) as p:
            p.setRenderHint(QPainter.Antialiasing)
            ammo_layer.draw_reticle(p, source, 24, QColor(*hint.rgb))
            threat_paint.missile_line(p, area, me, source, hint, cfg,
                                      source_radius=threat_paint.reticle_extent(24), player_radius=12)
        for x, y in ((20, 40), (60, 40), (40, 20), (40, 60)):
            self.assertEqual(image.pixelColor(x, y), QColor(*hint.rgb))
        self.assertFalse(any(image.pixelColor(x, 40).alpha() for x in range(64, 69)))
        self.assertGreater(image.pixelColor(70, 40).alpha(), 0)
        self.assertGreater(image.pixelColor(175, 38).alpha(), 0)
        self.assertEqual(image.pixelColor(181, 38).alpha(), 0)
        self.assertGreater(image.pixelColor(181, 40).alpha(), 0)
        self.assertFalse(any(image.pixelColor(x, 40).alpha() for x in range(182, 188)))

        for size, ring, first in ((12, False, 51), (24, False, 57), (24, True, 61), (48, True, 73)):
            with self.subTest(size=size, ring=ring):
                image.fill(0)
                aim = dict(self.player.opt["aim_warning"], ring_enabled=ring)
                with QPainter(image) as p:
                    p.setRenderHint(QPainter.Antialiasing)
                    threat_paint.aim_line(p, source, me, aim, .5, area=area,
                                          icon_size=size, player_radius=12)
                    self.assertEqual(p.opacity(), 1)
                self.assertEqual(image.pixelColor(first - 1, 40).alpha(), 0)
                self.assertGreater(image.pixelColor(first, 40).alpha(), 0)
                self.assertAlmostEqual(image.pixelColor(100, 40).alphaF(), .55, delta=.01)
                self.assertGreater(image.pixelColor(181, 40).alpha(), 0)
                self.assertEqual(image.pixelColor(182, 40).alpha(), 0)

    def test_aim_gap_uses_visible_player_markings(self):
        self.link.set_mode(0)
        frame = snapshots(1)[0]
        me, enemy = frame.players
        # 本人和敌人在屏幕 (128, 256) 与 (384, 256)，炮口向左。
        players = (me._replace(pos=(-1024, 20, 0)), enemy._replace(pos=(1024, 20, 0)))
        cfg = self.player.opt["aim_warning"]
        cfg["enabled"] = True
        self.tick(frame._replace(players=players, units=(), rockets=(), bombs=()))
        self.enterContext(patch.object(self.player, "circle", return_value=None))
        for ring, pointer, mark, radius in (
            (False, False, False, 12), (True, False, False, 16),
            (False, True, False, 20), (True, True, True, 24),
        ):
            with self.subTest(ring=ring, pointer=pointer, mark=mark):
                cfg["ring_enabled"] = ring
                self.player.opt["default"]["gun_heading"] = pointer
                self.link.directory.set_mark(enemy.entity_id, mark)
                image = self.paint()
                edge = 384 - radius
                self.assertGreater(image.pixelColor(edge - 6, 256).alpha(), 0)
                self.assertFalse(any(image.pixelColor(x, 256).alpha() for x in range(edge - 5, edge)))

    def test_short_lines_leave_independent_markers(self):
        self.player.opt["aim_warning"]["enabled"] = True
        self.ammo.opt["missile_warning"]["enabled"] = True
        frame = snapshots(1)[0]
        rocket = frame.rockets[0]._replace(pos=(100, 20, 500))
        self.tick(frame._replace(rockets=(rocket,)))
        with (patch.object(ammo_layer, "draw_reticle", wraps=ammo_layer.draw_reticle) as marks,
              patch.object(threat_paint, "_triangle", wraps=threat_paint._triangle) as heads):
            self.paint()
            heads.assert_not_called()
            marks.assert_called_once()
            self.assertTrue(self.layer.pulse.isActive())

    def test_no_network_poll_or_recalculation_in_paint(self):
        self.ammo.opt["missile_warning"]["enabled"] = True
        self.tick(snapshots(11)[0])
        n = self.latest.call_count
        with patch.object(ammo_layer, "evaluate") as evaluate:
            self.paint()
            self.paint()
            evaluate.assert_not_called()
        self.assertEqual(self.latest.call_count, n)

    def test_gun_pointers_and_pulse_while_editing(self):
        cfg = self.player.opt["aim_warning"]
        cfg["enabled"] = True
        self.player.opt["default"].update(heading=False, gun_heading=True)
        self.tick(snapshots(15)[0])
        with patch.object(threat_paint, "_triangle", wraps=threat_paint._triangle) as triangle:
            self.paint()
            self.assertEqual(sum(len(c.args) == 7 for c in triangle.call_args_list), 5)
        self.assertTrue(self.layer.pulse.isActive())
        self.win.ui_prefs.sidebar_collapsed = False
        page = self.win.dma_mode._create_page("dma_func_2")
        self.win.sidebar_stack.setCurrentWidget(page)
        self.player.sync()
        self.assertFalse(self.player.live)
        with patch.object(threat_paint, "aim_line", wraps=threat_paint.aim_line) as line:
            self.paint()
            self.assertEqual(line.call_count, 4)
        page.aim.fields["ring_enabled"].click()
        self.paint()
        self.assertFalse(self.layer.pulse.isActive())
        self.link.pause()
        self.assertFalse(self.layer.guns)
        self.assertIsNone(self.ammo.frame)

    def test_settings_roundtrip_and_source_preflight(self):
        player = self.win.dma_mode._create_page("dma_func_2")
        ammo = self.win.dma_mode._create_page("dma_func_3")
        network = self.win.dma_mode._create_page("dma_func_4")
        status = NetworkStatus(protocol_version=4, heartbeat_connected=True, heartbeat_lz4=True, data_connected=True)
        with patch.object(self.net, "get_state", return_value=(status, snapshots(1)[0])):
            network.refresh()
            self.assertIn("v4 · 布局 2", network.connection_text.text())
            self.assertIn("HB · LZ4　Data · 无压缩", network.connection_text.text())
        self.tick(snapshots(11)[0])
        before = self.layer.motion.start
        ammo.missile.fields["enabled"].click()
        self.assertEqual(len(self.ammo.alerts), 3)
        ammo.missile.fields["arcs_enabled"].click()
        ammo.missile.group.setCurrentIndex(1)
        self.assertEqual(ammo.missile.fields["red_km"].value(), 1.4)
        ammo.missile.fields["red_km"].setValue(2.5)
        ammo.missile.group.setCurrentIndex(0)
        self.assertEqual(ammo.missile.fields["red_km"].value(), 7)
        player.aim.fields["enabled"].click()
        self.assertEqual(self.layer.motion.start, before)
        self.win._flush_ui_prefs()
        prefs = UiPrefs.load(self.win.data_root)
        self.assertTrue(prefs.datalink_player_display["aim_warning"]["enabled"])
        self.assertEqual(prefs.datalink_ammo_display["missile_warning"]["ground"]["red_km"], 2.5)
        self.assertFalse(ammo_layer.options(prefs.datalink_ammo_display)["missile_warning"]["arcs_enabled"])
        network.source.setCurrentIndex(1)
        network.connect_button.click()
        self.assertIn("net_client.frp.json", network.config_error.text())
        self.assertEqual(self.net.get_network_status().source, "hub")
