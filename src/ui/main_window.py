"""主窗口：地图与工作区布局，启动及停止后台轮询。

职责: UI 编排中枢 —— 持有 cfg(Config) / ui_prefs(UiPrefs) / map_view(MapView), 把 Poller
  与后台线程送来的数据分发给右侧各面板、地图与告警引擎; 侧边栏设置页构造后反向调用本类
  的 setter, 落盘并刷新界面。
输入输出: 构造入参 cfg 与 root; 数据来自 Poller 信号与用户操作; 写盘集中在 ui_state、
  方案库(markers_store)、地图库与诊断日志, 对游戏本身只读。
被谁调用: main.py 构造并 show, 并把 phone_mirror.stop 接到 aboutToQuit;
  ui/sidebar_settings.py 与本类面板调各 setter; 退出统一走 closeEvent 收尾。
注意: 所有槽都在 Qt 主线程执行(跨线程信号由 Qt 排队); __init__ 内初始化有先后依赖,
  不要随意调换; 本类不碰游戏进程。
"""
from __future__ import annotations

from collections import deque
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from math import isfinite
from pathlib import Path
from threading import Event
from typing import Any

from PySide6.QtCore import QItemSelectionModel, Qt, QTimer, QSignalBlocker
from PySide6.QtGui import QShortcut, QKeySequence
from PySide6.QtWidgets import (
    QWidget, QSplitter, QHBoxLayout, QVBoxLayout, QLabel,
    QComboBox, QPushButton, QMessageBox, QListWidget, QListWidgetItem,
    QCheckBox, QMenu, QAbstractItemView, QLineEdit, QInputDialog, QStackedWidget, QScrollArea, QSizePolicy,
    QDialog, QDialogButtonBox, QApplication, QGridLayout, QTabBar,
)

from ..config import Config, save_game_nickname
from ..i18n import language, map_name, normalize_language, set_language, tr
from ..agent.poller import Poller
from ..agent.chat_translation import ChatTranslator
from ..agent import mapimg
from ..agent import mapstatics
from ..agent import task_layout
from ..agent.mapinfo import MapInfo
from ..agent.live_maps import LIVE_FRAME_SEC, LiveMaps, MAP_MODES, map_geometry
from ..agent.roster import CombatEvent, Roster, parse_line, normalize_key
from ..agent.battle import BattleWatcher, FINISHED_MISSION_STATUSES, SELF_QUIT
from ..agent.tickets import TicketEstimate
from ..agent.killcorr import KillCorrelator
from ..agent.threatwatch import NearbyDeathNotice, NearbyDeathWatch, RampageNotice, RampageWatch
from ..agent.events import build_feed
from ..agent.alerts import AlertEngine
from ..agent.telemetry import parse_state
from ..agent.uiprefs import LABELS as PANEL_LABELS, UiPrefs, WINDOW_LAYOUTS
from ..store.areas import AREA_TYPES
from ..store.models import MARKER_TYPES, Scheme
from ..store import markers as markers_store
from ..updater import REPOSITORY
from .browser_links import open_https_link
from .collapsible import CollapsibleBox
from .area_items import AreaItem
from .map_view import MapView, MarkerItem
from .submenu_aim import AimMenu
from .roster_panel import RosterPanel
from .scrolling_text import ScrollingLabel
from .event_panel import EventPanel
from .alert_panel import AlertPanel
from .combat_overlay import CombatOverlay
from .sfx import Sfx
from .window_chrome import FramelessWindow
from .nav_icons import NavButton
from .task_filter import mission_name, task_choice_name, task_mode_combo
# [后加] 数据链特殊模式：实现全部在 src/ui/dma_mode/ 新目录内，这里只做接线
from .dma_mode import DmaModeController
from .dma_mode.map_runtime import LinkMap
from .dma_mode.player_directory import PlayerDirectory
from .dma_mode.player_list_panel import PlayerListPanel


log = logging.getLogger(__name__)

# ---- 区块：模块常量与文字小部件 ----
# 没有实时地图对象(游戏在部署/阵亡界面时 `/map_obj.json` 返回 0 字节)时,
# 上一帧最多再"淡显"保留这么多秒, 超过就只留缓存的占领区/出生点 —— 过期敌人图标不能当情报用。
STALE_HOLD_SEC = 60.0
BILIBILI_PROFILE_URL = "https://space.bilibili.com/513525002"


class ElidedLabel(QLabel):
    """单行名称省略显示，悬停可查看全文。"""
    def __init__(self, text=""):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_title(text)

    def set_title(self, text):
        self._full_text = text
        self.setToolTip(text)
        self.setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, self.width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.set_title(self._full_text)


class NicknameLabel(ScrollingLabel):
    def __init__(self):
        super().__init__(fixed_prefix=tr('我：{0}', ''))
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_title(self, text):
        self.setText(text)
        self.setToolTip(text)


