"""数据链特殊模式：主窗口顶部“数据链”开关 + 其下四个功能设置入口（后加功能）。

目录结构:
    controller.py   DmaModeController —— 开关状态 / 按钮行显隐 / 页面路由 / 持久化
    mode_switch.py  DmaSwitch —— 轨道式开关自绘控件（替换原“点赞与反馈”按钮）
    nav_buttons.py  DMA_TABS 配置表 + DmaNavButton 图标按钮（占位数字 1/2/3）
    pages.py        DmaPage —— 四个“功能设置”页（1/2/3 占位；4=网络状态页）
    net/            后端通信模块（2026-12-14 后加，5 文件）：
                    config / protocol / session / client + `__init__`；
                    独立后台线程（asyncio），统一对外入口是 NetClient

接线方式（全部在 main_window.py 内，且都带“[后加]”注释）:
    _build_ui:              self.dma_mode = DmaModeController(self)
                            identity_row.addWidget(self.dma_mode.switch)
                            self.dma_mode.mount(right_layout)
    _sync_window_layout:    self.dma_mode.sync_layout(portrait)

维护提示:
    * 改四个按钮的名称/图标: 见 nav_buttons.py 顶部说明。
    * 改数据链开关的外观(尺寸/颜色/圆点): 见 mode_switch.py 顶部说明。
    * 改后端通信（协议/连接/重连）: 见 net/ 下各文件顶部说明；
      网络配置在程序根目录的 net_client.json 和 net_client.frp.json，客户端标识在 data/net_client.id。
      网络接收独立于数据链开关：开关只管界面显隐，关掉后数据仍在收。
      以后要画图时只取 snapshot = self.dma_mode.net.get_latest_snapshot()，
      不要直接碰 Session/Decoder/TCP。
    * 开关状态保存在 data/ui_state.json 的 _flags.dma_mode 字段，
      读写逻辑在 src/agent/uiprefs.py（后加字段，带“[后加]”注释）；
      首次运行没有该字段时按“关闭（普通模式）”处理。
    * 原“点赞与反馈”按钮及其弹窗实现已在 main_window.py 中整段注释保留，
      恢复方法见该段注释；本目录不依赖原功能。
"""
__all__ = ["DmaModeController"]


def __getattr__(name):
    # 独立使用协议和告警计算时不加载 Qt。
    if name == "DmaModeController":
        from .controller import DmaModeController
        return DmaModeController
    raise AttributeError(name)
