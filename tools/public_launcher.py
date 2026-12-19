"""公开版入口；自检只使用临时数据，不连接游戏。

用途: 带 --self-test 时走离线自检, 否则转交 main.main() 启动终端。
运行方式: build_share 把本文件复制成公开版 launcher.py, 并作为 PyInstaller 入口。
注意: 仓库内没有 share_smoke.py, 带 --self-test 直接运行本文件会 ImportError; 打包时 public_smoke.py 会复制成 share_smoke.py。
"""
import sys

if "--self-test" in sys.argv:
    from share_smoke import run
    raise SystemExit(run())

from main import main
raise SystemExit(main())
