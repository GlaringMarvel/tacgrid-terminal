"""数据链模式控制器：开关状态、扩展按钮行、四个功能设置页的创建与路由。

职责:
    1) 持有“数据链”开关（替换原“点赞与反馈”按钮）：打开时在侧栏设置按钮行下面显示一排
       扩展按钮，关闭时隐藏整行并清理选中态；
    2) 按 nav_buttons.DMA_TABS 懒创建四个“功能设置页”，点击扩展按钮切到对应页，
       复用主窗口现有的“当前战况/返回”按钮回到战况页；
    3) 开关状态持久化到 data/ui_state.json 的 UiPrefs.dma_mode（首次默认关闭）；
    4) 持有网络接收模块 NetClient（独立后台线程），供第四个“网络状态”页读取后端状态。
输入输出:
    构造入参 MainWindow；mount(layout) 把按钮行挂进右侧栏；sync_layout(portrait) 由
    MainWindow._sync_window_layout 调用，同步横/竖屏下的按钮高度；无返回值。
被谁调用:
    src/ui/main_window.py 的 _build_ui() 与 _sync_window_layout() 各调用一次
    （这些接线点都带“[后加]”注释）；其余界面不引用本控制器。
注意:
    * 本类会读写 MainWindow 的私有成员（_sidebar_page / sidebar_stack / sidebar_buttons /
      sidebar_back / _refresh_context / _sync_workspace_panels / _back_to_workspace），
      目的是复用现有侧栏路由，不另起一套页面系统；改动 MainWindow 侧栏结构时需回来检查这里。
    * 扩展按钮行是右侧栏里“导航行”和“sidebar_stack”之间的兄弟控件，与可折叠面板
      （战场事件/威胁告警/标点方案/载具识别）不在同一布局层：显示/隐藏只改变滚动区可用高度，
      不会覆盖、重排或改绑那些面板。
    * 本模块不新增 Qt 定时器，但会创建并启动一个后台网络线程（见 src/ui/dma_mode/net/，
      守护线程 + asyncio）：它的生命周期独立于数据链开关——开关只控制界面显隐，
      网络接收在程序启动后一直进行，退出时由 QApplication.aboutToQuit 统一停止。
    * 开关状态变化只做一次 setVisible + 一次偏好写盘。
    * 本功能只做中文界面，文案直接写中文，不走 i18n.tr()。
"""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QApplication, QHBoxLayout, QWidget

from .mode_switch import DmaSwitch
from .nav_buttons import DMA_TABS, DmaNavButton
from .pages import DmaPage
from .map_page import MapPage
from .net import NetClient

# 扩展页面在 MainWindow._sidebar_page 里的前缀：
# 加前缀是为了避免与现有页面 key（live/library/phone/panels/map/vehicle）撞名。
DMA_PAGE_PREFIX = "dma:"


