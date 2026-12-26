"""在不导入 PySide6 的情况下加载 src/ui/dma_mode/net 模块（仅测试用）。"""
from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NET_DIR = ROOT / "src" / "ui" / "dma_mode" / "net"

if "dmanet" not in sys.modules:
    package = types.ModuleType("dmanet")
    package.__path__ = [str(NET_DIR)]
    sys.modules["dmanet"] = package

protocol = importlib.import_module("dmanet.protocol")
config = importlib.import_module("dmanet.config")
session = importlib.import_module("dmanet.session")
