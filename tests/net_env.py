"""沿用应用导入路径。dma_mode 的 Qt 控制器按需加载。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.ui.dma_mode.net import config, protocol, session

__all__ = ["config", "protocol", "session"]