class DmaModeController:
    """数据链模式总控：开关 + 按钮行 + 页面缓存 + 侧栏路由复用。"""

    def __init__(self, win):
        """只建开关控件与网络客户端；按钮行与页面等 mount()/首次点击时再建，保持启动开销最小。"""
        self.win = win
        self.enabled = False                 # 当前是否处于数据链模式（默认关闭=普通模式）
        self.switch = DmaSwitch()            # 放在原“点赞与反馈”按钮位置
        self.switch.toggled.connect(self._on_switch_toggled)
        self._row = None                     # 扩展按钮行容器（mount() 后才有值）
        self._buttons = {}                   # key -> DmaNavButton，顺序与 DMA_TABS 一致
        self._pages = {}                     # key -> DmaPage，首次点击时懒创建并缓存
        self._stack_hooked = False           # sidebar_stack.currentChanged 是否已接（首次建页时接）

        # 网络接收独立于数据链界面开关（开关只管界面显隐，关闭后仍在收数据）。
        # 网络线程在控制器构造时启动、由 QApplication.aboutToQuit 统一停止；
        # 不要在 _apply_enabled()/_on_switch_toggled() 里启动、停止或重连它。
        self.net = NetClient(
            root=self.win.root,
            data_root=self.win.data_root,
            # 上报当前游戏昵称，供 Hub 按玩家匹配房间并计算绝对阵营视角
            nick_provider=lambda: self.win.cfg.identity.my_nick,
        )

        QApplication.instance().aboutToQuit.connect(
            self.net.stop
        )

        self.net.start()

    # ================================================================ 装配
    def mount(self, layout) -> None:
        """在右侧栏“设置按钮行”下面挂一排扩展按钮，并回填上次保存的开关状态。

        调用点: MainWindow._build_ui() 里 right_layout.addLayout(navigation) 之后、
        workspace_tabs / sidebar_stack 之前（保证按钮行的显示位置符合需求）。
        """
        row = QWidget()
        row.setObjectName("dmaModeRow")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(5)             # 与导航按钮行相同的间距
        for tab in DMA_TABS:
            # lambda 用 key=... 固定当前循环变量，否则所有回调都会指向最后一个按钮
            button = DmaNavButton(tab["symbol"], tab["label"], tab["tooltip"])
            button.clicked.connect(lambda _checked=False, key=tab["key"]: self._on_button_clicked(key))
            row_layout.addWidget(button, 1)
            self._buttons[tab["key"]] = button
        row.setVisible(False)                # 普通模式：整行不出现（布局高度自动回收）
        layout.addWidget(row)
        self._row = row

        # 点原有导航/返回按钮时清掉扩展按钮的选中态（扩展按钮的互斥由本控制器手动管理）
        for button in (*self.win.sidebar_buttons.values(), self.win.sidebar_back):
            button.clicked.connect(self._clear_selection)
        # 注意: sidebar_stack 在 MainWindow._build_ui 里比本行更晚创建，不能在 mount() 里直接连接
        # 它的 currentChanged；改成首次创建扩展页时再连（见 _create_page），避免构造期 AttributeError。

        # 启动回填：只把界面展开到保存的状态，不写盘（与 _apply_ui_prefs 的
        # “回填过程不许反向保存”原则保持一致；存储字段见 src/agent/uiprefs.py）。
        if bool(self.win.ui_prefs.dma_mode):
            self._apply_enabled(True, persist=False)
        else:
            self._sync_switch(False)

    @property
    def row(self) -> QWidget | None:
        """按钮行容器（mount() 之前为 None）。"""
        return self._row

    @property
    def buttons(self) -> tuple:
        """扩展按钮元组，供 MainWindow._sync_window_layout 同步竖屏高度。"""
        return tuple(self._buttons.values())

    # ================================================================ 开关
    def _on_switch_toggled(self, on: bool) -> None:
        """用户点击开关（含键盘空格）时触发：显隐按钮行并落盘。"""
        self._apply_enabled(bool(on), persist=True)

    def _apply_enabled(self, on: bool, *, persist: bool) -> None:
        """统一处理开关开/关的界面效果；persist=False 只用于启动回填。"""
        on = bool(on)
        self.enabled = on
        self._sync_switch(on)
        if self._row is not None:
            self._row.setVisible(on)
        if not on:
            # 关闭时清掉选中态；若正停在被隐藏入口的页面上，先退回战况，避免“入口消失人还留在里面”
            self._clear_selection()
            if self._dma_page_visible():
                self.win._back_to_workspace()
        if persist:
            # [后加] 数据链开关状态跟随项目现有界面偏好保存（data/ui_state.json），
            # 与其它开关一样由 MainWindow._save_ui_prefs() 统一原子写盘。
            self.win.ui_prefs.dma_mode = on
            self.win._save_ui_prefs()

    def _sync_switch(self, on: bool) -> None:
        """程序化改开关时屏蔽信号，避免 toggled 递归回本模（也避免重复落盘）。"""
        with QSignalBlocker(self.switch):
            self.switch.setChecked(bool(on))

    # ================================================================ 页面路由
    def _on_button_clicked(self, key: str) -> None:
        """点击扩展按钮：切到对应功能设置页；再点一次当前按钮则返回战况。

        “再点一次返回”与现有“面板设置”等按钮的交互保持一致（_toggle_sidebar 也是这样）。
        """
        if not self.enabled:
            return
        page = self._pages.get(key)
        if page is not None and self.win.sidebar_stack.currentWidget() is page:
            self.win._back_to_workspace()
            return
        if page is None:
            page = self._create_page(key)
        page.refresh()                       # 与 SidebarSettings 一样：每次进入都刷新一遍
        self.win.sidebar_stack.setCurrentWidget(page)
        # 记成 MainWindow 的当前页（带前缀）：_refresh_context 会据此把返回按钮
        # 显示成“返回战况”并启用，_sync_workspace_panels 会据此隐藏竖屏面板页签。
        self.win._sidebar_page = DMA_PAGE_PREFIX + key
        for button in self.win.sidebar_buttons.values():
            button.setChecked(False)
        for button_key, button in self._buttons.items():
            button.setChecked(button_key == key)
        self.win._sync_workspace_panels()
        self.win._refresh_context()

    def _create_page(self, key: str) -> QWidget:
        """首次进入某功能时才创建页面（懒创建，与 _show_sidebar 的现有模式一致）。"""
        # 程序性切页（地图库/离线规划/自检脚本等）也会改 sidebar_stack，首次建页时接上兜底信号
        if not self._stack_hooked:
            self.win.sidebar_stack.currentChanged.connect(self._on_stack_page_changed)
            self._stack_hooked = True
        tab = next((item for item in DMA_TABS if item["key"] == key), None)
        title = tab["label"] if tab is not None else key
        if key == "dma_func_1":

            page = MapPage(
                self.win.link_map
            )

        elif key == "dma_func_2":

            from .player_page import PlayerPage

            page = PlayerPage(
                self.win.link_map
            )

        elif key == "dma_func_3":

            from .ammo_page import AmmoPage

            page = AmmoPage(
                self.win.link_map
            )

        else:

            page = DmaPage(
                key,
                title,
                client=self.net,
            )
            page.connection_changed.connect(self.win.link_map.tick)
        self.win.sidebar_stack.addWidget(page)
        self._pages[key] = page
        return page

    def _on_stack_page_changed(self, _index: int) -> None:
        """sidebar_stack 当前页变化时兜底：离开扩展页就清掉扩展按钮选中态。"""
        if self._dma_page_visible():
            return
        self._clear_selection()

    def _dma_page_visible(self) -> bool:
        """当前显示的是否为本控制器创建的扩展页。"""
        return self.win.sidebar_stack.currentWidget() in self._pages.values()

    def _clear_selection(self, *_args) -> None:
        """取消四个扩展按钮的选中态（信号槽允许忽略额外参数）。"""
        for button in self._buttons.values():
            button.setChecked(False)

    # ================================================================ 布局同步
    def sync_layout(self, portrait: bool) -> None:
        """竖屏时扩展按钮跟原导航按钮一样压到 32 高，横屏恢复 40。

        调用点: MainWindow._sync_window_layout()（该处已有“[后加]”注释）。
        """
        height = 32 if portrait else 40
        for button in self._buttons.values():
            button.setFixedHeight(height)
