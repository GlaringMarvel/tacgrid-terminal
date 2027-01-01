"""数据链模式功能设置页。

职责: 第四个功能页（网络状态）显示网络状态和重连入口，其余页面预留。
输入输出: 从 NetClient 获取最新状态与快照。
注意: 界面线程只读取已发布的数据，不直接操作网络连接。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ...i18n import tr
from .net.protocol import SNAP_LAYOUT


# 网络状态页对应的 DMA_TABS key：与 nav_buttons.DMA_TABS 第 4 项保持一致。
# 调整按钮顺序/增删时，只需同步这里与 DMA_TABS（controller 按 DMA_TABS 建按钮）。
NETWORK_PAGE_KEY = "dma_func_4"


class DmaPage(QScrollArea):
    """数据链模式的一页“功能设置”界面（整页可滚动）。

    第四个功能页（key == NETWORK_PAGE_KEY 且传入了 client）显示后端网络状态：
    运行状态/心跳/延迟/数据来源/服务器、接收频率与快照计数，以及重连按钮；
    其余页面保持原有占位内容。

    注意:
        * 页面只读 NetClient 已发布的状态，不在界面线程碰 TCP/Session；
        * 状态文字用 500ms 的 QTimer 刷新，且只在页面可见时运行，
          网络线程本身与页面显隐无关（关掉页面照常收数据）。
    """

    connection_changed = Signal()

    def __init__(
        self,
        key: str,
        title: str,
        parent=None,
        *,
        client=None,
    ):
        """按 key 决定这是不是网络状态页；client 为 None 时退化为纯占位页。"""

        super().__init__(parent)

        self.key = key                    # 对应 DMA_TABS 里的 key，controller 用它做缓存键
        self.title = title                # 页标题（与按钮名称一致）
        self.client = client

        self._timer = None                # 只有网络状态页才创建定时器
        self._is_network_page = (
            key == NETWORK_PAGE_KEY and client is not None
        )

        self.setWidgetResizable(True)

        body = QWidget()
        self.setWidget(body)

        layout = QVBoxLayout(body)

        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(12)

        # 页标题：复用全局 QSS 的 pageTitle 样式；网络状态页直接显示按钮名（“网络状态”）
        page_title = title

        title_label = QLabel(page_title)
        title_label.setProperty("pageTitle", True)

        layout.addWidget(title_label)

        self._build_body(layout)

        layout.addStretch(1)

    def _build_body(self, layout: QVBoxLayout) -> None:
        """页内具体设置项的构建入口：网络页走 _build_network_page，其余保持占位。"""

        if self._is_network_page:

            self._build_network_page(layout)
            return

        # 功能二/三：沿用原来的占位内容，等确定用途后再替换
        hint = QLabel(
            "数据链模式 · 功能设置界面待定。\n"
            "后续在 src/ui/dma_mode/pages.py 中补充具体设置项。"
        )

        hint.setWordWrap(True)
        hint.setProperty("muted", True)

        layout.addWidget(hint)

        placeholder = QGroupBox("预留设置")
        placeholder_layout = QVBoxLayout(placeholder)

        placeholder_hint = QLabel("（暂无设置项）")
        placeholder_hint.setProperty("muted", True)

        placeholder_layout.addWidget(placeholder_hint)
        layout.addWidget(placeholder)

    # ---- 网络状态页面 ----

    def _build_network_page(
        self,
        layout: QVBoxLayout,
    ) -> None:
        """网络状态页：连接状态 + 数据接收两块只读文本，外加“重新读取配置并连接”按钮。"""

        selector = QGroupBox(tr("连接来源"))
        controls = QVBoxLayout(selector)
        self.source = QComboBox()
        self.source.addItem("Hub", "hub")
        self.source.addItem(tr("FRP 直连"), "frp")
        self.source.setCurrentIndex(self.source.findData(self.client.get_network_status().source))
        controls.addWidget(self.source)
        self.connect_button = QPushButton(tr("切换并连接"))
        self.connect_button.clicked.connect(lambda: self._connect(self.source.currentData()))
        controls.addWidget(self.connect_button)
        self.config_error = QLabel()
        self.config_error.setWordWrap(True)
        self.config_error.setTextFormat(Qt.PlainText)
        self.config_error.hide()
        controls.addWidget(self.config_error)
        layout.addWidget(selector)

        connection_box = QGroupBox("连接状态")
        connection_layout = QVBoxLayout(connection_box)

        # PlainText：状态里的错误文案可能含尖括号等字符，避免被当成富文本解析
        self.connection_text = QLabel()
        self.connection_text.setWordWrap(True)
        self.connection_text.setTextFormat(Qt.PlainText)

        connection_layout.addWidget(self.connection_text)
        layout.addWidget(connection_box)

        snapshot_box = QGroupBox("数据接收")
        snapshot_layout = QVBoxLayout(snapshot_box)

        self.snapshot_text = QLabel()
        self.snapshot_text.setWordWrap(True)
        self.snapshot_text.setTextFormat(Qt.PlainText)

        snapshot_layout.addWidget(self.snapshot_text)
        layout.addWidget(snapshot_box)

        self.error_text = QLabel()

        self.error_text.setWordWrap(True)
        self.error_text.setTextFormat(Qt.PlainText)
        self.error_text.setProperty("muted", True)

        layout.addWidget(self.error_text)

        # 重连保持实际来源，未提交的下拉选择不生效。
        self.reconnect_button = QPushButton(
            "重新读取配置并连接"
        )

        self.reconnect_button.clicked.connect(
            lambda: self._connect(None)
        )

        layout.addWidget(self.reconnect_button)

        config_hint = QLabel(tr("每次启动默认选择 Hub。两份配置独立，断线不会自动切换。")
                             + "\nHub · net_client.json\nFRP · net_client.frp.json")

        config_hint.setWordWrap(True)
        config_hint.setProperty("muted", True)

        layout.addWidget(config_hint)

        # 网络线程持续工作，只有状态页面可见时才刷新文字。
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)

    def _connect(self, source):
        error = self.client.reconnect() if source is None else self.client.switch_source(source)
        self.config_error.setVisible(bool(error))
        if error:
            name = source or self.client.get_network_status().source
            self.config_error.setText(f"{name.upper()} · {tr(error)}")
        else:
            self.connection_changed.emit()
        self.refresh()

    def refresh(self) -> None:
        """把 NetClient 的最新状态刷到文字上；由 controller 切页和 500ms 定时器调用。"""

        if not self._is_network_page:
            return

        status, snapshot = self.client.get_state()

        heartbeat = (
            "已连接"
            if status.heartbeat_connected
            else "未连接"
        )

        server_id = (
            str(status.current_server_id)
            if status.current_server_id is not None
            else "—"
        )

        ping = (
            f"{status.heartbeat_ping:.1f} ms"
            if status.heartbeat_ping is not None
            else "—"
        )

        age = (
            f"{status.last_snapshot_age:.2f} 秒"
            if status.last_snapshot_age is not None
            else "—"
        )

        # 数据来源三态：正式流 / 降级流 / 还没收到数据
        if status.data_connected:
            source = "正式数据流"

        elif status.fallback_active:
            source = "降级数据流"

        else:
            source = "等待数据"

        protocol = (
            tr("v{0} · 布局 {1}", status.protocol_version, SNAP_LAYOUT)
            if status.protocol_version
            else "—"
        )
        actual = tr("FRP 直连") if status.source == "frp" else "Hub"
        hb = ("LZ4" if status.heartbeat_lz4 else tr("无压缩")) if status.heartbeat_connected else "—"
        data = ("LZ4" if status.data_lz4 else tr("无压缩")) if status.data_connected else "—"
        if snapshot is None:
            capability = tr("等待有效快照")
        elif snapshot.version != 4 or snapshot.fallback:
            capability = tr("当前数据流不提供 v4 告警")
        else:
            capability = tr("导弹关系与参考点") if snapshot.air_mode else tr("导弹关系、参考点与炮口方向")

        self.connection_text.setText(
            "\n".join([
                tr("连接来源　{0}", actual),
                f"运行状态　{tr(status.status_text)}",
                f"心跳连接　{heartbeat}",
                f"心跳延迟　{ping}",
                f"数据来源　{source}",
                f"下行协议　{protocol}",
                f"HB · {hb}　Data · {data}",
                tr("协议能力　{0}", capability),
                tr("数据节点　{0}", server_id),
                f"服务器数量　{len(status.servers)}",
            ])
        )

        lines = [
            f"更新频率　{status.data_rate:.1f} Hz",
            f"接收速度　{status.bytes_per_second / 1024:.1f} KB/s",
            f"数据距今　{age}",
        ]

        if snapshot is not None:

            lines.extend([
                f"快照序号　{snapshot.seq}",
                f"快照版本　v{snapshot.version}",
                f"后端模式　{snapshot.mode}",
                f"模式版本　{snapshot.mode_version}",
                f"扩展记录　{'开启' if snapshot.air_mode else '关闭'}",
                "",
                f"玩家数量　{len(snapshot.players)}",
                f"单位数量　{len(snapshot.units)}",
                f"第三段数量　{len(snapshot.rockets)}",
                f"第四段数量　{len(snapshot.bombs)}",
            ])
            if snapshot.version == 4 and not snapshot.fallback:
                if not any(r.tracking_flags for r in snapshot.rockets):
                    lines.append(tr("本帧未收到导弹关系或参考点"))
                if not snapshot.air_mode and not any(r.gun_direction for r in snapshot.players):
                    lines.append(tr("本帧未收到有效炮口方向"))

        else:
            # 注意: 快照为 None 与“合法空快照（四段都是 ()）”是两回事，这里分开显示
            lines.append("")
            lines.append("当前没有有效快照")

        self.snapshot_text.setText("\n".join(lines))

        self.error_text.setVisible(bool(status.last_error))

        if status.last_error:
            self.error_text.setText(
                f"最近错误　{tr(status.last_error)}"
            )

    # ---- 页面生命周期 ----
    # 只在页面可见时刷新文字；页面隐藏后停表，网络线程不受影响。

    def showEvent(self, event):

        super().showEvent(event)

        if self._timer is not None:
            self.refresh()
            self._timer.start()

    def hideEvent(self, event):

        if self._timer is not None:
            self._timer.stop()

        super().hideEvent(event)