# ---- 区块：构造、昵称与项目支持 ----
class MainWindow(FramelessWindow):
    def __init__(self, cfg: Config, root: Path, parent=None, *, update_resources=None, update_version=None):
        """按"偏好 → 视图 → 接线 → 轮询"的顺序装配, 返回时窗口只差 show()。

        顺序有依赖: 先载入 UiPrefs 并 set_language, 标题与文案才跟语言偏好一致;
        _build_ui 建出 map_view / panels 后 _wire 才接得上; _apply_ui_prefs 把已存偏好回填;
        推数据用的 Poller 最后启动, 此时所有 _on_* 槽已就绪。
        """
        data_root = root / cfg.data_dir
        ui_prefs = UiPrefs.load(data_root)
        set_language(ui_prefs.language)
        super().__init__(parent)
        self.cfg = cfg
        self.root = root
        self.update_button = None
        if update_resources and update_version:
            from .update_controls import UpdateButton
            self.update_button = UpdateButton(self, update_resources, update_version)
        self.data_root = data_root
        self.data_root.mkdir(parents=True, exist_ok=True)
        # 地图库扫描在后台线程比对文件; 结果只能由主线程的 QTimer 取回(Qt 对象不可跨线程碰)
        self._library_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="map-library")
        self._library_cancel = Event()
        self._library_future = None
        self._library_clean = None
        self._library_notify = False
        self._library_timer = QTimer(self)
        self._library_timer.setInterval(100)
        self._library_timer.timeout.connect(self._finish_library_scan)

        # 载具识别: **只在本局有效**（用户要求去掉跨局累积与落盘）; 阵营靠昵称从击杀文案反推
        self.roster_dir = self.data_root / "roster"     # 只给面板"导出"按钮当输出目录
        self.roster = Roster(my_nick=cfg.identity.my_nick)
        self._roster_dirty = False

        # 事件路由: 跨批次按 id 去重; 告警引擎用系统提示音(不引额外依赖)
        self._feed_seen: set[int] = set()
        self.alerts = AlertEngine(cfg.alerts)

        self._scene: str | None = None
        self._schemes: list[Scheme] = []
        self._task = None
        self._game_task = None
        self._task_candidate = None
        self._awaiting_battle_map = False
        self._task_catalog_scene = None
        self._task_catalog = []
        self._undo_history = deque(maxlen=50)
        self._shown_schemes = set()
        self._known_scheme_ids: set[str] = set()
        self._current: Scheme | None = None
        self._map_info: MapInfo | None = None

        # 界面偏好(右列面板显隐/折叠)。只存 6 个布尔值 —— 与"载具识别不落盘"是两码事。
        self.ui_prefs = ui_prefs
        self._ui_save_timer = QTimer(self, singleShot=True, interval=300)
        self._ui_save_timer.timeout.connect(self._save_ui_prefs)
        self._chat_status = tr("已开启，等待外语消息")
        self._chat_translator = ChatTranslator(self)
        self._chat_translator.translated.connect(self._on_chat_translated)
        self._chat_translator.status_changed.connect(self._on_translation_status)
        self.panels: dict[str, CollapsibleBox] = {}
        self._portrait = False
        self._landscape_sidebar_fraction = 0.28
        self._portrait_map_fraction = 0.64
        # 对局边界(载具识别池"每一局清一次"的触发器, 见 src/agent/battle.py)
        self.battle = BattleWatcher()
        self._clock = time.monotonic            # 本地时钟(测试可替换)
        self._tickets = TicketEstimate(freshness=LIVE_FRAME_SEC)
        self._ticket_battle_active = False
        self._ticket_mission_finished = False
        self._ticket_scene = None
        # 击杀文案 ↔ 地图图标消失关联(敌我判定补强): 帧史/锚点/延迟判定, 全部本局内存
        self._killcorr = KillCorrelator()
        self._pending_kills: list[tuple[Any, float, int]] = []   # (解析后击杀事件, 局内秒, 已判次数)
        self._corr_seen: set[tuple[str, str, float]] = set()     # 同一次击杀的重复文案只判一次
        # 威胁告警(用户 2026-09-29 定稿): 附近队友连死 + 同一人连续击杀(绕后/狙台)
        # 半径: 面板里调过(ui_state.json)优先, 否则用 config.yaml; 时钟由调用处显式传 now
        ac = cfg.alerts
        self._nearby = NearbyDeathWatch(radius=ac.nearby_radius,
                                        count=ac.nearby_count, window=ac.nearby_window)
        self._rampage = RampageWatch(gap=ac.rampage_gap, count=ac.rampage_count)
        # 自定义音效(只服务威胁告警; 空路径=静音; 发声 API 全项目只许在 sfx.py)
        self._sfx = Sfx(ac.sound_file, parent=self)
        # 独立置顶透明小窗: 交战车型速览 + 告警横幅(浮在游戏画面右侧, 点击穿透)
        oc = cfg.combat_overlay
        self._combat_overlay = CombatOverlay(ttl=oc.ttl, max_rows=oc.max_rows) if oc.enabled else None
        self.clear_log: list[str] = []          # 每次清空的原因留痕(悬案终结器)
        self._fit_pending = False             # 换图后等第一帧完整对象再做可活动区域自适应
        self._veh_kind = "unknown"            # 我在开的载体类型: air/ground/other/unknown
        self._map_locked = False              # 手动选图(离线规划)后锁住, 不再跟随游戏地图
        self._library_mode = False
        self._game_scene = None
        self._game_image = None
        self._game_image_info = None
        from ..agent.radio_alerts import RadioAlerts
        self._radio_alerts = RadioAlerts()
        self._live_maps = LiveMaps()
        self._desktop_live_map = None
        self._display_image_scene = None      # 禁止拿上一张图的底图执行新任务缩放
        self._game_objects = []
        self._game_objects_map = None
        self._game_objects_scene = None
        self._game_objects_at = -1e9
        self._cache_display_scene = None
        self._statics_fp: dict[str, str] = {}   # 场景 -> 静态要素指纹(避免每帧写盘)
        self._last_live_at: float = -1e9        # 上一次真正拿到地图对象的时刻(过期保留用)

        self.setWindowTitle(tr("War Thunder 战术终端"))
        screen = self.screen().availableGeometry()
        if ui_prefs.window_layout == "portrait" or (
                ui_prefs.window_layout == "auto" and screen.height() > screen.width()):
            self.resize(min(900, screen.width(), round(screen.height() * 0.60)),
                        min(1600, screen.height()))
        else:
            self.resize(1280, 800)

        self.link_map = None

        self._build_ui()
        self.map_view.setFocus()
        self._wire()
        self._apply_ui_prefs()
        self._sync_window_layout()

        # [后加] 数据链地图
        self.link_map = LinkMap(self)
        # 数据链先加载已有自定义键，再登记窗口快捷键。
        self._view_shortcuts = {}
        self._add_view_action("sidebar", "Ctrl+B", self.toggle_sidebar)
        self._add_view_action("fullscreen", "F11", self.toggle_fullscreen)
        self.sync_view_controls()

        if self.dma_mode.enabled:
            self.link_map.resume()

        self.poller = Poller(cfg, self.data_root, self)
        self.poller.set_chat_enabled(self.ui_prefs.chat_translation)
        self.poller.chat_messages.connect(self._on_chat_messages)
        self.poller.radio_messages.connect(self._on_radio_messages)
        if self.ui_prefs.chat_translation:
            self._chat_translator.start()
        # 节流: map_changed 高频, 仅在线程外用 QTimer 切换”最新图像“避免每帧重建场景
        # 这里直接连接, QGraphicsScene 更新底图 pixmap 成本可接受
        self.poller.connection_changed.connect(self._on_connection)
        self.poller.state_changed.connect(self._on_state)
        self.poller.indicators_changed.connect(self._on_indicators)
        self.poller.map_changed.connect(self._on_map)
        self.poller.scene_changed.connect(self._on_scene)
        self.poller.map_info_changed.connect(self._on_map_info)
        self.poller.map_objects_frame.connect(self._on_map_objects)
        self.poller.hud_events_changed.connect(self._on_hud_events)
        self.poller.battle_state_changed.connect(self._on_battle_state)
        self.poller.mission_status_changed.connect(self._on_mission_status)
        self.poller.start()
        # 先给实时地图和单位让出磁盘与 CPU，离线启动也会自动整理。
        self._startup_library_timer = QTimer(self)
        self._startup_library_timer.setSingleShot(True)
        self._startup_library_timer.timeout.connect(self.maintain_map_library)
        self._startup_library_timer.start(3000)

        self.roster_panel.set_roster(self.roster, cfg.identity.my_nick)
        self.roster_panel.export_requested.connect(self._export_roster)
        self.roster_panel.clear_requested.connect(self._clear_roster)
        self.roster_panel.alive_only_changed.connect(self._on_alive_only)
        self.roster_panel.highlight_killers_changed.connect(self._on_highlight_killers)
        self.roster_panel.name_width_changed.connect(self._on_roster_name_width)
        # 威胁告警面板 ↔ 检测器/地图/音效 的接线(半径改动即生效并持久化)
        self._wire_threat_alerts()
        # 悬浮窗: show 在主窗口之后, 位置贴屏幕右缘(或 config 指定)
        if self._combat_overlay is not None:
            self._combat_overlay.show()
            self._combat_overlay.place_default(cfg.combat_overlay.x, cfg.combat_overlay.y)
        # 面板 1s 刷一次就够: 战斗文案每秒都在来, 每次事件都重建树会吃掉 UI 线程
        self._roster_timer = QTimer(self)
        self._roster_timer.setInterval(1000)
        self._roster_timer.timeout.connect(self._tick_roster)
        self._roster_timer.timeout.connect(self._expire_game_objects)
        self._roster_timer.timeout.connect(self._refresh_context)
        self._roster_timer.start()

        from ..web.desktop import PhoneMirror
        self.phone_mirror = PhoneMirror(self)
        self.phone_mirror.changed.connect(self._refresh_context)
        if cfg.web.enabled:
            self.phone_mirror.start()

        QTimer.singleShot(0, self._maybe_show_unconnected)
        self._refresh_context()
        if ui_prefs.window_fullscreen:
            self.set_fullscreen(True)

    def edit_game_nickname(self) -> None:
        """改游戏昵称: 先原子写回 config.yaml, 成功后才更新内存与识别池。

        写盘失败就保持旧昵称, 避免出现"界面显示新名字、配置文件里还是旧名字"的分裂状态。
        """
        nickname, accepted = QInputDialog.getText(
            self, tr("游戏昵称"), tr("填写自己的游戏昵称（与游戏内一致）："), text=self.cfg.identity.my_nick)
        if not accepted:
            return
        nickname = nickname.strip()
        if not nickname:
            QMessageBox.warning(self, tr("游戏昵称"), tr("请填写自己的游戏昵称。"))
            return
        if nickname == self.cfg.identity.my_nick:
            return
        try:
            save_game_nickname(self.root / "config.yaml", nickname)
        except Exception as error:
            QMessageBox.warning(self, tr("保存失败"), tr('昵称未保存：{0}', error))
            return
        self.cfg.identity.my_nick = nickname
        # [后加] 立即刷新数据链本人身份与玩家列表
        self.dma_players.rebuild()
        if self.link_map is not None:
            self.link_map.tick()
        self.roster.set_my_nick(nickname)
        self.roster_panel.set_roster(self.roster, nickname)
        self._roster_dirty = False
        self.nickname_button.setText(tr("修改昵称"))
        self.nickname_label.set_title(tr('我：{0}', self.roster.self_display_name()))
        self._update_badges()
        self.statusBar().showMessage(tr("游戏昵称已保存并生效"), 5000)

    # ===== [后加] 原“点赞与反馈”功能已废弃：按要求代码全部注释保留，勿直接删除 =====
    # 说明: 这个对话框只被原顶部“点赞与反馈”按钮调用；该按钮位置已替换为“数据链”开关
    #       （见下方 identity_row 处注释与 src/ui/dma_mode/ 目录）。
    # 恢复方法: 取消本段及下方按钮创建处的注释即可恢复原功能；
    #           BILIBILI_PROFILE_URL 常量与 open_https_link import 按要求保留未注释。
    #
    # def _show_project_support(self) -> None:
    #     dialog = QDialog(self)
    #     dialog.setWindowTitle(tr("支持项目"))
    #     layout = QVBoxLayout(dialog)
    #     layout.addWidget(QLabel(tr("愿意支持这个项目，或分享使用建议吗？")))
    #     link_buttons = []
    #
    #     def launch_finished(opened: bool) -> None:
    #         if opened:
    #             dialog.accept()
    #         else:
    #             for button in link_buttons:
    #                 button.setEnabled(True)
    #             QMessageBox.warning(dialog, dialog.windowTitle(), tr("无法打开系统默认浏览器。"))
    #
    #     def open_link(url: str) -> None:
    #         for button in link_buttons:
    #             button.setEnabled(False)
    #         open_https_link(url, dialog, launch_finished)
    #
    #     for label, url in (
    #         ("GitHub · 点 Star 或提 Issue", f"https://github.com/{REPOSITORY}"),
    #         ("B 站 · 关注或私信 UP 主", BILIBILI_PROFILE_URL),
    #     ):
    #         button = QPushButton(tr(label), dialog)
    #         button.setAutoDefault(False)
    #         link_buttons.append(button)
    #         button.clicked.connect(lambda checked=False, target=url: open_link(target))
    #         layout.addWidget(button)
    #
    #     buttons = QDialogButtonBox(dialog)
    #     close = buttons.addButton(tr("关闭"), QDialogButtonBox.ButtonRole.RejectRole)
    #     buttons.rejected.connect(dialog.reject)
    #     layout.addWidget(buttons)
    #     close.setFocus()
    #     dialog.exec()

    # ---- 区块：界面装配与窗口布局 ----
    # ---------------- UI build ----------------
    def _build_ui(self):
        """搭出左右两列骨架: 左列地图, 右列(上下文头 + 导航 + 面板堆栈 + 侧栏页容器)。

        只建对象与父子关系, 并把右侧面板登记进 self.panels; 状态回填留给 _apply_ui_prefs,
        所以构造期不会因偏好而反向保存。
        """
        central = QWidget()
        outer = self.workspace_layout = QVBoxLayout(central)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(4)

        split = QSplitter(Qt.Horizontal)
        self.split = split

        self.map_view = MapView(self)
        split.addWidget(self.map_view)

        right = QWidget()
        right_layout = self.sidebar_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(8)
        right.setMinimumWidth(326)
        split.setChildrenCollapsible(False)
        context = self.workspace_context = QWidget()
        context.setObjectName("sidebarContext")
        context_layout = QVBoxLayout(context)
        context_layout.setContentsMargins(10, 8, 10, 8)
        context_layout.setSpacing(4)
        heading = QHBoxLayout()
        self.map_title = ElidedLabel(tr("等待地图"))
        self.map_title.setObjectName("mapTitle")
        self.context_badge = QLabel(tr("等待游戏"))
        self.context_badge.setObjectName("contextBadge")
        heading.addWidget(self.map_title, 1)
        heading.addWidget(self.context_badge)
        context_layout.addLayout(heading)
        identity_row = QHBoxLayout()
        self.nickname_label = NicknameLabel()
        self.nickname_label.setObjectName("nicknameLabel")
        self.nickname_label.set_title(tr('我：{0}', self.cfg.identity.my_nick) if self.cfg.identity.my_nick else tr("未设置游戏昵称"))
        identity_row.addWidget(self.nickname_label, 1)
        # ===== [后加] 数据链特殊模式开关：替换原“点赞与反馈”按钮 =====
        # 原按钮创建代码按要求注释保留（原功能已废弃，弹窗实现见上方 _show_project_support 注释段）:
        # self.support_button = NavButton("like", tr("点赞与反馈"))
        # self.support_button.setCheckable(False)
        # self.support_button.setFixedSize(28, 28)
        # self.support_button.clicked.connect(self._show_project_support)
        # identity_row.addWidget(self.support_button)
        # 开关与扩展按钮行的全部实现见 src/ui/dma_mode/controller.py。
        self.dma_mode = DmaModeController(self)
        identity_row.addWidget(self.dma_mode.switch)
        self.nickname_button = QPushButton(tr("修改昵称") if self.cfg.identity.my_nick else tr("设置昵称"))
        self.nickname_button.setToolTip(tr("设置自己的游戏昵称，用于本局敌友识别"))
        self.nickname_button.clicked.connect(self.edit_game_nickname)
        identity_row.addWidget(self.nickname_button)
        if self.update_button is not None:
            identity_row.addWidget(self.update_button)
        context_layout.addLayout(identity_row)
        self.context_hint = QLabel(tr("等待地图"))
        self.context_hint.setObjectName("contextHint")
        self.context_hint.setWordWrap(True)
        context_layout.addWidget(self.context_hint)
        right_layout.addWidget(context)
        navigation = QHBoxLayout()
        navigation.setSpacing(5)
        self.sidebar_buttons = {}
        for key, title in (("panels", tr("面板设置")), ("map", tr("地图显示")),
                           ("vehicle", tr("载具状态显示")), ("library", tr("地图库")), ("phone", tr("手机显示"))):
            button = NavButton(key, title)
            button.clicked.connect(lambda _checked=False, k=key: self._toggle_sidebar(k))
            navigation.addWidget(button, 1)
            self.sidebar_buttons[key] = button
        self.sidebar_back = NavButton("back", tr("当前战况"))
        self.sidebar_back.setCheckable(False)
        self.sidebar_back.clicked.connect(self._back_to_workspace)
        navigation.addWidget(self.sidebar_back, 1)
        right_layout.addLayout(navigation)
        # [后加] 数据链模式：在“面板设置/地图显示/载具状态显示/地图库/手机显示”按钮行下方
        # 多出一排扩展按钮（默认隐藏，数据链开关打开才显示）。插在 workspace_tabs 与
        # sidebar_stack 之前，与下方可折叠功能条（战场事件/威胁告警/标点方案/载具识别）
        # 不在同一布局层，只影响滚动区可用高度，不会覆盖或重排那些面板。
        self.dma_mode.mount(right_layout)
        self.workspace_tabs = QTabBar()
        self.workspace_tabs.setObjectName("workspaceTabs")
        self.workspace_tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.workspace_tabs.setUsesScrollButtons(False)
        self.workspace_tabs.setDrawBase(False)
        self._workspace_tab_indices = {}
        for key, title in (("roster", "载具识别"), ("events", "战场事件"),
                           ("schemes", "标点方案"), ("alerts", "威胁告警")):
            i = self.workspace_tabs.addTab(tr(title))
            self._workspace_tab_indices[key] = i
            self.workspace_tabs.setTabData(i, key)
            self.workspace_tabs.setTabToolTip(i, tr(PANEL_LABELS[key]))
            if key != "alerts":
                badge = QLabel()
                badge.setProperty("workspaceCount", True)
                badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                self.workspace_tabs.setTabButton(i, QTabBar.ButtonPosition.RightSide, badge)
        self.workspace_tabs.hide()
        right_layout.addWidget(self.workspace_tabs)
        self.sidebar_stack = QStackedWidget()
        right_layout.addWidget(self.sidebar_stack, 1)
        self.live_sidebar = QWidget()
        self.live_scroll = QScrollArea()
        self.live_scroll.setWidgetResizable(True)
        self.live_scroll.setWidget(self.live_sidebar)
        self.sidebar_stack.addWidget(self.live_scroll)
        self.sidebar_pages = {}
        self.sidebar_scrolls = {}
        self._sidebar_page = "live"
        # 顶对齐堆叠(K-2): 每个面板按最小高度排布 + 底部一个弹性占位 =>
        # 折叠某个面板后, 下面的面板自动往上挪, 不再留一坨被拉伸出来的空白。
        rv = self.right_vbox = QVBoxLayout(self.live_sidebar); rv.setContentsMargins(0, 0, 0, 0)

        # 战场事件流(击杀/被击落/敌方行动), 归属来自 roster —— 默认折成一行, 用户平时不看播报
        self.event_panel = EventPanel()
        ev_box = CollapsibleBox(tr(PANEL_LABELS["events"]))
        ev_box.set_body(self.event_panel)
        self.event_panel.setMinimumHeight(110)   # 最小高度给内容而不是箱子: 折叠时才不留空
        rv.addWidget(ev_box)
        self.panels["events"] = ev_box

        self.alert_panel = AlertPanel(sound_file=self.cfg.alerts.sound_file)
        al_box = CollapsibleBox(tr(PANEL_LABELS["alerts"]))
        al_box.set_body(self.alert_panel)
        rv.addWidget(al_box)
        self.panels["alerts"] = al_box

        # 方案面板
        gb = QWidget()
        gbl = QVBoxLayout(gb)
        actions = QGridLayout()
        b_new = QPushButton(tr("新建")); b_new.clicked.connect(self._new_scheme)
        b_ren = QPushButton(tr("重命名")); b_ren.clicked.connect(self._rename_current)
        b_del = QPushButton(tr("删除")); b_del.clicked.connect(self._delete_current)
        b_bind = QPushButton(tr("绑定任务…")); b_bind.clicked.connect(self._bind_current_task)
        b_new.setProperty("primary", True)
        b_del.setProperty("destructive", True)
        self.scheme_actions = {"new": b_new, "rename": b_ren, "delete": b_del, "bind": b_bind}
        self.export_scheme_button = QPushButton(tr("复制分享码"))
        self.export_scheme_button.setToolTip(tr("分享标点、连线和区域。地图、任务绑定、标签及备注保存在本地。"))
        from PySide6.QtWidgets import QMenu
        export_menu = QMenu(self.export_scheme_button)
        export_menu.addAction(tr("复制汉字短码"), lambda: self._export_scheme(chinese=True))
        export_menu.addAction(tr("复制字母数字码"), self._export_scheme)
        self.export_scheme_button.setMenu(export_menu)
        import_button = QPushButton(tr("导入分享码…"))
        import_button.clicked.connect(self._import_scheme)
        for index, button in enumerate((b_new, b_ren, b_del, b_bind, self.export_scheme_button, import_button)):
            button.setProperty("schemeAction", True)
            actions.addWidget(button, index // 3, index % 3)
        for column in range(3):
            actions.setColumnStretch(column, 1)
        gbl.addLayout(actions)
        self.scheme_task = QPushButton()
        self.scheme_task.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.scheme_task.clicked.connect(self._choose_live_task)
        gbl.addWidget(self.scheme_task)

        # 方案**列表**: 点一下就切换(用户要求, 取代原来的下拉框 —— 下拉框还得先展开再点)
        self.scheme_list = QListWidget()
        self.scheme_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.scheme_list.customContextMenuRequested.connect(self._scheme_menu)
        self.scheme_list.setMaximumHeight(56)      # 3 行够点选, 再多让它内部滚动, 别挤识别列表
        self.scheme_list.setToolTip(tr("点一下切换方案；优先载入当前任务的方案"))
        self.scheme_list.currentItemChanged.connect(self._on_scheme_clicked)
        gbl.addWidget(self.scheme_list)
        self.scheme_empty = QLabel(tr("暂无方案，点击「新建」开始标点"))
        self.scheme_empty.setProperty("muted", True)
        self.scheme_empty.setWordWrap(True)
        gbl.addWidget(self.scheme_empty)

        self.scheme_visibility_hint = QLabel()
        self.scheme_visibility_hint.setProperty("muted", True)
        self.scheme_visibility_hint.setWordWrap(True)
        self.scheme_visibility_hint.hide()
        gbl.addWidget(self.scheme_visibility_hint)

        self.marker_list_label = QLabel(tr("标点与区域"))
        self.marker_list_label.setProperty("muted", True)
        gbl.addWidget(self.marker_list_label)
        self.marker_list = QListWidget()
        self.marker_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.marker_list.setToolTip(tr("单击选中，双击定位"))
        self.marker_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.marker_list.customContextMenuRequested.connect(self._area_list_menu)
        gbl.addWidget(self.marker_list, 1)
        sc_box = CollapsibleBox(tr(PANEL_LABELS["schemes"]))
        sc_box.set_body(gb)
        self.marker_list.setMinimumHeight(60)
        self.marker_list.setMaximumHeight(100)     # 顶部导航也占高度，优先给识别列表留空间
        rv.addWidget(sc_box)
        self.panels["schemes"] = sc_box

        # 载具识别面板(仅本局)
        self.roster_panel = RosterPanel()
        rs_box = CollapsibleBox(tr(PANEL_LABELS["roster"]))
        rs_box.set_body(self.roster_panel)
        self.roster_panel.setMinimumHeight(220)
        # 玩家列表要给足高度(用户: 默认显示不全) => 让它按 9:1 抢剩余空间, 折叠时余量归底部占位
        rv.addWidget(rs_box, 11)
        self.panels["roster"] = rs_box

        # [后加] 数据链共享玩家目录
        self.dma_players = PlayerDirectory(self)

        # [后加] 数据链玩家列表
        # 不登记进原有 panels 配置系统
        self.dma_player_box = CollapsibleBox(
            "数据链玩家列表"
        )
        self.dma_player_box.set_body(
            PlayerListPanel(self.dma_players)
        )
        rv.addWidget(
            self.dma_player_box,
            11,
        )
        self.dma_player_box.toggled.connect(
            self._sync_workspace_panels
        )

        rv.addStretch(1)
        split.addWidget(right)
        self.right_widget = right

        # 地图占大头: 参数不占右列空间了(都叠加在地图上), 右列只放事件/方案/识别
        split.setSizes([1180, 380])
        split.splitterMoved.connect(self._remember_workspace_split)
        self.workspace_tabs.currentChanged.connect(self._sync_workspace_panels)
        outer.addWidget(split, 1)
        self.setCentralWidget(central)

        self._refresh_scheme_list()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "right_widget"):
            # 构造早期(还没 _build_ui)也会收到 resize, 此时没有右列可同步
            self._sync_window_layout()

    def set_window_layout(self, mode: str) -> None:
        """切换 自动/横屏/竖屏 并落盘; 同值重复调用直接返回, 避免无谓重排。"""
        if mode not in WINDOW_LAYOUTS or self.ui_prefs.window_layout == mode:
            return
        self.ui_prefs.window_layout = mode
        self._save_ui_prefs()
        self._sync_window_layout()

    def _add_view_action(self, name, key, callback):
        self.add_view_button(name, callback)
        shortcut = QShortcut(self)
        shortcut.setAutoRepeat(False)
        shortcut.activated.connect(callback)
        self._view_shortcuts[name] = key, shortcut

    def sync_view_controls(self):
        """已保存的数据链键优先。更换绑定后立即恢复空出的窗口快捷键。"""
        taken = (self.link_map.hotkey, self.link_map.player.opt["hotkey_key"])
        collapsed = self.ui_prefs.sidebar_collapsed
        full = self.ui_prefs.window_fullscreen
        labels = {
            "sidebar": (collapsed, tr("展开侧栏") if collapsed else tr("收起侧栏")),
            "fullscreen": (full, tr("退出全屏") if full else tr("进入全屏")),
        }
        for name, (key, shortcut) in self._view_shortcuts.items():
            button = self.caption_buttons[name]
            button.restore, action = labels[name]
            shortcut.setKey(QKeySequence() if key in taken else QKeySequence(key))
            hint = tr("{0} 已被数据链占用", key) if key in taken else key
            button.set_label(f"{action} ({hint})")
            button.update()

    def toggle_fullscreen(self):
        self.ui_prefs.window_fullscreen = not self.ui_prefs.window_fullscreen
        self.set_fullscreen(self.ui_prefs.window_fullscreen)
        self.sync_view_controls()
        self._save_ui_prefs()

    def toggle_sidebar(self):
        prefs = self.ui_prefs
        if not prefs.sidebar_collapsed:
            self._remember_workspace_split()
        prefs.sidebar_collapsed = not prefs.sidebar_collapsed
        self._sync_window_layout(restore_split=True)
        # Qt 为每个父控件保留最后获得焦点的子控件，隐藏期间页面可能已切回战况。
        focus = self.right_widget.focusWidget()
        if prefs.sidebar_collapsed or focus is None or not focus.isVisible():
            self.map_view.setFocus()
        else:
            focus.setFocus()
        self.link_map.player.sync()
        self.sync_view_controls()
        self._save_ui_prefs()

    def _remember_workspace_split(self, _position=None, _index=None) -> None:
        """记下拖动分隔条后的比例; 横竖屏各存一份, 下次切回来按比例还原。"""
        first, second = self.split.sizes()
        if first and second and not self.ui_prefs.sidebar_collapsed:
            if self._portrait:
                self._portrait_map_fraction = first / (first + second)
            else:
                self._landscape_sidebar_fraction = second / (first + second)

    def _sync_window_layout(self, *, restore_split=False) -> None:
        """把当前宽高落到具体布局: 竖屏右栏挪到底部并给地图限高, 横屏恢复左右分栏。

        _portrait 真正翻转时才重挂 widget(改父级/方向成本高), 其余调用只调尺寸,
        所以 resize 时反复调也便宜。
        """
        mode = self.ui_prefs.window_layout
        portrait = mode == "portrait" or (mode == "auto" and self.height() > self.width())
        changed = portrait != self._portrait
        if changed:
            self._portrait = portrait
            if portrait:
                self.workspace_layout.insertWidget(0, self.workspace_context)
            else:
                self.sidebar_layout.insertWidget(0, self.workspace_context)
            self.sidebar_layout.setContentsMargins(*((0, 0, 0, 0) if portrait else (6, 0, 0, 0)))
            self.sidebar_layout.setSpacing(4 if portrait else 8)
            for button in (*self.sidebar_buttons.values(), self.sidebar_back):
                button.setFixedHeight(32 if portrait else 40)
            self.right_widget.setMinimumHeight(145 if portrait else 0)
            # [后加] 数据链模式：扩展按钮行跟随横/竖屏同步按钮高度（32/40）
            self.dma_mode.sync_layout(portrait)
            self.roster_panel.setMinimumHeight(145 if portrait else 220)
            self.roster_panel.set_portrait(portrait)
            self.map_view.setMaximumHeight(16777215)
            self.split.setOrientation(Qt.Orientation.Vertical if portrait else Qt.Orientation.Horizontal)
            self._sync_workspace_panels()
        self._sync_right_visibility()
        if self.ui_prefs.sidebar_collapsed:
            self.map_view.setMaximumHeight(16777215)
        elif portrait:
            available = self.centralWidget().contentsRect()
            height = (available.height() - self.workspace_context.sizeHint().height()
                      - self.workspace_layout.spacing() - self.split.handleWidth() - 8)
            width = max(100, available.width() - 8)
            self.map_view.setMaximumHeight(width)
            map_height = min(width, round(height * self._portrait_map_fraction), max(120, height - 245))
            self.split.setSizes([map_height, height - map_height])
        elif changed or restore_split:
            side = round(self.width() * self._landscape_sidebar_fraction)
            self.split.setSizes([self.width() - side, side])

    def _sync_workspace_panels(self, _index=None) -> None:
        tabs = self.workspace_tabs
        tabbed = self._portrait and self._sidebar_page == "live"
        selected = None
        if tabbed:
            with QSignalBlocker(tabs):
                for i in range(tabs.count()):
                    tabs.setTabVisible(i, self.ui_prefs.visible(tabs.tabData(i)))
                index = tabs.currentIndex()
                if index >= 0 and tabs.isTabVisible(index):
                    selected = tabs.tabData(index)
        tabs.setVisible(tabbed and selected is not None)
        for key, box in self.panels.items():
            if box.parentWidget() is self.live_sidebar:
                box.set_tabbed(self._portrait)
                box.setVisible(key == selected if tabbed else self.ui_prefs.visible(key))
                stretch = 1 if self._portrait else (11 if key == "roster" else 0)
                self.right_vbox.setStretchFactor(box, stretch)
            else:
                box.set_tabbed(False)
        # [后加] 新玩家列表不登记进 panels，也要跟随竖屏页签态
        self.dma_player_box.set_tabbed(self._portrait)
        # [后加] 数据链玩家列表显示条件

        show_players = (
            self.dma_mode.enabled
            and not self._map_locked
            and self._sidebar_page == "live"
            and (
                not tabbed
                or selected == "roster"
                or not self.ui_prefs.visible("roster")
            )
        )

        self.dma_player_box.setVisible(
            show_players
        )

        self.right_vbox.setStretchFactor(
            self.dma_player_box,
            (
                1 if self._portrait else 11
            ) if show_players else 0,
        )

        # 两个列表同时展开时合理分配高度
        # 关闭或折叠数据链列表后恢复原有设置

        compact = (
            show_players
            and (
                self._portrait
                or not self.dma_player_box.is_collapsed()
            )
        )

        roster = self.roster_panel

        roster.setMinimumHeight(
            145
            if self._portrait
            else (180 if compact else 220)
        )

        for tree in (
            roster.tree,
            *roster.team_trees.values(),
        ):

            tree.setSizePolicy(
                QSizePolicy.Expanding,
                (
                    QSizePolicy.Ignored
                    if compact
                    else QSizePolicy.Expanding
                ),
            )

        self.right_vbox.setStretch(
            self.right_vbox.count() - 1,
            int(not self._portrait),
        )

    # ---- 区块：信号接线与快捷键 ----
    def _wire(self):
        """把主窗口自己的控件与地图信号接到槽; Poller 的信号在 __init__ 末尾单独接。"""
        self.marker_list.itemDoubleClicked.connect(self._on_marker_dbl)
        self.marker_list.itemSelectionChanged.connect(self._on_marker_selected)
        self._undo_shortcut = QShortcut(QKeySequence("Ctrl+Z"), self)
        self._undo_shortcut.activated.connect(self._undo_edit)
        for widget in (self.map_view, self.marker_list, self.scheme_list):
            for keys, callback in (("Ctrl+C", self.map_view.copy_annotations),
                                   ("Ctrl+V", self.map_view.paste_annotations),
                                   ("Ctrl+Shift+V", lambda: self.map_view.paste_annotations(in_place=True)),
                                   ("Ctrl+X", self.map_view.move_selected_annotations)):
                shortcut = QShortcut(QKeySequence(keys), widget)
                shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                shortcut.activated.connect(callback)
        for keys in ("Delete", "Backspace"):
            shortcut = QShortcut(QKeySequence(keys), self.marker_list)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self.map_view.delete_selected_annotations)
        self.map_view._scene.selectionChanged.connect(self._on_map_selection_changed)
        self.map_view.interaction_changed.connect(self._refresh_context)
        self._end_edit_shortcut = QShortcut(QKeySequence("Esc"), self)
        self._end_edit_shortcut.setAutoRepeat(False)
        self._end_edit_shortcut.activated.connect(self._handle_escape)
        # 监听 map_view 方案变更以刷新 combo
        self.map_view.active_scheme_changed.connect(self._refresh_scheme_list)
        # 叠加显示开关(姿态仪/仪表)要**记住**: 陆战时用户每次打开都得手动关掉姿态仪
        self.map_view.overlay_items_changed.connect(self._on_overlay_items)
        self.map_view.display_settings_changed.connect(self._refresh_sidebar_settings)
        self.map_view.display_settings_changed.connect(self._refresh_context)
        self.map_view.fixed_crop_changed.connect(self._save_fixed_crop)
        for key, box in self.panels.items():
            box.toggled.connect(lambda collapsed, k=key: self._on_box_toggled(k, collapsed))

    # ---- 区块：右侧设置 setter 与威胁告警 ----
    # ---------------- 威胁告警(附近队友连死 / 同一人连续击杀) ----------------
    def _wire_threat_alerts(self) -> None:
        """地图中的警戒半径用于告警判定。侧栏告警面板负责音效。"""
        # 换图 / 换可视区后 map_view 会按新边长重算半径 → 判定跟着走(看到的圈 = 判定的圈)
        self.map_view.guard_radius_changed.connect(self._nearby.set_radius)
        # 偏好里没有比例时回落到 config 默认; 启动这一次只算出实际半径, 不回写(免得把默认值固化成用户选择)
        ratio = self.ui_prefs.guard_radius
        self._on_guard_radius(self.cfg.alerts.nearby_radius if ratio is None else ratio, persist=False)
        self.alert_panel.sound_file_changed.connect(self._sfx.set_path)
        self.alert_panel.test_sound_requested.connect(self._sfx.play)

    def _on_guard_radius(self, ratio: float, persist: bool = True) -> None:
        """面板上的比例 → 圈 = **可视区边长 × 比例**; 判定半径由 map_view 回传(同一个圈)。"""
        self.map_view.set_guard_ratio(ratio)
        if persist:
            self.ui_prefs.set_guard_radius(self.map_view._guard_ratio)
            self._save_ui_prefs()

    def _on_guard_circle(self, on: bool) -> None:
        self.map_view.settings.guard_circle = self.ui_prefs.guard_circle = bool(on)
        self._save_ui_prefs()
        self.map_view.refresh_display()
        self._refresh_sidebar_settings()

    def set_teammate_heading(self, on: bool) -> None:
        self.map_view.settings.teammate_heading = self.ui_prefs.teammate_heading = bool(on)
        self._save_ui_prefs()
        self.map_view.refresh_display()

    def set_map_display_option(self, key: str, on: bool) -> None:
        setattr(self.map_view.settings, key, on)
        if key in ("teammate_trails", "teammate_deaths"):
            setattr(self.ui_prefs, key, on)
            self._save_ui_prefs()
        self.map_view.refresh_display()
        self.map_view.display_settings_changed.emit()

    def set_activity_fill(self, ratio: float) -> None:
        self.map_view.set_activity_fill(ratio)
        self._try_activity_fit()
        self.ui_prefs.activity_fill = self.map_view.activity_fill
        self._save_ui_prefs()

    def _save_fixed_crop(self, enabled: bool) -> None:
        if self.ui_prefs.fixed_crop != enabled:
            self.ui_prefs.fixed_crop = enabled
            self._save_ui_prefs()

    def set_activity_edge_pan(self, enabled: bool) -> None:
        self.ui_prefs.activity_edge_pan = bool(enabled)
        self.map_view.set_activity_edge_pan(self.ui_prefs.activity_edge_pan)
        self._save_ui_prefs()

    def set_follow_zoom(self, multiplier: float) -> None:
        self.map_view.set_follow_zoom(multiplier)
        self.ui_prefs.follow_zoom = self.map_view.follow_zoom
        self._save_ui_prefs()

    def set_rampage_alerts(self, enabled: bool) -> None:
        self.ui_prefs.rampage_alerts = bool(enabled)
        if not enabled:
            self._rampage.clear_streaks()
        self._save_ui_prefs()

    def set_nearby_death_popup(self, enabled: bool) -> None:
        self.ui_prefs.nearby_death_popup = bool(enabled)
        if not enabled and self._combat_overlay is not None:
            self._combat_overlay.hide_nearby_alert()
        self._save_ui_prefs()

    def set_combat_overlay_rows(self, enabled: bool) -> None:
        self.ui_prefs.combat_overlay_rows = bool(enabled)
        if not enabled and self._combat_overlay is not None:
            self._combat_overlay.clear_rows()
        self._save_ui_prefs()

    def set_chat_translation(self, enabled: bool) -> None:
        self.ui_prefs.chat_translation = bool(enabled)
        self._chat_translator.reset()
        self.poller.set_chat_enabled(enabled)
        if enabled and not self._chat_translator.isRunning():
            self._chat_translator.start()
        if self._combat_overlay is not None:
            self._combat_overlay.clear_translations()
        self._chat_status = tr("已开启，等待外语消息") if enabled else tr("已关闭")
        self._save_ui_prefs()
        self._refresh_sidebar_settings()

    def _on_chat_messages(self, revision: int, messages: list) -> None:
        if (not self.ui_prefs.chat_translation or revision != self.poller.chat_revision
                or self.battle.hud_closed):
            return
        for message in messages:
            if normalize_key(message.sender) != normalize_key(self.cfg.identity.my_nick):
                self._chat_translator.submit(message)

    def _on_radio_messages(self, messages, info):
        if not self.battle.hud_closed:
            self._radio_alerts.receive(messages, info, self._clock())
            self.map_view.viewport().update()

    def _on_chat_translated(self, generation: int, message, translated: str) -> None:
        if (self.ui_prefs.chat_translation and generation == self._chat_translator.generation
                and not self.battle.hud_closed and self._combat_overlay is not None):
            self._combat_overlay.add_translation(message, translated)

    def _on_translation_status(self, generation: int, status: str, provider: str) -> None:
        if generation == self._chat_translator.generation and self.ui_prefs.chat_translation:
            from ..agent.translation_services import PROVIDERS
            label = tr(PROVIDERS[provider][0]) if provider in PROVIDERS else ""
            self._chat_status = tr(status, label)
            self._refresh_sidebar_settings()

    def _threat_alert(self, alert: NearbyDeathNotice | RampageNotice) -> None:
        """威胁告警落地: 状态栏文字 + 自定义音效(可空) + 悬浮窗横幅(游戏里看得见)。"""
        msg = alert.message
        self.statusBar().showMessage(f"⚠ {msg}", 8000)
        log.info("威胁告警: %s", msg)
        self._sfx.play()
        mirror = getattr(self, "phone_mirror", None)
        if mirror is not None and mirror.running:
            mirror.bus.push_threat(msg)
        show_popup = self.ui_prefs.nearby_death_popup or isinstance(alert, RampageNotice)
        if self._combat_overlay is not None and show_popup:
            self._combat_overlay.banner(alert, seconds=6.0)

    # ---- 区块：界面偏好应用与右侧面板显隐 ----
    # ---------------- 面板显隐/折叠(界面偏好, 见 src/agent/uiprefs.py) ----------------
    def _apply_ui_prefs(self) -> None:
        """启动时把已保存的偏好一次性回填到界面: 折叠态、地图显示选项、叠加显示、徽章。

        只读偏好、不回写 —— 回填过程中不许触发保存, 否则启动即写盘, 还会把默认值固化成用户选择。
        """
        for key, box in self.panels.items():
            # emit=False: 回填折叠态不得触发 toggled, 否则会立刻反向写 ui_state
            box.set_collapsed(self.ui_prefs.collapsed(key), emit=False)
        self._sync_workspace_panels()
        self.roster_panel.set_alive_only(self.ui_prefs.alive_only)
        self.roster_panel.set_highlight_killers(self.ui_prefs.highlight_killers)
        self.roster_panel.set_name_width(self.ui_prefs.roster_name_width)
        self.map_view.settings.guard_circle = self.ui_prefs.guard_circle
        self.map_view.settings.teammate_trails = self.ui_prefs.teammate_trails
        self.map_view.settings.teammate_deaths = self.ui_prefs.teammate_deaths
        self.map_view.settings.teammate_heading = self.ui_prefs.teammate_heading
        self.map_view.set_activity_fill(self.ui_prefs.activity_fill)
        self.map_view.set_activity_edge_pan(self.ui_prefs.activity_edge_pan)
        self.map_view.set_follow_zoom(self.ui_prefs.follow_zoom)
        self.map_view.set_fixed_crop(self.ui_prefs.fixed_crop)
        self.map_view.overlay.set_aircraft_tilt(self.ui_prefs.attitude_aircraft_tilt)
        self._apply_overlay_items()                      # 恢复叠加显示开关(并按载体类型取舍)
        self._sync_right_visibility()
        self._update_badges()

    def _on_alive_only(self, value: bool) -> None:
        self.ui_prefs.set_alive_only(bool(value))
        self._save_ui_prefs()
        self._update_badges()

    def _on_highlight_killers(self, value: bool) -> None:
        self.ui_prefs.highlight_killers = bool(value)
        self._save_ui_prefs()

    def _on_roster_name_width(self, width: int) -> None:
        if 24 <= width <= 4096 and self.ui_prefs.roster_name_width != width:
            self.ui_prefs.roster_name_width = width
            self._save_ui_prefs(defer=True)

    def _on_battle_state(self, in_battle: bool) -> None:
        """`map_info.valid` 翻转 -> 离开战场(回大厅)或进入新的一局, 清识别池。

        这条专门补 time 判据的漏洞: 提前退出对局时旧局 time 可能只走到 90，
        下一局从 100 起是**递增**，只看 time 回落就漏掉了边界（用户实测到的现象）。
        """
        if self.battle.map_info_valid(in_battle):
            self._on_new_battle(self.battle.last_reason)
        if in_battle and not self.battle.hud_closed and self._awaiting_battle_map:
            self._awaiting_battle_map = False
            self._reset_game_task()
        self._ticket_battle_active = in_battle
        if not in_battle:
            self.map_view.set_ticket_eta(None)

    def _on_box_toggled(self, key: str, collapsed: bool) -> None:
        self.ui_prefs.set(key, collapsed=collapsed)
        self._save_ui_prefs()
        self._update_badges()

    def _set_panel_collapsed(self, key: str, collapsed: bool) -> None:
        box = self.panels.get(key)
        if box is None or box.is_collapsed() == bool(collapsed):
            return
        box.set_collapsed(collapsed)              # 经 toggled 信号落盘

    def _set_panel_visible(self, key: str, visible: bool) -> None:
        box = self.panels.get(key)
        if box is None:
            return
        self.ui_prefs.set(key, visible=visible)
        self._sync_workspace_panels()
        self._sync_right_visibility()
        self._save_ui_prefs()
        self._refresh_sidebar_settings()

    def _sync_right_visibility(self) -> None:
        """竖屏时顶部信息区独立于右栏，收起时必须一起隐藏。"""
        expanded = not self.ui_prefs.sidebar_collapsed
        self.right_widget.setVisible(expanded)
        self.workspace_context.setVisible(expanded)

    # ---- 区块：侧边栏路由与顶栏状态 ----
    def _toggle_sidebar(self, key: str) -> None:
        if key == "library":
            if self._library_mode:
                self.follow_game_map()
            else:
                self.open_map_library()
            return
        page = ("library" if self._library_mode else "live") if self._sidebar_page == key else key
        self._show_sidebar(page)

    def _back_to_workspace(self) -> None:
        if self._sidebar_page == "library":
            self.follow_game_map()
        else:
            self._show_sidebar("library" if self._library_mode else "live")

    def _handle_escape(self):
        if not self._end_edit_if_active() and self.isFullScreen():
            self.toggle_fullscreen()

    def _end_edit_if_active(self):
        if self.map_view._connect_from or self.map_view._area_editor:
            self.map_view.end_editing()
            return True
        return False

    def _refresh_context(self) -> None:
        if not hasattr(self, "sidebar_back"):
            return
        mv = self.map_view
        title = (
            map_name(self._scene)
            if self._scene
            else tr("等待地图")
        )

        if self.link_map and self.link_map.active:

            title = self.link_map.title

        self.map_title.set_title(title)
        if self._map_locked:
            state, tone = tr("离线规划"), "planning"
        elif not getattr(self, "_online", False):
            state, tone = tr("未连接游戏"), "waiting"
        elif mv._objs_stale or not mv._last_objs:
            state, tone = tr("等待实时数据"), "waiting"
        else:
            state, tone = tr("实时战况"), "live"
        self.context_badge.setText(state)
        if self.context_badge.property("tone") != tone:
            self.context_badge.setProperty("tone", tone)
            # QSS 按属性选择器取色: 改 property 后必须 unpolish/polish 才会重绘
            self.context_badge.style().unpolish(self.context_badge)
            self.context_badge.style().polish(self.context_badge)
        if mv._area_editor:
            hint = tr('绘制{0}', tr(AREA_TYPES[mv._area_editor.kind]))
        elif mv._connect_from:
            hint = tr("连线中")
        elif self._map_locked:
            hint = tr("离线编辑")
        elif mv.link_follow_active():
            hint = self.link_map.follow.hint()
        elif mv.fixed_crop_enabled():
            hint = tr("固定裁切" if mv.fixed_crop_active() else "固定裁切 · 等待网格数据")
        elif mv.follow_8111_enabled():
            hint = tr("跟随玩家")
        elif mv.activity_fit_enabled():
            hint = tr("自动放大地图")
        else:
            hint = tr("手动视角")
        self.context_hint.setText(hint)
        page = getattr(self, "_sidebar_page", "live")
        self.sidebar_back.set_label(tr("返回游戏") if page == "library" else
                                  tr("返回规划") if self._library_mode else
                                  tr("当前战况") if page == "live" else tr("返回战况"))
        self.sidebar_back.setEnabled(page != "live" or self._library_mode)
        mirror = getattr(self, "phone_mirror", None)
        self.sidebar_buttons["phone"].set_indicator(bool(mirror and mirror.running))
        self.sidebar_buttons["phone"].set_label(tr("手机显示 · 已开启") if mirror and mirror.running else tr("手机显示"))

    def _show_sidebar(self, key: str) -> None:
        """切到右栏某一页; 首次访问才建页并缓存(library / phone 额外包一层 QScrollArea)。

        live 页不重建; 其余页每次进入都 refresh(), 保证看到的是当前真实状态。
        """
        if key == "live":
            page = self.live_scroll
        else:
            created = key not in self.sidebar_pages
            if created:
                if key == "library":
                    from .map_library import MapLibrarySidebar
                    page = MapLibrarySidebar(self)
                    page.editor.map_chosen.connect(self.choose_map)
                elif key == "phone":
                    from .phone_panel import PhonePanel
                    page = PhonePanel(self)
                else:
                    from .sidebar_settings import SidebarSettings
                    page = SidebarSettings(self, key)
                self.sidebar_pages[key] = page
                if key in ("library", "phone"):
                    scroll = QScrollArea()
                    scroll.setWidgetResizable(True)
                    scroll.setWidget(page)
                    self.sidebar_scrolls[key] = scroll
                    self.sidebar_stack.addWidget(scroll)
                else:
                    self.sidebar_stack.addWidget(page)
            page = self.sidebar_pages[key]
            if key != "library" or not created:
                page.refresh()
        scheme_box = self.panels["schemes"]
        if key == "library":
            page.layout().insertWidget(0, scheme_box)
            scheme_box.setVisible(True)
        elif key == "live":
            # 索引 2 = events / alerts 之后: 把方案面板归位到 live 页的原始位置
            self.right_vbox.insertWidget(2, scheme_box)
        self.sidebar_stack.setCurrentWidget(self.sidebar_scrolls.get(key, page))
        self._sidebar_page = key
        self._sync_workspace_panels()
        for name, button in self.sidebar_buttons.items():
            button.setChecked(name == key)
        self._refresh_context()

    def _refresh_sidebar_settings(self) -> None:
        for key, page in self.sidebar_pages.items():
            if key != "library":
                page.refresh()

    def _save_ui_prefs(self, *, defer: bool = False) -> None:
        """连续拖列宽或滚轮缩放时合并写入，其他设置直接保存整份偏好。"""
        if defer:
            self._ui_save_timer.start()
            return
        self._ui_save_timer.stop()
        self.ui_prefs.save(self.data_root)

    def _flush_ui_prefs(self) -> None:
        if self._ui_save_timer.isActive():
            self._save_ui_prefs()

    def set_interface_language(self, target: str) -> bool:
        target = normalize_language(target)
        previous = self.ui_prefs.language
        self.ui_prefs.language = target
        if self.ui_prefs.save(self.data_root) is None:
            self.ui_prefs.language = previous
            self.statusBar().showMessage(tr("无法保存界面语言。"), 6000)
            return False
        if target != language():
            self.statusBar().showMessage(tr("语言已保存，重新打开终端后生效。"), 10000)
        return True

    def _on_overlay_items(self, *_args) -> None:
        """勾选的是飞机读数偏好，隐藏整组时也不丢失用户选择。"""
        items = sorted(self.map_view.overlay_items())
        self.ui_prefs.set_overlay_items(items)
        self._save_ui_prefs()
        self._refresh_sidebar_settings()

    def set_attitude_aircraft_tilt(self, enabled: bool) -> None:
        self.ui_prefs.attitude_aircraft_tilt = bool(enabled)
        self.map_view.overlay.set_aircraft_tilt(enabled)
        self._save_ui_prefs()
        self._refresh_sidebar_settings()

    def set_ticket_eta_visible(self, enabled: bool) -> None:
        self.ui_prefs.show_ticket_eta = bool(enabled)
        self._save_ui_prefs()
        self._refresh_ticket_eta()

    def set_live_map_mode(self, device: str, mode: str) -> None:
        key = {"desktop": "desktop_map_mode", "phone": "phone_map_mode"}[device]
        if mode not in MAP_MODES or getattr(self.ui_prefs, key) == mode:
            return
        setattr(self.ui_prefs, key, mode)
        self._save_ui_prefs()
        if device == "desktop":
            self._refresh_live_map_choice()
        if self.phone_mirror.running:
            self.phone_mirror.capture()

    # ---- 区块：载具分类与叠加显示项 ----
    # ---------------- 载具读数只对已确认的飞机显示 ----------------
    def _set_vehicle_kind(self, kind: str) -> None:
        """仅 Player 的 aircraft 类型可开启仪表，与地图分类和战斗模式无关。"""
        if kind in ("air", "ground"):
            self._live_maps.vehicle = kind
        if kind == self._veh_kind:
            return
        self._veh_kind = kind
        # 空帧/换图期间保留飞机限制，直到本人载具重新确认，避免视角突然放大。
        if kind != "unknown":
            self.map_view.set_aircraft_active(kind == "air")
        self._apply_overlay_items()

    def _update_vehicle_kind(self, objs) -> None:
        me = next((o for o in objs if o.is_player), None)
        kind = str(getattr(me, "type", "") or "").lower()
        self._set_vehicle_kind("air" if kind == "aircraft" else
                               "ground" if kind.startswith("ground") else
                               "other" if kind and kind != "unknown" else "unknown")

    def _apply_overlay_items(self) -> None:
        """只恢复飞机偏好；旧地面偏好/auto_by_vehicle 不再绕过飞机限制。"""
        air = self.ui_prefs.overlay_items
        if air is None:
            air = [str(x) for x in (self.cfg.attitude.show or ("attitude",))]
        self.map_view.set_overlay_items(air)
        self.map_view.overlay.set_flight_active(self._veh_kind == "air" and not self._map_locked)
        self._refresh_sidebar_settings()

    def panel_menu_entries(self) -> list[tuple[str, str, bool]]:
        """侧边栏面板设置项；旧 maps 偏好保留兼容，地图库使用独立入口。"""
        return [(k, tr(PANEL_LABELS[k]), self.ui_prefs.visible(k)) for k in self.panels]

    def _set_panel_count(self, key: str, summary: str, count: str, detail: str = "") -> None:
        box = self.panels[key]
        box.set_badge(summary)
        box.header.setToolTip(detail)
        index = self._workspace_tab_indices[key]
        self.workspace_tabs.setTabToolTip(index, "\n".join(filter(None, (box.header.text(), detail))))
        badge = self.workspace_tabs.tabButton(index, QTabBar.ButtonPosition.RightSide)
        if badge.text() != count:
            badge.setText(count)
            badge.adjustSize()
            self.workspace_tabs.updateGeometry()

    def _update_badges(self) -> None:
        """折起来也看得见"刚刚发生了多少事" —— 只挂计数, 不展开面板。"""
        events = self.event_panel.row_count()
        self._set_panel_count("events", tr('{0} 条', events), str(events))
        names = self.roster.display_names()
        if self.roster_panel.alive_only():          # 以面板实际状态为准(而不是偏好副本)
            # 勾了"隐藏已离场"时, 徽章要把"看到几个/总共几个"一起说清, 免得以为列表坏了
            left = sum(1 for n in names if self.roster.status_of(n) == "left")
            visible = len(names) - left
            self._set_panel_count("roster", tr('{0}/{1} 人 · 隐藏离场', visible, len(names)), f"{visible}/{len(names)}")
        else:
            self._set_panel_count("roster", tr('{0} 人', len(names)), str(len(names)))

    # ---- 区块：地图与战局数据更新(Poller 槽) ----
    # ---------------- Poller slots ----------------
    def _on_map(self, img, scene):
        scene = mapimg.resolve_scene(self.data_root, scene)
        self._game_image = (img, scene)
        # 把这一帧和它到达时的 MapInfo 成对存下: 之后取用这一帧时配的就是当时的几何, 不追最新值
        self._game_image_info = self._map_info
        self._live_maps.set_image(img, scene, self._game_image_info)
        if scene is not None and scene != self._game_scene:
            self._on_scene(scene)
        # [后加] 原项目继续缓存并登记 8111 地图
        # 数据链模式统一决定桌面实际显示的底图
        self.link_map.ready = True

        if self.link_map.active:

            self.link_map.sync()

            return
        if self._map_locked:
            return                                # 手动选图(离线规划)中: 别让游戏的图顶掉
        if self._live_maps.current is not None or self.ui_prefs.desktop_map_mode != "follow":
            self._show_preferred_map()
            return
        self._show_game_scene(scene)
        if not self._map_locked:
            self.map_view.set_air_map_active(False)
            self._load_desktop_image(img, self._game_image_info)

    def _load_desktop_image(self, img, info=None):
        self.map_view.set_scene_name(self._scene)
        self.map_view.load_image(img, new_scene=self._display_image_scene != self._scene, map_info=info)
        self._display_image_scene = self._scene
        self._try_activity_fit()              # 对象可能比底图先到，不能只在对象回调里尝试
        self._refresh_context()

    def _show_preferred_map(self):
        # [后加] 数据链模式使用实际显示的目标地图
        # 原项目已有的跨图投影流程会使用此返回值

        if self.link_map and self.link_map.active:
            return self._desktop_live_map
        if self._map_locked:
            return None
        mode = self.ui_prefs.desktop_map_mode
        target = self._live_maps.select(mode, self._veh_kind)
        if target is None:
            if mode != "follow":
                if self._desktop_live_map is not None:
                    self._desktop_live_map.player_trails["desktop"] = self.map_view.player_trail_snapshot()
                if self._scene is not None:
                    self._show_game_scene(None)
                if not self._map_locked:
                    self._desktop_live_map = None
                    self.map_view.set_air_map_active(mode == "air")
                    self.map_view.show_waiting_for_map(tr("等待本局所选地图 · 可在游戏内切图一次"))
            elif self._desktop_live_map is None:
                self.map_view.set_air_map_active(False)
            return None
        if target is not self._desktop_live_map or self._scene != target.scene:
            old = self._desktop_live_map
            geometry_changed = (old is not None and (
                old.kind != target.kind or map_geometry(old.info) != map_geometry(target.info)))
            switched = target.scene != self._scene or geometry_changed
            if switched:
                if old is not None:
                    old.player_trails["desktop"] = self.map_view.player_trail_snapshot()
                self._show_game_scene(target.scene, target.task, force=geometry_changed)
            if self._map_locked:
                return None
            self._desktop_live_map = target
            self.map_view.set_air_map_active(target.kind == "air")
            self._load_desktop_image(target.image, target.info)
            if switched:
                self.map_view.restore_player_trail(target.player_trails.get("desktop"))
        return target

    def _refresh_live_map_choice(self):
        if self._map_locked:
            return
        target = self._show_preferred_map()
        fresh = self._clock() - self._game_objects_at <= LIVE_FRAME_SEC
        if target is not None:
            if target is self._live_maps.current:
                frame = self._game_objects if fresh and self._game_objects_map is target else []
                self._render_game_objects(frame, remember=False)
            else:
                self._render_projected_objects(self._live_maps.projected(target, self._clock(), LIVE_FRAME_SEC))
        elif (
            not (
                self.link_map
                and self.link_map.active
            )
            and self.ui_prefs.desktop_map_mode == "follow"
            and self._game_image
        ):
            image, scene = self._game_image
            self._show_game_scene(scene)
            if not self._map_locked:
                self.map_view.set_air_map_active(False)
                self._load_desktop_image(image, self._game_image_info)
                self._render_game_objects(self._game_objects if fresh else [])

    def _try_activity_fit(self) -> None:
        scene = (
            self.link_map.scene
            if self.link_map and self.link_map.active
            else self._scene
        )

        if (
            self._map_locked
            or scene is None
            or self._display_image_scene != scene
        ):
            return
        # 每个实时帧都可检查：仅出生点/占领区范围改变才实际调整，空帧和缓存不消耗等待。
        if self.map_view.fit_activity_area():
            self._fit_pending = False

    def _on_map_info(self, mi: MapInfo):
        self._map_info = mi
        if mi.valid and mi.hud_type == 1:
            self._live_maps.ground_battle = True
        current = self._live_maps.current
        if (mi.valid and current is not None and mi.hud_type == current.info.hud_type
                and mi.map_generation == current.info.map_generation
                and map_geometry(mi) == map_geometry(current.info)):
            current.info = mi
            self._game_image_info = mi
            # 当前游戏源图与桌面实际显示图一致时
            # 才允许直接更新桌面网格

            if (
                not self._map_locked
                and current is self._desktop_live_map
            ):
                self.map_view.set_map_info(mi)
        if self.link_map and self.link_map.active:
            self.link_map.grid.sync()
        if mi.valid:
            mm = mi.map_min; mM = mi.map_max
            gs = mi.grid_steps
            self.statusBar().showMessage(
                tr('战场 {0:.0f}x{1:.0f}km 网格{2:.0f}km', (mM[0] - mm[0]) * 100, (mM[1] - mm[1]) * 100, gs[0] * 100), 5000)

    def _on_indicators(self, att) -> None:
        """姿态交给叠加层；顺便把 `vehicle`(=/indicators 的 type) 喂给载具识别当"我开的是什么"。

        文案里通常根本没有我自己的载具（除非我参与击杀/被击落），所以本人载具得靠遥测补。
        """
        self.map_view.set_attitude(att)
        if self.roster.set_self_vehicle(getattr(att, "vehicle", None)):
            self._roster_dirty = True

    def _remember_map_kind(self, objs, scene=None) -> None:
        """依据当前地图的可见跑道更新自动分类，手动分类始终优先。"""
        from ..agent import mapimg
        scene = scene or self._scene
        if not scene:
            return
        if not mapimg.map_cache_path(self.data_root, scene).is_file():
            return  # 底图尚未成功下载时，禁止用类型元数据造空目录。
        kind = mapimg.guess_kind(objs)
        if kind == "unknown":
            return
        key = (scene, kind)
        if getattr(self, "_scene_kind", None) == key:
            return                       # 同一局同一张图只判一次, 不做每帧读盘
        mapimg.remember_auto_kind(self.data_root, scene, kind)
        self._scene_kind = key

    def _render_game_objects(self, objs, *, remember=True) -> None:
        """把一帧游戏地图对象画到地图上（含"这一帧没有数据"的三种情形）。

        用户 2026-10-23 报「怎么不显示玩家自己了、还有占领区、出生点」的真机根因：
        游戏在**部署界面 / 阵亡等待界面**对 `/map_obj.json` 返回 **200 + 0 字节**，
        `poller` 里 `r.json()` 抛异常被 `except Exception: pass` 吞掉 ⇒ 这一帧根本没有对象。
        此时:
          1. 有上一帧 ⇒ 保留(淡显), 不清空 —— 至少还看得见自己最后位置和占领区;
          2. 没有上一帧(刚启动/刚换图) ⇒ 用**缓存**的占领区+出生点(淡显), 不让地图空着。
        """
        objs = list(objs or ())

        linked = (
            self.link_map
            and self.link_map.active
        )

        # 数据链模式只有取得匹配的显示目标后
        # 才允许绘制 8111 地图对象

        if (
            self._map_locked
            or (
                linked
                and self._desktop_live_map is None
            )
        ):
            return
        if objs:
            self._cache_display_scene = None
            self.map_view.set_map_objects(objs, ground_battle=self._live_maps.ground_battle)
            self.map_view.resolve_teammate_deaths(self.roster.side_of, self._clock())
            if remember:
                self._remember_map_kind(objs)
                self._remember_statics(objs)
            self._last_live_at = self._clock()
            self._try_activity_fit()
            return
        # 没有实时帧: 上一帧先淡显保留一会儿(阵亡/部署界面常常几秒钟), 但**不能一直留着** ——
        # 几分钟前的敌人图标当实时情报用是误导。超过 STALE_HOLD_SEC 就只留缓存的静态要素。
        fresh_enough = self.map_view.last_objects() and (
            self._clock() - self._last_live_at <= STALE_HOLD_SEC)
        if fresh_enough:
            self.map_view.set_map_objects([])        # 内部: 保留上一帧 + 淡显
            return
        scene = (
            self.link_map.scene
            if linked
            else (
                self._scene
                or self._game_scene
            )
        )
        if scene is not None and self._cache_display_scene == scene:
            return                              # 缓存已显示，不在每个空帧重复读盘/重建
        if self.map_view.last_objects():
            self.map_view.clear_objects()            # 过期的单位/自己被清掉
        cached = mapstatics.load(
            self.data_root,
            scene,
        )

        if linked:

            # 数据链模式不使用历史缓存中的本人位置

            cached = [
                obj
                for obj in cached
                if not obj.is_player
            ]

        self._cache_display_scene = scene
        if cached:
            self.map_view.set_map_objects(cached, record_tracks=False, stale=True)
            self.statusBar().showMessage(tr("暂无实时地图数据：显示缓存的占领区 / 出生点"), 3000)
        else:
            # 连缓存都没有(新图 + 还没在对局里见过实时帧): 至少在视口里说清楚在等什么
            self.map_view.set_map_objects([], record_tracks=False)

    def _render_projected_objects(self, objects):
        if objects is not None and not objects:
            # 一帧有效，但所有对象都在这个底图之外。
            self.map_view.clear_objects()
            self._last_live_at = self._clock()
        else:
            self._render_game_objects(objects, remember=False)

    def _expire_game_objects(self) -> None:
        self._refresh_ticket_eta()
        if self._clock() - self._game_objects_at > LIVE_FRAME_SEC:
            self._set_vehicle_kind("unknown")
        if (not self._map_locked and self._clock() - self._last_live_at > LIVE_FRAME_SEC
                and (self._scene is not None or self.ui_prefs.desktop_map_mode == "follow")):
            self._render_game_objects([])

    def _remember_statics(self, objs, scene=None) -> None:
        """把占领区/出生点/我的位置缓存下来（只有变化时才写盘）。"""
        scene = scene or self._scene or self._game_scene
        if not scene:
            return
        items = mapstatics.extract(objs)
        fp = mapstatics.fingerprint(items)
        if not fp or self._statics_fp.get(scene) == fp:
            return
        try:
            if mapstatics.remember(self.data_root, scene, objs):
                self._statics_fp[scene] = fp
            else:
                self._statics_fp[scene] = fp          # 内容没变(或没有静态要素): 记下指纹别再算
        except OSError:                                # 落盘失败不该影响实时显示
            log.warning("缓存地图静态要素失败: %s", scene, exc_info=True)

    def _on_map_objects(self, objs, checked=True):
        objs = list(objs or ())
        if (objs and self._live_maps.current is None and self._game_image is not None
                and self._game_image_info == self._map_info and self._game_image[1] == self._game_scene):
            self._live_maps.set_image(*self._game_image, self._game_image_info)

            # [后加] 原项目重新登记实时地图后
            # 同步数据链显示目标

            if self.link_map.active and self.link_map.ready:

                self.link_map.sync()

        source = self._live_maps.current
        self._live_maps.observe(objs, checked, self._clock())
        self._game_objects = objs
        self._game_objects_map = source
        self._game_objects_scene = self._game_scene
        self._game_objects_at = self._clock() if objs else -1e9
        ground_hud = self._map_info is not None and self._map_info.hud_type == 1
        if (self._ticket_battle_active and not self.battle.hud_closed and self._game_scene is not None
                and (ground_hud or any(obj.type == "respawn_base_tank" for obj in objs))
                and self._tickets.observe(objs, self._game_objects_at)):
            self._ticket_scene = self._game_scene
            self._refresh_ticket_eta()
        if objs and self._game_scene and self._game_task is None and not self._awaiting_battle_map:
            candidate = task_layout.recognize(objs, self._live_task_catalog())
            if candidate is not None and candidate == self._task_candidate:
                self._game_task = candidate
                if source is not None:
                    source.task = candidate
                self._apply_live_task()
            self._task_candidate = candidate
        self._update_vehicle_kind(objs)           # 必须先判本人载具，再尝试自动放大
        old_target = self._desktop_live_map
        target = self._show_preferred_map()
        display_objects = objs
        if source is not None:
            if objs and checked:
                self._remember_map_kind(objs, source.scene)
                self._remember_statics(objs, source.scene)
            if target is not source:
                display_objects = self._live_maps.projected(target, self._clock(), LIVE_FRAME_SEC)
            if target is source:
                self._render_game_objects(objs, remember=False)
            elif target is not None and (checked or not objs or target is not old_target):
                self._render_projected_objects(display_objects)
        elif (
            not self.link_map.active
            and self.ui_prefs.desktop_map_mode == "follow"
        ):

            self._render_game_objects(objs)
        # 地图上的友/敌单位数: 用来解释"文案识别到的人数"为什么和局内人数不一致
        friend = sum(1 for o in objs if getattr(o, "side", "") == "friend" and o.x is not None)
        enemy = sum(1 for o in objs if getattr(o, "side", "") == "enemy" and o.x is not None)
        self.roster_panel.set_map_counts(friend, enemy)
        if self.battle.hud_closed:
            return
        # 击杀↔图标消失关联的帧 feed: 只数"单位"(口径与 map_view 一致:
        # 排除线段/占领区/出生点/我自己), 友军计数是它的主证据
        def _is_unit(o) -> bool:
            return (o.x is not None and not o.is_segment and not o.is_player
                    and o.type != "capture_zone" and o.icon != "capture_zone"
                    and not o.type.startswith("respawn_base"))
        self._killcorr.feed_frame(
            sum(1 for o in objs if _is_unit(o) and o.side == "friend"),
            sum(1 for o in objs if _is_unit(o) and o.side == "enemy"),
            now=self._clock())
        # 威胁告警①: 附近队友连续阵亡(友方单位图标在我警戒半径内消失)
        # frame_alive: 帧里还有别的对象(比如我自己)时, 友方列表空 = 真没了, 不是打嗝
        if source is not None and target is not source and not checked and objs:
            return  # 投影帧未更新，避免用同一批位置重复判定附近队友变化
        display_objects = display_objects or []
        me_xy = next(((o.x, o.y) for o in display_objects if o.is_player and o.x is not None), None)
        notice = self._nearby.feed(
            [(o.x, o.y, o.type) for o in display_objects if _is_unit(o) and o.side == "friend"],
            me_xy, now=self._clock(), frame_alive=bool(display_objects))
        if notice:
            self._threat_alert(notice)
        if not (self.map_view._area_editor or self.map_view._connect_from):
            self.statusBar().showMessage(tr('对象: {0}', len(objs)), 2000)

    def _refresh_ticket_eta(self) -> None:
        seconds = None
        if (self.ui_prefs.show_ticket_eta and self._ticket_battle_active and not self._map_locked
                and not self._ticket_mission_finished
                and self._ticket_scene is not None and self._ticket_scene == self._game_scene):
            seconds = self._tickets.seconds_left(self._clock())
        self.map_view.set_ticket_eta(seconds)

    def _on_mission_status(self, status: str) -> None:
        if self.battle.mission_status(status):
            self._on_new_battle(self.battle.last_reason)
        if status in FINISHED_MISSION_STATUSES:
            self._ticket_mission_finished = True
            self.map_view.set_ticket_eta(None)
        elif status == "running":
            self._ticket_mission_finished = False
            self._refresh_ticket_eta()

    def _on_hud_events(self, evs, history: bool = False):
        """HUD 文案总入口: 先按对局边界切分, 再依次喂给识别池/票数/连杀告警/事件面板。

        同一批里可能混着上一局的尾巴, battle.scan_hud 给出切点后只处理切点之后的事件。
        history 是启动/长断连后游标归零拿到的历史回放: 只更新 BattleWatcher 基线并按切点
        处理其后的事件, 不能把历史里的旧收尾当成新局边界去清场。
        """
        # 先吸收进 roster 建边, 再分类: 这样同一批里的击杀也能立刻参与阵营染色
        # 边界常落在**批内**(首包混着上一局的尾巴), 所以只吸收切点之后的事件。
        evs = list(evs or ())
        parsed = [parse_line(e.msg) for e in evs]
        rows = []
        for event, line in zip(evs, parsed):
            signal = line.kind if line else ""
            if signal == "quit" and self.roster.is_self_name(line.subject):
                signal = SELF_QUIT
            rows.append((event.time, signal))
        cut, changed = self.battle.scan_hud(rows)
        if changed and not history:
            self._on_new_battle(self.battle.last_reason)
        evs = evs[cut:]
        if not evs:
            return
        if self.roster.absorb_events(evs):
            self._roster_dirty = True
        # 击杀 ↔ 地图图标消失关联(敌我补强): 先记时间锚点, 击杀进队列延迟 ~1.2s 判定
        # (文案到达时击杀后的地图帧还没攒够); 友军少了→受害者是友军, 没少→敌军(用户规则)。
        now = self._clock()
        latest_time = max((float(e.time) for e in evs
                           if getattr(e, "time", None) and isfinite(float(e.time))), default=0.0)
        if latest_time:
            self._killcorr.anchor_hud(latest_time, now)
        track_deaths = self.map_view.settings.teammate_deaths and not self._map_locked
        streaks_enabled = self.ui_prefs.rampage_alerts
        streak_inputs: list[tuple[float, CombatEvent]] = []
        for e, ev in zip(evs, parsed[cut:]):
            if ev is None:
                continue
            timestamp = float(getattr(e, "time", 0.0) or 0.0)
            if track_deaths and (name := ev.player_death_name):
                self.map_view.queue_teammate_death(name, timestamp, now - (latest_time - timestamp))
            if ev.kind == "award" and ev.award_streak and streaks_enabled:
                streak_inputs.append((timestamp, ev))
            if self._ticket_battle_active:
                if ev.kind == "kill" and ev.is_pair and ev.victim_is_player:
                    self._tickets.record_death(ev.victim, timestamp)
                elif ev.kind == "crashed":
                    self._tickets.record_death(ev.subject, timestamp)
            if ev.kind != "kill" or not ev.is_pair:
                continue
            dk = (normalize_key(ev.actor), normalize_key(ev.victim), timestamp)
            if dk in self._corr_seen:
                continue                        # 真机同一次击杀会发两条文案
            self._corr_seen.add(dk)
            if ev.is_player_pair:
                self._pending_kills.append((ev, timestamp, 0))
            if streaks_enabled:
                streak_inputs.append((timestamp, ev))
        if track_deaths:
            self.map_view.resolve_teammate_deaths(self.roster.side_of, now)
        self._tickets.resolve_deaths(self.roster.side_of)
        self._refresh_ticket_eta()
        # 按局内时间合并两个来源。同秒先吃击杀，再消化对应嘉奖。
        for timestamp, ev in sorted(streak_inputs, key=lambda item: (item[0], item[1].kind == "award")):
            if ev.kind == "award":
                notice = self._rampage.feed_award(ev.subject, ev.subject_vehicle, ev.award_name,
                                                  ev.award_streak, timestamp)
            else:
                notice = self._rampage.feed_kill(ev.actor, ev.actor_vehicle, ev.victim, timestamp)
            if notice:
                self._threat_alert(notice)
        if self._pending_kills:
            QTimer.singleShot(1200, self._flush_kill_judgments)
        items, rings = build_feed(evs, self.roster, self.map_view.settings, seen=self._feed_seen)
        if len(self._feed_seen) > 1000:
            # 去重 id 集合会随对局一直涨: 超 1000 只留最近 500 个, 控制内存又不影响近期去重
            self._feed_seen = set(sorted(self._feed_seen)[-500:])
        if items:
            self.event_panel.add_items(items)
        # 交战车型速览(悬浮窗): 我打人/人打我且**未死亡**的伤害文案(重创/引燃/击伤…), 带对方车型
        if self._combat_overlay is not None and self.ui_prefs.combat_overlay_rows:
            for it in items:
                if it.kind == "damage" and it.category in ("self_action", "self_victim"):
                    self._combat_overlay.add_damage(it)
        by_id = {it.id: it for it in items}
        for e in (() if self._map_locked else rings):
            it = by_id.get(getattr(e, "id", 0))
            self.map_view.mark_my_death(it.display if it else tr("我被击落"))
        self._announce(self.alerts.on_feed(items))
        self._update_badges()                   # 面板折着也要能看见"又来了几条"

    def _flush_kill_judgments(self) -> None:
        """延迟判定队列: 等击杀后的地图帧到位再做关联, 判出的阵营钉进 roster(图染色优先)。

        证据不足(None)时最多重试 2 次(地图帧可能滞后); 试完仍不足就放弃 —— 宁可不钉也不错钉。
        """
        if not self._pending_kills:
            return
        now = self._clock()
        pending, self._pending_kills = self._pending_kills, []
        retry = False
        for ev, t, attempts in pending:
            side = self._killcorr.judge_kill(t, now=now)
            if side == "friend":                            # 友军图标 −1: 受害者是友军
                self.roster.pin_camp(ev.victim, 1)
                self.roster.pin_camp(ev.actor, -1)
                self._roster_dirty = True
            elif side == "enemy":                           # 友军没少: 受害者是敌军
                self.roster.pin_camp(ev.victim, -1)
                self.roster.pin_camp(ev.actor, 1)
                self._roster_dirty = True
            elif attempts < 2:
                self._pending_kills.append((ev, t, attempts + 1))
                retry = True
        if not self._map_locked:
            self.map_view.resolve_teammate_deaths(self.roster.side_of, now)
        self._tickets.resolve_deaths(self.roster.side_of)
        self._refresh_ticket_eta()
        if retry:
            QTimer.singleShot(1200, self._flush_kill_judgments)

    def _on_state(self, st):
        if not st or not st.get("valid"):
            self._set_vehicle_kind("unknown")
        self.map_view.set_telemetry(parse_state(st))
        self._announce(self.alerts.on_state(st))

    def _announce(self, reasons) -> None:
        """告警落地: 只显示在状态栏（提示音已按用户要求彻底移除，不留开关）。"""
        for msg in reasons or ():
            self.statusBar().showMessage(f"⚠ {msg}", 6000)
            log.info("告警: %s", msg)

    # ---- 区块：载具识别、事件与连接状态 ----
    # ---------------- 载具识别(仅本局) ----------------
    def _tick_roster(self):
        if self._roster_dirty:
            self._roster_dirty = False
            self.roster_panel.set_roster(self.roster, self.cfg.identity.my_nick)
            self.nickname_label.set_title(tr('我：{0}', self.roster.self_display_name()) if self.cfg.identity.my_nick else tr("未设置游戏昵称"))
            self._update_badges()

    def _fresh_roster(self) -> None:
        translator = getattr(self, "_chat_translator", None)
        if translator is not None:
            translator.reset()
        if self._combat_overlay is not None:
            self._combat_overlay.clear()
        mirror = getattr(self, "phone_mirror", None)
        if mirror is not None and mirror.running:
            mirror.bus.reset_battle()
        self.roster = Roster(my_nick=self.cfg.identity.my_nick)
        # 击杀↔图标关联也随之一并清空(本局内存, 不跨局)
        self._killcorr.reset()
        self._pending_kills.clear()
        self._corr_seen.clear()
        # 威胁告警同理: 死亡帧史/连杀史/冷却全部归零(本局内存, 不跨局)
        self._nearby.reset()
        self._rampage.reset()
        self._roster_dirty = False
        self.roster_panel.set_roster(self.roster, self.cfg.identity.my_nick)
        self.nickname_label.set_title(tr('我：{0}', self.roster.self_display_name()) if self.cfg.identity.my_nick else tr("未设置游戏昵称"))
        self._update_badges()

    def _export_roster(self):
        """只导出人读的 txt(识别结果不再落盘累积)。"""
        try:
            self.roster_dir.mkdir(parents=True, exist_ok=True)
            out = self.roster_dir / "roster_latest.txt"
            out.write_text(self.roster.to_text(), encoding="utf-8")
            self.statusBar().showMessage(tr('已导出 {0}', out), 8000)
            QMessageBox.information(self, tr("导出本局载具识别"), str(out))
        except Exception:
            log.exception(tr("导出失败"))

    def _clear_roster(self):
        if QMessageBox.question(self, tr("确认"), tr("清空本局的载具识别？（不影响标点方案）")) != QMessageBox.Yes:
            return
        self._fresh_roster()

    def _on_connection(self, online: bool) -> None:
        """连接状态变化: 断线即清成"无数据/未知载具", 重连按对局边界处理(客户端可能重启过)。

        边界判定必须走 battle.connection 的去抖: 8111 偶发瞬断, 直接当换局会把识别池整池清掉。
        """
        self._online = bool(online)
        self.map_view.set_online(self._online)
        if self.battle.connection(online):
            # 重连=客户端可能重启, time/id 空间都会重来 => 按边界处理(需持续离线超过去抖窗口)
            self._awaiting_battle_map = True
            self._on_new_battle(self.battle.last_reason)
        if not self._online:
            # [后加] 自动地图进入等待，手动地图继续保留
            self.link_map.lost()

            self._live_maps.observe(
                [],
                False,
                self._clock(),
            )
            self._ticket_battle_active = False
            self.map_view.set_ticket_eta(None)
            self._set_vehicle_kind("unknown")
            if self._scene is not None or self.ui_prefs.desktop_map_mode == "follow":
                self._render_game_objects([])
            self.statusBar().showMessage(
                tr("未连接到战雷战术接口(localhost:8111)。请在游戏设置中开启 Live 战术接口。"), 0)

    def _on_scene(self, scene):
        scene = mapimg.resolve_scene(self.data_root, scene)
        if scene != self._game_scene:
            self._game_task = self._task_candidate = None
            self.map_view.set_ticket_eta(None)
        self._game_scene = scene
        # 两张不同几何的图可以属于同一局，场景切换不会清空识别池。
        self.battle.scene_changed(scene)
        if self._map_info is None and self.ui_prefs.desktop_map_mode == "follow":
            self._set_vehicle_kind("unknown")
            self._show_game_scene(scene, self._game_task)

    def _show_game_scene(self, scene, task=None, *, force=False):
        """切到指定游戏场景: 重置轨迹/活动区/告警史, 载入该图方案并按任务范围过滤。

        force=True 用于"场景号没变但地图几何变了"(换图 generation)的情况, 仍需重走重置。
        """
        if self._map_locked or (scene == self._scene and not force):
            return
        if self._keep_active_plan():
            return
        self._scene = scene
        self._display_image_scene = None
        self._cache_display_scene = None
        self.map_view.set_scene_name(scene)
        self.map_view.clear_map_grid()
        # 换图: 清空轨迹与事件标记(视为全新对局/重连)
        self.map_view.on_reconnect()
        self._nearby.reset()
        # 换图后清除旧活动区，等新地图对象到达后按当前模式定位。
        self.map_view.reset_fit_lock()
        self._fit_pending = True
        # 换图后若是**部署/阵亡界面**(/map_obj 返回 0 字节), 也要先把这张图缓存的
        # 占领区与出生点画出来, 否则刚启动时整张图只有一个底图(用户 2026-10-23 报的现象)
        if scene is not None:
            self._render_game_objects([])
        # 加载该场景方案库
        self._schemes = markers_store.load_schemes(self.data_root, scene) if scene else []
        self._set_task_scope(task)

    # ---- 区块：地图库整理与离线选图 ----
    # ---------------- 地图库: 离线选图 / 规划 (用户 2026-10-12) ----------------
    @mapimg.synchronized
    def maintain_map_library(self) -> dict:
        """触发一次地图库整理(同图去重/合并), 返回 {"merged", "removed", "pending"}。

        已有后台任务在跑就直接报 pending(不重入); 极小缓存同步做完, 否则交给单线程执行器,
        由 _finish_library_scan 轮询取回 —— 扫描线程只算文件, 不碰 Qt 对象。
        @mapimg.synchronized 负责把主线程与后台扫描的库操作串行化。
        """
        self._startup_library_timer.stop()
        empty = {"merged": [], "removed": []}
        if self._library_future is not None:
            return {**empty, "pending": True}
        snapshot = mapimg.library_snapshot(self.data_root)
        if snapshot == self._library_clean:
            return empty
        # 很小的缓存可立即完成。正常底图的解码和全库比对由单个后台任务负责。
        if len(snapshot) <= 4 and sum(size for _, size, _ in snapshot) <= 65536:
            try:
                report = self._apply_library_scan(snapshot, mapimg.matching_pairs(snapshot))
                if report is not None:
                    return report
            except OSError:
                pass  # 文件在读取中改动或暂时不可读，交给后台检查并报告。
        self._library_scan_snapshot = snapshot
        self._library_future = self._library_executor.submit(mapimg.matching_pairs, snapshot, self._library_cancel)
        self._library_timer.start()
        return {**empty, "pending": True}

    def _finish_library_scan(self):
        """100ms 定时器轮询: 后台扫描完成后把结果落到库, 并只刷新"已经打开过"的库页面。"""
        future = self._library_future
        if future is None or not future.done():
            return
        self._library_timer.stop()
        self._library_future = None
        snapshot = self._library_scan_snapshot
        try:
            neighbors = future.result()
            report = self._apply_library_scan(snapshot, neighbors)
        except OSError:
            if snapshot == mapimg.library_snapshot(self.data_root):
                log.exception(tr("读取地图库失败，已保留来源，下次刷新重试"))
                self._library_notify = False
                self.statusBar().showMessage(tr("部分底图读取失败，可刷新地图库重试"), 5000)
                return
            report = None
        if report is None:
            report = self.maintain_map_library()
            if report.get("pending"):
                return
        if report["merged"] or report["removed"]:
            if "library" in self.sidebar_pages:
                self.sidebar_pages["library"].editor._reload(report)
        if self._library_notify:
            self._library_notify = False
            merged = sum(len(names) for _, names in report["merged"])
            self.statusBar().showMessage(tr('地图库整理完成 · 合并 {0} 张 · 清理 {1} 张', merged, len(report['removed'])), 5000)

    def _apply_library_scan(self, snapshot, neighbors):
        """把匹配结果写回库(合并/清理), 换名后同步重绑内存中引用旧场景号的地方。

        返回 None 表示扫描期间库已被改动(快照对不上), 调用方据此决定是否重扫。
        """
        report = mapimg.apply_library_scan(self.data_root, snapshot, neighbors)
        if report is None:
            return None
        if not neighbors and all(size for _, size, _ in snapshot):
            # 全库无重复且每张底图都可读, 才记"干净快照": 下次内容不变可直接早退, 不再全量比对
            self._library_clean = snapshot
        else:
            self._library_clean = None
        mapping = {source: keep for keep, sources in report["merged"] for source in sources}
        if not mapping:
            return report
        self._rebind_map_scenes(mapping)
        return report

    def _rebind_map_scenes(self, mapping: dict[str, str]) -> None:
        if self._game_scene in mapping or self._game_scene in mapping.values():
            self._task_catalog_scene = None
        self._game_scene = mapping.get(self._game_scene, self._game_scene)
        self._game_objects_scene = mapping.get(self._game_objects_scene, self._game_objects_scene)
        self._display_image_scene = mapping.get(self._display_image_scene, self._display_image_scene)
        self._live_maps.rebind(mapping)
        if self._game_image is not None:
            image, scene = self._game_image
            self._game_image = (image, mapping.get(scene, scene))
        for scene in {*mapping, *mapping.values()}:
            self._statics_fp.pop(scene, None)
        self._cache_display_scene = None
        if self._scene in mapping or self._scene in mapping.values():
            previous_id = self._current.id if self._current else None
            self._scene = mapping.get(self._scene, self._scene)
            self.map_view.set_scene_name(self._scene)
            self._schemes = markers_store.load_schemes(self.data_root, self._scene)
            self._current = next((scheme for scheme in self._visible_schemes() if scheme.id == previous_id),
                                 self._default_scheme())
            self.map_view.set_scheme(self._current)
            self._refresh_scheme_list()

    def open_map_library(self) -> None:
        """在右侧栏进入地图库编辑状态，不再弹独立窗口。"""
        if self.link_map.active:

            self.link_map.enter_library()

        self._map_locked = True
        self.map_view.clear_map_grid()
        self._set_planning_view(True)
        self.sidebar_pages["library"].editor.select_displayed_task()
        self._refresh_scheme_list()
        self.statusBar().showMessage(tr("地图库"), 3000)

    def _keep_active_plan(self) -> bool:
        if self._map_locked or not self.map_view.has_active_plan_edit():
            return False
        self.open_map_library()
        self.map_view.on_reconnect()
        return True

    def choose_map(self, scene: str, layout_index: int = 0) -> None:
        """手动选一张图来规划: 用缓存底图(没有就给网格画布), 载入它的方案, 并**锁住**不跟随游戏。"""
        from PySide6.QtGui import QImage
        from ..agent import mapimg
        from .map_library import offline_canvas

        self._map_locked = True
        self._scene = scene
        self.map_view.set_air_map_active(False)
        self.map_view.set_scene_name(scene)
        self.map_view.on_reconnect()               # 清掉上一张图的轨迹/事件标记
        self.map_view.reset_fit_lock()

        base = mapimg.map_cache_path(self.data_root, scene)
        img = QImage(str(base)) if base.is_file() else QImage()
        note = ""
        if img.isNull():
            img = offline_canvas(scene)            # 没底图也能先摆标点
            note = tr(" · 无底图")
        self.map_view.load_image(img)
        self.map_view.fit_whole_map()              # 离线编辑应从整图开始，不继承上一张任务的缩放

        self._schemes = markers_store.load_schemes(self.data_root, scene)
        self.map_view.clear_objects()      # 离线规划图不显示游戏实时对象(与"空帧"区分, 见 clear_objects)
        self._set_planning_view(True)
        self.statusBar().showMessage(
            tr('离线规划：{0}{1}', map_name(scene), note), 3000)
        self.show_public_layout(layout_index)
        self.sidebar_pages["library"].editor.select_displayed_task()

    def show_public_layout(self, index: int) -> None:
        """公开简报布局仅用于离线规划，阵营按任务中的两方显示。"""
        if not self._map_locked:
            return
        layouts = mapimg.read_meta(self.data_root, self._scene).get("public_layouts", [])
        self.map_view.set_task_crop(None)
        if not 0 <= index < len(layouts):
            self.map_view.clear_objects()
            self._set_task_scope(None)
            return
        from ..agent.mapobj import parse_map_objects
        layout = layouts[index]
        self.map_view.set_task_crop(layout.get("crop_bounds"))
        self._set_task_scope(task_layout.prepare(layouts)[index])
        self.map_view.clear_objects()
        objects = parse_map_objects(layout.get("objects", []))
        if objects:
            self.map_view.set_map_objects(objects, record_tracks=False, public_layout=True)
        self.statusBar().showMessage(tr('离线规划：{0} · {1} · 蓝/红为任务双方',
                                        map_name(self._scene), mission_name(layout["name"])), 10000)

    def follow_game_map(self) -> None:
        """恢复最近收到的游戏地图，不必等待游戏下一次换图。"""
        self._end_edit_if_active()
        self._map_locked = False
        self._set_planning_view(False)

        # [后加] 返回数据链地图，保留之前的手动图和侧偏好
        if self.link_map.active:

            self.link_map.resume()

            return

        self._desktop_live_map = None
        if self._live_maps.current is not None or self.ui_prefs.desktop_map_mode != "follow":
            if self._live_maps.select(self.ui_prefs.desktop_map_mode, self._veh_kind) is not None:
                self._scene = None  # 即使仍是同图，也重新载入战局方案和任务
            self._refresh_live_map_choice()
            return
        if self._game_scene is not None:
            self._scene = None  # 同图编辑过后也重新载入游戏方案，结束连续编辑模式
            self._on_scene(self._game_scene)
        else:
            self._set_task_scope(None)
        if self._game_image is not None:
            image, scene = self._game_image
            if scene == self._game_scene:
                self._on_map(image, scene)
        if self._game_objects_scene == self._game_scene:
            fresh = self._clock() - self._game_objects_at <= LIVE_FRAME_SEC
            objs = self._game_objects if fresh else []
            self._update_vehicle_kind(objs)
            self._render_game_objects(objs)
        self.statusBar().showMessage(tr("已切回跟随游戏地图") if self._game_image else
                                     tr("已切回跟随游戏，等待游戏地图数据"), 5000)

    def _set_planning_view(self, on: bool) -> None:
        """编辑地图库时用完整侧栏，顶部导航一直保留。"""
        self._library_mode = bool(on)
        self._refresh_ticket_eta()
        self.map_view.refresh_annotation_proximity()
        if on:
            self.map_view.clear_fire_control_guides()
        self._apply_overlay_items()
        page = "library" if on else "live"
        if self._sidebar_page != page:
            self._show_sidebar(page)
        self._sync_right_visibility()

    @mapimg.synchronized
    def rename_map(self, old: str, new: str) -> bool:
        """地图库改名: 改磁盘目录后, 把内存里所有引用旧场景号的状态重新绑到新名字上。"""
        old, new = (old or "").strip(), (new or "").strip()
        if not old or not new or mapimg.scene_path(self.data_root, old) == mapimg.scene_path(self.data_root, new):
            return False
        try:
            mapimg.rename_map_data(self.data_root, old, new)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr("重命名地图"), tr('改名失败：{0}', exc))
            return False
        self._rebind_map_scenes({old: new})
        if "library" in self.sidebar_pages:
            self.sidebar_pages["library"].refresh()
        self.statusBar().showMessage(tr('地图已重命名：{0} → {1}', old, new), 5000)
        return True

    # ---- 区块：战局边界与实时任务识别 ----
    def _on_new_battle(self, reason: str = "") -> None:
        """统一重置本局状态，并记录清空原因。"""
        self._radio_alerts.clear()
        if self.battle.hud_closed:
            self._awaiting_battle_map = True
            self._keep_active_plan()
        self._set_vehicle_kind("unknown")
        if not self._awaiting_battle_map:
            self._reset_game_task()
        self._tickets.reset()
        self._ticket_scene = None
        self.map_view.set_ticket_eta(None)
        # 新局恢复临时暂停的自动放大，并保留已选的跟随玩家模式。
        self.map_view.reset_fit_lock()
        self._fit_pending = True
        self._live_maps = LiveMaps()
        self._desktop_live_map = None
        self._game_objects = []
        self._game_objects_map = None
        self._game_objects_scene = None
        self._game_objects_at = -1e9
        self._last_live_at = -1e9
        self._cache_display_scene = None
        if not self._map_locked:
            self.map_view.clear_map_grid()
            self.map_view.on_reconnect()           # 轨迹、死亡环及旧单位不能跨局
            if self.ui_prefs.desktop_map_mode != "follow":
                self._show_preferred_map()
        # [后加] 清除上一局的数据链显示和冻结帧
        self.link_map.lost(boundary=True)
        why = reason or self.battle.last_reason or tr("未记录原因")
        line = f"#{self.battle.battle_id} {why}"
        self.clear_log.append(line)
        if len(self.clear_log) > 50:
            del self.clear_log[:-50]
        self.event_panel.clear_feed()
        self._feed_seen.clear()
        self.alerts.reset()
        self._fresh_roster()
        message = (tr("本局已清空 · {0}", why) if self.battle.hud_closed
                   else tr('新一局开始（第 {0} 局）· {1}', self.battle.battle_id, why))
        self.statusBar().showMessage(message, 8000)
        log.info("清空识别池: %s", line)
        try:
            p = self.data_root / "diagnostic" / "clears.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open("a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        except OSError:
            pass                                # 诊断日志不该影响主流程

    def _maybe_show_unconnected(self):
        # 简单提示: 若 1.5s 后仍离线, 给状态栏提示
        QTimer.singleShot(1500, self._check_online)

    def _check_online(self):
        if not getattr(self, "_online", False):
            self.statusBar().showMessage(tr("未连接到战雷战术接口(localhost:8111)。请在游戏设置中开启 Live 战术接口。"), 0)

    # ---------------- Scheme ops ----------------
    def _live_task_catalog(self):
        """本局地图的公开任务目录; 按场景缓存, 只有换图才重读 meta 并 prepare。"""
        if self._task_catalog_scene != self._game_scene:
            layouts = mapimg.read_meta(self.data_root, self._game_scene).get("public_layouts", [])
            self._task_catalog = task_layout.prepare(layouts)
            self._task_catalog_scene = self._game_scene
        return self._task_catalog

    def _reset_game_task(self):
        self._game_task = self._task_candidate = None
        self._apply_live_task()

    def _apply_live_task(self) -> None:
        """把本局任务写进实时地图并同步为当前方案作用域; 正在编辑时先转去地图库, 不打断用户。"""
        if self._live_maps.current is not None:
            self._live_maps.current.task = self._game_task
            if self._scene != self._game_scene:
                return
        if not self._map_locked and self._task != self._game_task and not self._keep_active_plan():
            self._set_task_scope(self._game_task)

    def _choose_live_task(self):
        """弹窗手动指定本局任务; 弹窗期间若换图/换局, 关闭后丢弃选择。"""
        context = (self._game_scene, self.battle.battle_id)
        tasks = {task.id: task for task in self._live_task_catalog() if task is not None}
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("本局任务"))
        dialog.resize(460, 140)
        body = QVBoxLayout(dialog)
        mode_combo = task_mode_combo()
        body.addWidget(mode_combo)
        choices = QComboBox()
        choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        body.addWidget(choices)

        def filter_choices():
            previous = choices.currentData()
            mode = mode_combo.currentData()
            choices.clear()
            choices.addItem(tr("自动识别"), None)
            for task in tasks.values():
                if mode == "all" or mode in task.modes:
                    label = f"{task_choice_name(task)}（{task.id}）"
                    choices.addItem(label, task.id)
                    choices.setItemData(choices.count() - 1, label, Qt.ItemDataRole.ToolTipRole)
            choices.setCurrentIndex(max(0, choices.findData(previous)))

        filter_choices()
        if self._game_task is not None:
            choices.setCurrentIndex(max(0, choices.findData(self._game_task.id)))
        mode_combo.currentIndexChanged.connect(filter_choices)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr("确定"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("取消"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addWidget(buttons)
        ok = dialog.exec() == QDialog.DialogCode.Accepted
        choice = choices.currentData()
        dialog.deleteLater()
        # 弹窗是阻塞的: 期间可能换图/换局或进入离线规划, 上下文不一致就丢弃这次选择
        if ok and not self._map_locked and context == (self._game_scene, self.battle.battle_id):
            self._game_task = tasks.get(choice)
            self._task_candidate = None
            self._set_task_scope(self._game_task)

    def _visible_schemes(self):
        """当前任务可见的方案: 通用方案(不绑任务) + 绑定了本任务的方案。"""
        ids = self._task.ids if self._task else set()
        return [scheme for scheme in self._schemes if not scheme.task_ids or not ids.isdisjoint(scheme.task_ids)]

    def _default_scheme(self):
        """切换任务时的默认方案: 优先选了绑定了该任务的, 否则第一个可见方案。"""
        schemes = self._visible_schemes()
        if self._task:
            match = next((scheme for scheme in schemes if scheme.task_ids), None)
            if match is not None:
                return match
        return schemes[0] if schemes else None

    def _set_task_scope(self, task):
        """切换任务作用域: 重置选中方案并刷新列表与地图上的标点。"""
        self._task = task
        self._current = self._default_scheme()
        self.map_view.set_scheme(self._current)
        self._refresh_scheme_list()

    def _bind_current_task(self):
        """把当前方案绑定到一个/多个任务(弹窗勾选); 写盘失败则回滚, 界面不显示磁盘上没有的状态。"""
        scheme = self._current
        scene = self._scene
        if scheme is None or scene is None:
            return
        layouts = mapimg.read_meta(self.data_root, scene).get("public_layouts", [])
        tasks = {task.id: task for task in task_layout.prepare(layouts) if task is not None}
        if not tasks:
            return
        old = set(scheme.task_ids)
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("绑定任务"))
        dialog.resize(460, 440)
        body = QVBoxLayout(dialog)
        hint = QLabel(tr("勾选要共用此方案的任务。全部取消勾选则设为地图通用方案。"))
        hint.setWordWrap(True)
        body.addWidget(hint)
        mode_combo = task_mode_combo()
        body.addWidget(mode_combo)
        task_list = QListWidget()
        task_list.setWordWrap(True)
        body.addWidget(task_list)
        known = set().union(*(task.ids for task in tasks.values()))
        current_id = self._task.id if self._task else None
        rows = []
        for task in tasks.values():
            bound_ids = old.intersection(task.ids)
            checked = bool(bound_ids) if old else task.id == current_id
            rows.append((task_choice_name(task), bound_ids or {task.id}, checked, task.modes))
        rows.extend((tr('已不可用的任务（{0}）', key), {key}, True, {"other"}) for key in sorted(old - known))
        mode_role = Qt.ItemDataRole.UserRole + 1
        for name, ids, checked, modes in rows:
            item = QListWidgetItem(name, task_list)
            item.setData(Qt.ItemDataRole.UserRole, sorted(ids))
            item.setData(mode_role, sorted(modes))
            item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)

        def filter_tasks():
            mode = mode_combo.currentData()
            for index in range(task_list.count()):
                item = task_list.item(index)
                item.setHidden(mode != "all" and mode not in item.data(mode_role))

        mode_combo.currentIndexChanged.connect(filter_tasks)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText(tr("保存绑定"))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("取消"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addWidget(buttons)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        if not accepted or self._scene != scene or not any(item is scheme for item in self._schemes):
            return
        selected = set()
        for index in range(task_list.count()):
            item = task_list.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                selected.update(item.data(Qt.ItemDataRole.UserRole))
        if selected == old:
            return
        previous = scheme.task_ids
        scheme.task_ids = sorted(selected)
        if not self.persist_schemes():
            # 落盘失败回滚绑定: 内存里不能留磁盘上不存在的状态
            scheme.task_ids = previous
            self._refresh_scheme_list()
        elif self._current is scheme and scheme not in self._visible_schemes():
            self._set_task_scope(self._task)

    # ---- 区块：方案列表、标点列表与右键菜单 ----
    def _refresh_scheme_list(self):
        """重建方案列表并高亮当前方案(不触发切换)。"""
        self._known_scheme_ids = {scheme.id for scheme in self._schemes}
        # 重建期间阻断 currentItemChanged: 否则 clear() 会触发一次假的"切换方案"
        self.scheme_list.blockSignals(True)
        self.scheme_list.clear()
        visible = self._visible_schemes()
        for s in visible:
            name = s.name + (tr(" · 已绑定任务") if s.task_ids else "")
            it = QListWidgetItem(name)
            it.setData(Qt.ItemDataRole.UserRole, s.id)
            self.scheme_list.addItem(it)
            active = s is self._current
            holder = QWidget()
            holder.setObjectName("schemeRow")
            holder.setProperty("active", active)
            holder.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
            holder.setAutoFillBackground(True)
            holder.setToolTip(name)
            layout = QHBoxLayout(holder)
            layout.setContentsMargins(4, 0, 4, 0)
            label = ElidedLabel(name)
            label.setObjectName("schemeRowName")
            label.setProperty("active", active)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(label, 1)
            check = QCheckBox()
            check.setToolTip(tr("叠加显示此方案"))
            check.setAccessibleName(tr("叠加显示此方案") + " " + s.name)
            check.setChecked(active or s.id in self._shown_schemes)
            check.setEnabled(not active)
            check.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            check.toggled.connect(lambda checked, sid=s.id: self._toggle_reference(sid, checked))
            layout.addWidget(check)
            self.scheme_list.setItemWidget(it, holder)
        if self._current:
            idx = next((i for i, s in enumerate(visible) if s.id == self._current.id), -1)
            if idx >= 0:
                self.scheme_list.setCurrentRow(idx)
        self.scheme_list.blockSignals(False)
        self._refresh_references()
        self.scheme_list.setVisible(bool(visible))
        self.scheme_empty.setVisible(not visible)
        self.scheme_empty.setText(tr("暂无方案") if self._scene else tr("等待地图"))
        self.scheme_actions["new"].setEnabled(self._scene is not None)
        for key in ("rename", "delete"):
            self.scheme_actions[key].setEnabled(self._current is not None)
        bind = self.scheme_actions["bind"]
        self.export_scheme_button.setEnabled(bool(self._current and (self._current.markers or self._current.areas)))
        catalog = self._live_task_catalog() if not self._map_locked and self._game_scene else []
        bind.setEnabled(self._current is not None and (self._task is not None or any(catalog)))
        self.scheme_task.setVisible(self._task is not None or bool(catalog))
        self.scheme_task.setEnabled(not self._map_locked and bool(catalog))
        self.scheme_task.setText(mission_name(self._task.name) if self._task else tr("任务未确认 · 手动选择…"))
        task_hint = mission_name(self._task.name) if self._task else tr("任务未确认")
        if catalog:
            task_hint += tr("\n点击可手动选择本局任务")
        self.scheme_task.setToolTip(task_hint)
        shown, total = len(visible), len(self._schemes)
        if shown < total:
            detail = tr("部分方案绑定到其他任务。切换任务可查看。")
            self._set_panel_count("schemes", tr('显示 {0}/{1} 套', shown, total), f"{shown}/{total}", detail)
        else:
            detail = ""
            self._set_panel_count("schemes", tr('{0} 套', shown), str(shown))
        self.scheme_visibility_hint.setText(detail)
        self.scheme_visibility_hint.setVisible(bool(detail))
        self._refresh_marker_list()
        self._refresh_context()

    def _on_scheme_clicked(self, item: QListWidgetItem, _previous=None):
        """点方案列表里的某一项即切换(用户要求: 点击列表即可切换)。"""
        if item is None:
            return
        sid = item.data(Qt.ItemDataRole.UserRole)
        s = next((x for x in self._schemes if x.id == sid), None)
        if s is None or (self._current is not None and s.id == self._current.id):
            return
        self._current = s
        self.map_view.set_scheme(s)
        self._refresh_scheme_list()
        self.statusBar().showMessage(tr('已切换到方案「{0}」', s.name), 3000)

    def _refresh_marker_list(self):
        """按当前方案的标点/区域重建列表; QSignalBlocker 保证重建过程不触发选中回调。"""
        with QSignalBlocker(self.marker_list):
            self.marker_list.clear()
            if self._current:
                for marker in self._current.markers:
                    name = tr(MARKER_TYPES.get(marker.type, MARKER_TYPES["custom"])[0])
                    self._add_scheme_entry(f"[{name}] {marker.label or tr('(无标签)')}", "marker", marker.id)
                for number, area in enumerate(self._current.areas, 1):
                    self._add_scheme_entry(f"[{tr(AREA_TYPES[area.type])}] {number}", "area", area.id)
        has_entries = self.marker_list.count() > 0
        self.marker_list_label.setVisible(self._current is not None)
        self.marker_list.setVisible(has_entries)
        self.marker_list_label.setText(tr("标点与区域") if has_entries else tr("暂无标点或区域"))
        if not self._current:
            return
        self._on_map_selection_changed()
        scheme = self._current
        self.statusBar().showMessage(tr('场景: {0} | 方案: {1} | 标点 {2} | 连线 {3} | 区域 {4}', self._scene or '?', scheme.name, len(scheme.markers), len(scheme.paths), len(scheme.areas)), 0)

    def _add_scheme_entry(self, label, kind, entry_id):
        item = QListWidgetItem(label)
        item.setData(Qt.ItemDataRole.UserRole, entry_id)
        item.setData(Qt.ItemDataRole.UserRole + 1, kind)
        self.marker_list.addItem(item)

    def _scheme_entry_item(self, entry):
        if entry is None:
            return None
        items = (self.map_view._area_items if entry.data(Qt.ItemDataRole.UserRole + 1) == "area"
                 else self.map_view._marker_items)
        return items.get(entry.data(Qt.ItemDataRole.UserRole))

    def _area_list_menu(self, pos):
        entry = self.marker_list.itemAt(pos)
        item = self._scheme_entry_item(entry)
        if isinstance(item, AreaItem) and not self.map_view._area_editor:
            self.marker_list.setCurrentItem(entry)
            menu = AimMenu(self.marker_list)
            self.map_view.add_area_actions(menu, item.area)
            menu.exec(self.marker_list.viewport().mapToGlobal(pos))
            menu.deleteLater()

    def _on_marker_selected(self):
        # 列表 → 地图单向同步; 阻断 scene 的 selectionChanged, 否则会绕回 _on_map_selection_changed 形成回环
        with QSignalBlocker(self.map_view._scene):
            self.map_view._scene.clearSelection()
            for entry in self.marker_list.selectedItems():
                graphic = self._scheme_entry_item(entry)
                if graphic is not None:
                    graphic.setSelected(True)

    def _on_map_selection_changed(self):
        selected = set(self.map_view._scene.selectedItems())
        with QSignalBlocker(self.marker_list):
            first = -1
            for row in range(self.marker_list.count()):
                entry = self.marker_list.item(row)
                match = self._scheme_entry_item(entry) in selected
                entry.setSelected(match)
                if match and first < 0:
                    first = row
            self.marker_list.setCurrentRow(first, QItemSelectionModel.SelectionFlag.NoUpdate)

    def _toggle_reference(self, sid, checked):
        if checked:
            self._shown_schemes.add(sid)
        else:
            self._shown_schemes.discard(sid)
        self._refresh_references()

    def _refresh_references(self):
        self.map_view.set_references([s for s in self._visible_schemes()
                                      if s is not self._current and s.id in self._shown_schemes])

    def _scheme_menu(self, pos):
        item = self.scheme_list.itemAt(pos)
        if item is None:
            return
        source = next(s for s in self._schemes if s.id == item.data(Qt.ItemDataRole.UserRole))
        menu = QMenu(self.scheme_list)
        targets = menu.addMenu(tr("合并到方案"))
        for scheme in self._schemes:
            if scheme is not source:
                targets.addAction(scheme.name, lambda checked=False, dest=scheme: self.map_view.apply_group(dest, source))
        # 没有其他方案可合并、或源方案没有标点/区域时置灰
        targets.setEnabled(bool(targets.actions()) and bool(source.markers or source.areas))
        menu.exec(self.scheme_list.viewport().mapToGlobal(pos))
        menu.deleteLater()

    # ---- 区块：方案编辑、导入导出与持久化 ----
    @mapimg.synchronized
    def _undo_edit(self):
        """撤销: 区域编辑器里未提交的编辑先交给编辑器自己撤, 否则按保存历史回滚上一次落盘。

        回滚前先核对磁盘与内存是否仍停在"撤销点之后"; 对不上就拒绝, 不覆盖别人的新改动。
        """
        editor = self.map_view._area_editor
        if editor is not None:
            editor.undo()
            return
        index = next((i for i in reversed(range(len(self._undo_history)))
                      if self._undo_history[i][0] == self._scene), None)
        if index is None:
            return
        scene, before, after = self._undo_history[index]
        try:
            path = markers_store.scheme_file(self.data_root, scene)
            stored = markers_store.read_schemes(path) if path.exists() else []
            records = {s.id: s.to_dict() for s in stored}
            local = {s.id: s.to_dict() for s in self._schemes}
            if any(records.get(k) != value or local.get(k) != value for k, value in after.items()):
                self.statusBar().showMessage(tr("方案已变更，无法撤回这次编辑"), 4000)
                return
            for key, value in before.items():
                if value is None:
                    records.pop(key, None)
                else:
                    records[key] = value
            restored = [Scheme.from_dict(r) for r in records.values()]
            markers_store.save_schemes(self.data_root, scene, restored)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, tr("方案未保存"), str(exc))
            return
        del self._undo_history[index]
        current_id = self._current.id if self._current else None
        self._schemes = restored
        self._current = next((s for s in self._visible_schemes() if s.id == current_id), self._default_scheme())
        self.map_view.set_scheme(self._current)
        self._refresh_scheme_list()
        self.statusBar().showMessage(tr("已撤回上一次编辑"), 3000)

    def _on_marker_dbl(self, it):
        gi = self._scheme_entry_item(it)
        if gi is not None and not self.map_view._area_editor:
            self.map_view.user_adjusted_view()
            self.map_view.centerOn(gi)

    def _new_scheme(self):
        if self._scene is None:
            self.statusBar().showMessage(tr("请先进入游戏地图或在地图库选择地图，再新建方案"), 5000)
            return
        context = (self._scene, self._task)
        name, ok = QInputDialog.getText(self, tr("新建方案"), tr("方案名:"))
        if not ok or context != (self._scene, self._task):
            return
        self.create_scheme_for(self._scene or "_unknown", name or tr("未命名方案"))

    def _rename_current(self):
        scheme = self._current
        if not scheme:
            QMessageBox.information(self, tr("提示"), tr("请先选择方案。")); return
        name, ok = QInputDialog.getText(self, tr("重命名方案"), tr("方案名:"), text=scheme.name)
        if ok and name and self._current is scheme:
            scheme.name = name
            self.persist_schemes()
            self._refresh_scheme_list()

    def _delete_current(self):
        scheme = self._current
        if not scheme:
            return
        if (QMessageBox.question(self, tr("确认"), tr('删除方案 [{0}]?', scheme.name)) != QMessageBox.Yes
                or self._current is not scheme):
            return
        previous = list(self._schemes)
        self._schemes = [s for s in self._schemes if s.id != self._current.id]
        if not self.persist_schemes():
            # 写盘失败就恢复原列表: 不能出现"内存里删了、磁盘上还在"
            self._schemes = previous
            return
        self._current = self._default_scheme()
        self.map_view.set_scheme(self._current)
        self._refresh_scheme_list()

    # ---------------- Public helpers for children ----------------
    def _export_scheme(self, *, chinese=False):
        if self._current is None:
            return
        from ..store.share_code import EXTENDED_PREFIX, encode
        try:
            code = encode(self._current, chinese=chinese)
        except ValueError as exc:
            QMessageBox.warning(self, tr("无法生成分享码"), str(exc))
            return
        QApplication.clipboard().setText(code)
        hint = (tr("汉字短码已复制 · 请用支持 WT5 的终端导入") if chinese else
                tr("分享码已复制 · 请用支持 WT4 的终端导入") if code.startswith(EXTENDED_PREFIX) else
                tr("分享码已复制，可粘贴发送给他人"))
        self.statusBar().showMessage(hint, 5000)

    def _import_scheme(self):
        from .share_scheme import ImportSchemeDialog
        dialog = ImportSchemeDialog(self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.saved_scheme is not None:
            scheme = dialog.saved_scheme
            self.choose_map(scheme.scene)
            # choose_map reloads the stored objects; activate that same instance for editing.
            imported = next(item for item in self._schemes if item.id == scheme.id)
            self.choose_scheme_for(scheme.scene, imported)
            hint = tr(" · 请通过「绑定任务…」为出生区选择对应任务") if any(a.type == "rally" for a in scheme.areas) else ""
            self.statusBar().showMessage(tr('已导入新方案「{0}」{1}', scheme.name, hint), 8000)
        dialog.deleteLater()

    @mapimg.synchronized
    def save_imported_scheme(self, scheme):
        scene = mapimg.resolve_scene(self.data_root, scheme.scene)
        if not mapimg.map_cache_path(self.data_root, scene).is_file():
            raise ValueError(tr("所选地图已移除，请重新选择地图并预览"))
        if self._scene == scene and self.persist_schemes() is False:
            raise ValueError(tr("当前方案尚未成功保存"))
        path = markers_store.scheme_file(self.data_root, scene)
        schemes = markers_store.read_schemes(path) if path.exists() else []
        if any(item.id == scheme.id for item in schemes):
            raise ValueError(tr("这份预览已经保存，请重新预览后再导入"))
        scheme.scene = scene
        markers_store.save_schemes(self.data_root, scene, [*schemes, scheme])

    def persist_schemes(self):
        """把内存中的方案写回磁盘(先与磁盘合并); 失败时弹窗并返回 False, 窗口里的编辑保留。"""
        if self._scene is None:
            return False
        try:
            canonical, schemes = self._write_current_schemes()
        except (OSError, ValueError) as exc:
            log.warning("方案未保存，保留现有文件: %s", exc)
            QMessageBox.warning(self, tr("方案未保存"), tr('{0}\n当前编辑仍留在窗口中，请先恢复文件后再保存。', exc))
            return False
        self._schemes = schemes
        if canonical != self._scene:
            self._scene = canonical
            self.map_view.set_scene_name(canonical)
        self._refresh_scheme_list()
        return True

    @mapimg.synchronized
    def _write_current_schemes(self):
        """合并磁盘与内存后写盘并记一条撤销历史; 返回(规范化场景号, 实际写回的方案列表)。"""
        canonical = mapimg.resolve_scene(self.data_root, self._scene)
        local = {scheme.id: scheme for scheme in self._schemes}
        # Keep schemes moved here by map maintenance while honoring local deletions.
        stored = markers_store.load_schemes(self.data_root, canonical)
        # 只接收"本次会话没见过的"外部方案(如库整理搬过来的): 本地删掉的不复活, 本地改过的以内存为准
        combined = {scheme.id: scheme for scheme in stored
                    if scheme.id not in self._known_scheme_ids or scheme.id in local}
        combined.update(local)
        schemes = list(combined.values())
        previous_scenes = [scheme.scene for scheme in schemes]
        for scheme in schemes:
            scheme.scene = canonical
        try:
            markers_store.save_schemes(self.data_root, canonical, schemes)
        except (OSError, ValueError):
            for scheme, previous in zip(schemes, previous_scenes):
                scheme.scene = previous
            raise
        before = {s.id: s.to_dict() for s in stored}
        after = {s.id: s.to_dict() for s in schemes}
        changed = [k for k in dict.fromkeys([*before, *after]) if before.get(k) != after.get(k)]
        if changed:
            self._undo_history.append((canonical, {k: before.get(k) for k in changed},
                                       {k: after.get(k) for k in changed}))
        return canonical, schemes

    def new_scheme(self, name: str):
        self.create_scheme_for(self._scene or "_unknown", name)

    def create_scheme_for(self, scene: str | None, name: str):
        s = Scheme.fresh(scene or "_unknown", name)
        # 若 fly-by: 当前 _scene 已是该 scene 则同步加入并激活
        if scene == self._scene or (scene == "_unknown" and self._scene):
            if self._task:
                s.task_ids = [self._task.id]
            self._schemes.append(s)
            self._current = s
            self.map_view.set_scheme(s)
            self.persist_schemes()
            self._refresh_scheme_list()
        else:
            # 写入目标地图的方案库, 但不切换
            others = markers_store.load_schemes(self.data_root, scene)
            others.append(s)
            markers_store.save_schemes(self.data_root, scene, others)
            QMessageBox.information(self, tr("提示"), tr('已为地图 [{0}] 新建方案 [{1}]。', scene, name))

    def choose_scheme_for(self, scene: str | None, scheme: Scheme | None):
        if scheme is not None and scheme.task_ids and (scene != self._scene or scheme not in self._visible_schemes()):
            return
        # 来自 picker 的应用
        if scene != self._scene:
            # 切换到目标场景(罕见: 重命名后)
            self._scene = scene
            self.map_view.set_scene_name(scene)
            self._schemes = markers_store.load_schemes(self.data_root, scene)
        self._current = scheme
        self.map_view.set_scheme(scheme)
        self._refresh_scheme_list()

    def rename_scene(self, old: str, new: str) -> bool:
        return self.rename_map(old, new)

    def _open_picker(self):
        from .scheme_picker import SchemePicker
        dlg = SchemePicker(self, self._scene or "_unknown", self._visible_schemes(), self)
        dlg.exec()

    # ---- 区块：关闭清理 ----
    # ---------------- shutdown ----------------
    def closeEvent(self, e):
        """关闭顺序: 先停后台(轮询/翻译/手机镜像), 确认 QThread 真的退出后再销毁窗口。

        QThread 还在跑时销毁会崩, 所以 poller/翻译没停下就 ignore, 250ms 后重试一次 close。
        """
        if self.update_button is not None and not self.update_button.can_close():
            e.ignore()
            QTimer.singleShot(400, self.close)
            return
        self._flush_ui_prefs()
        self.link_map.timer.stop()
        self.link_map.follow.reset()
        self._startup_library_timer.stop()
        self._library_timer.stop()
        self._library_cancel.set()
        # 库比对可能很慢: 先置取消标志, 再取消未开始的任务, 但不等已开始的(阻塞退出)
        self._library_executor.shutdown(wait=False, cancel_futures=True)
        self.phone_mirror.stop()
        self._roster_timer.stop()
        self.poller.stop()
        self._chat_translator.stop()
        if not self._chat_translator.wait(100):
            e.ignore()
            QTimer.singleShot(250, self.close)
            return
        if not self.poller.wait(3000):
            e.ignore()                         # 请求尚在结束时不销毁仍工作的 QThread
            QTimer.singleShot(250, self.close)
            return
        if self._combat_overlay is not None:
            self._combat_overlay.close()
        super().closeEvent(e)
