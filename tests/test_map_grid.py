"""用临时地图库离屏复现 8111 源图刷新，禁用游戏轮询和数据链连接。"""
import json
import os
import unittest
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

if find_spec("PySide6") is None:
    raise unittest.SkipTest("地图离屏测试需要 PySide6")

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from src.agent.mapinfo import MapInfo
from src.agent.uiprefs import UiPrefs
from src.config import Config
from src.ui.dma_mode.controller import NetClient
from src.ui.main_window import MainWindow, Poller


class MapWindowCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, QT_QPA_PLATFORM="offscreen"):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        cfg = Config()
        cfg.combat_overlay.enabled = False
        prefs = UiPrefs.defaults()
        prefs.dma_mode = True
        prefs.dma_side = "ground"
        prefs.chat_translation = False
        prefs.save(root / cfg.data_dir)

        pair = {}
        for name in ("ground", "air"):
            pair[name] = dict(scene=name, x_min=-2048, y_min=-2048, width=4096, height=4096)
            path = root / cfg.data_dir / "maps" / name / "base.png"
            path.parent.mkdir(parents=True)
            image = QImage(512, 512, QImage.Format_RGB32)
            image.fill(0)
            self.assertTrue(image.save(str(path)))
        (root / "dma_map_config.json").write_text(
            json.dumps({"version": 1, "pairs": [pair]}), encoding="utf-8")

        self.win = self.make_window(cfg, root)
        self.win._on_connection(True)
        self.link = self.win.link_map
        self.ground = MapInfo(valid=True, hud_type=1, grid_zero=(-1024, 1024),
                              grid_size=(2048, 2048), grid_steps=(256, 256))
        self.air = replace(self.ground, hud_type=0, grid_steps=(512, 512))

    def make_window(self, cfg, root):
        with patch.object(NetClient, "start"), patch.object(Poller, "start"):
            window = MainWindow(cfg, root)
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        return window

    def show_pair(self):
        for name, info in (("ground", self.ground), ("air", self.air)):
            self.win._on_map_info(info)
            self.win._on_map(self.link.cat.image(name).copy(), name)
        self.assertEqual(self.link.scene, "ground")
        self.assertTrue(self.link.grid.isVisible())

    def refresh_air(self):
        # 新一代地图信息先到，旧图与新信息不匹配时必须隐藏。
        self.win._on_map_info(replace(self.air, map_generation=1))
        self.assertFalse(self.link.grid.isVisible())
        self.win._on_map(self.link.cat.image("air").copy(), "air")


class PairedGridTests(MapWindowCase):
    def test_restores_target_grid_without_reloading_image(self):
        self.show_pair()
        view = self.win.map_view
        with patch.object(view, "load_image", wraps=view.load_image) as load:
            self.refresh_air()
        load.assert_not_called()
        self.assertTrue(self.link.grid.isVisible())
        self.assertEqual(self.link.grid.step, (32, 32))  # 陆战图步长，空战图为 64

    def test_disabled_grid_stays_hidden_and_crop_stays_locked(self):
        self.show_pair()
        self.win.map_view.set_fixed_crop(True)
        self.link.layer.set_option("show_grid", False)
        self.refresh_air()
        self.assertFalse(self.link.grid.isVisible())
        self.assertTrue(self.win.map_view.fixed_crop_active())
        self.assertEqual(self.win.map_view._radio_info, self.ground)

    def test_temporary_bounds_cannot_supply_grid(self):
        self.win._on_map_info(self.air)
        self.win._on_map(self.link.cat.image("air").copy(), "air")
        self.assertEqual(self.link.scene, "ground")
        self.refresh_air()
        self.assertFalse(self.link.grid.isVisible())
