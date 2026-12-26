"""右侧栏内的设置页，开关始终从实际状态同步。

三种页面(由构造参数 section 选择):
  panels  —— 窗口布局、界面语言、战斗提示开关、显示哪些面板
  vehicle —— 姿态仪样式 + 载具读数分组(仅飞机显示, 见 overlay.AIR_ONLY)
  map     —— 战局地图模式、视角/缩放、警戒圈、轨迹与地图标记
同步机制: _check() 只把控件接到 setter; 真实状态以 window / ui_prefs / map_view 为准,
  refresh() 再用 QSignalBlocker 静默回填 —— 回填不许反过来触发 setter。
被谁调用: MainWindow 切到右栏这一页时构造, 切页或状态变化后调 refresh()。
"""
from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QGroupBox, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from ..agent.fitting import ACTIVITY_FILL_RANGE, FOLLOW_ZOOM_RANGE
from ..agent.live_maps import MAP_MODES
from ..agent.uiprefs import WINDOW_LAYOUTS
from ..i18n import LANGUAGES, tr
from .overlay import ITEM_LABELS


def map_mode_combo(window, device):
    """桌面/手机共用的"地图模式"下拉(follow / ground / air)。

    device 只决定读写哪个偏好字段(desktop_map_mode / phone_map_mode);
    选择后交给 window.set_live_map_mode() 落盘并刷新地图。
    """
    combo = QComboBox()
    for mode, label in MAP_MODES.items():
        combo.addItem(tr(label), mode)
    combo.setCurrentIndex(combo.findData(getattr(window.ui_prefs, f"{device}_map_mode")))
    combo.currentIndexChanged.connect(lambda _: window.set_live_map_mode(device, combo.currentData()))
    return combo


class SidebarSettings(QScrollArea):
    """右侧栏的单页设置(整页可滚动)。"""

    def __init__(self, win, section):
        """按 section 建页; win 是 MainWindow, 所有 setter 都从它上面取。"""
        super().__init__()
        self.win = win
        self.section = section
        self.checks = {}
        self.bindings = {}
        self.setWidgetResizable(True)
        body = QWidget()
        self.setWidget(body)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(12)
        # ---- 页面标题 ----
        titles = {"panels": tr("侧边栏面板"), "map": tr("地图显示"), "vehicle": tr("载具状态显示")}
        title = QLabel(titles[section])
        title.setProperty("pageTitle", True)
        layout.addWidget(title)
        if section == "vehicle":
            self.hint = QLabel()
            self.hint.setProperty("muted", True)
            layout.addWidget(self.hint)
        mv = win.map_view          # 地图视图: map / vehicle 两页大量直接读写它
        # ---- panels: 窗口布局 / 界面语言 / 战斗提示 / 显示的面板 ----
        if section == "panels":
            display = self._group(layout, tr("窗口布局"))
            self.layout_combo = QComboBox()
            self.layout_combo.setAccessibleName(tr("窗口布局"))
            for key, label in WINDOW_LAYOUTS.items():
                self.layout_combo.addItem(tr(label), key)
            self.layout_combo.setCurrentIndex(self.layout_combo.findData(win.ui_prefs.window_layout))
            self.layout_combo.currentIndexChanged.connect(
                lambda: win.set_window_layout(self.layout_combo.currentData()))
            display.addWidget(self.layout_combo)
            languages = self._group(layout, tr("界面语言"), tr("重启终端后生效。"))
            self.language_combo = QComboBox()
            self.language_combo.setObjectName("interfaceLanguage")
            self.language_combo.setAccessibleName(tr("语言"))
            for code, label in LANGUAGES:
                self.language_combo.addItem(label, code)
            self.language_combo.setCurrentIndex(self.language_combo.findData(win.ui_prefs.language))
            self.language_combo.currentIndexChanged.connect(self._set_language)
            languages.addWidget(self.language_combo)
            combat = self._group(layout, tr("战斗提示"))
            self._check(combat, "rampage_alerts", tr("连杀提示"),
                        lambda: win.ui_prefs.rampage_alerts, win.set_rampage_alerts)
            self._check(combat, "nearby_death_popup", tr("附近队友阵亡弹窗"),
                        lambda: win.ui_prefs.nearby_death_popup, win.set_nearby_death_popup)
            self._check(combat, "combat_overlay_rows", tr("交战车型悬浮提示"),
                        lambda: win.ui_prefs.combat_overlay_rows, win.set_combat_overlay_rows)
            self._check(combat, "chat_translation", tr("非中文聊天免费翻译"),
                        lambda: win.ui_prefs.chat_translation, win.set_chat_translation)
            translation_note = QLabel(tr("自动选择可用服务，仅发送非中文聊天正文。免费接口有额度或限流限制。"))
            translation_note.setWordWrap(True)
            translation_note.setProperty("muted", True)
            combat.addWidget(translation_note)
            self.translation_status = QLabel()
            self.translation_status.setWordWrap(True)
            combat.addWidget(self.translation_status)
            group = self._group(layout, tr("显示的面板"))
            for key, label, _visible in win.panel_menu_entries():
                # lambda 用 k=key 把当前 key 绑成默认参数: 否则循环结束后所有回调都指向最后一个 key
                self._check(group, key, label,
                            lambda k=key: win.ui_prefs.visible(k),
                            lambda on, k=key: win._set_panel_visible(k, on))
        # ---- vehicle: 姿态仪样式 + 载具读数(按 姿态与导航/速度与高度/动力与连接 分组) ----
        elif section == "vehicle":
            group = self._group(layout, tr("姿态仪样式"))
            self.attitude_style = QComboBox()
            self.attitude_style.addItem(tr("地平线倾斜（原样式）"), False)
            self.attitude_style.addItem(tr("飞机倾斜（地平线水平）"), True)
            self.attitude_style.currentIndexChanged.connect(
                lambda _index: win.set_attitude_aircraft_tilt(self.attitude_style.currentData()))
            group.addWidget(self.attitude_style)
            for name, keys in ((tr("姿态与导航"), ("attitude", "heading", "aoa", "aos", "ny", "roll_rate")),
                               (tr("速度与高度"), ("ias", "tas", "mach", "alt", "vario")),
                               (tr("动力与连接"), ("throttle", "fuel", "conn"))):
                group = self._group(layout, name)
                # 同上: k=key 固定当前循环变量
                for key in keys:
                    self._check(group, key, tr(ITEM_LABELS[key]), lambda k=key: mv.overlay.is_on(k),
                                lambda on, k=key: self._vehicle(k, on))
        # ---- map: 战局信息 / 视角 / 警戒圈 / 轨迹与地图标记 ----
        else:
            group = self._group(layout, tr("战局信息"))
            self._check(group, "show_ticket_eta", tr("显示预计结束时间"),
                        lambda: win.ui_prefs.show_ticket_eta, win.set_ticket_eta_visible)
            self.map_mode = map_mode_combo(win, "desktop")
            self._field(group, tr("战局地图"), self.map_mode)
            self.map_note = QLabel(
                "数据链已接管，请使用「地图设置」"
            )
            self.map_note.setWordWrap(True)
            group.addWidget(self.map_note)

            # 视角互斥由地图处理，回填时区分已保存的选择和当前生效的布局。
            group = self._group(layout, tr("视角"))
            self._check(group, "fixed_crop", tr("固定裁切"), mv.fixed_crop_enabled, mv.set_fixed_crop)
            self.checks["fixed_crop"].setToolTip(tr("按游戏地图的实际范围和每格米数裁切，保留边缘的不完整网格。"))
            self._check(group, "activity_fit", tr("自动放大地图"),
                        mv.activity_fit_enabled, lambda on: self._fit(on))
            self.activity_fill_spin = QSpinBox()
            self.activity_fill_spin.setRange(*(round(limit * 100) for limit in ACTIVITY_FILL_RANGE))
            self.activity_fill_spin.setSuffix("%")
            self.activity_fill_spin.setValue(round(mv.activity_fill * 100))
            self.activity_fill_spin.setToolTip(tr("任务范围占可视正方形边长的比例。数值越大，地图放得越近。"))
            self.activity_fill_spin.valueChanged.connect(lambda percent: win.set_activity_fill(percent / 100))
            self._field(group, tr("自动放大比例"), self.activity_fill_spin)
            self._check(group, "activity_edge_pan", tr("靠近边缘时平移"),
                        lambda: win.ui_prefs.activity_edge_pan, win.set_activity_edge_pan)
            self.checks["activity_edge_pan"].setToolTip(
                tr("自动放大地图时，玩家靠近视口边缘便平移地图，保持当前放大比例。"))

            self._check(group, "follow_player", tr("跟随玩家"), lambda: mv.settings.follow_player,
                        mv.set_follow_player)
            self.follow_zoom_spin = QDoubleSpinBox()
            self.follow_zoom_spin.setDecimals(1)
            self.follow_zoom_spin.setRange(*FOLLOW_ZOOM_RANGE)
            self.follow_zoom_spin.setSingleStep(0.1)
            self.follow_zoom_spin.setSuffix("×")
            self.follow_zoom_spin.setValue(mv.follow_zoom)
            self.follow_zoom_spin.valueChanged.connect(win.set_follow_zoom)
            self._field(group, tr("跟随玩家放大比例"), self.follow_zoom_spin)
            self.follow_note = QLabel(tr("数据链模式已停用 8111 跟随。请在「玩家设置」中开启跟随。"))
            self.follow_note.setWordWrap(True)
            group.addWidget(self.follow_note)

            whole = QPushButton(tr("查看整张地图"))
            whole.clicked.connect(mv.show_whole_map)
            group.addWidget(whole)

            # 警戒圈: 该半径同时用于"附近队友阵亡"告警判定(见 agent/threatwatch)
            group = self._group(layout, tr("警戒圈"))
            self._check(group, "guard_circle", tr("显示警戒圈"),
                        lambda: mv.settings.guard_circle, win._on_guard_circle)
            self.guard_ratio_spin = QSpinBox()
            self.guard_ratio_spin.setRange(1, 50)
            self.guard_ratio_spin.setSuffix("%")
            self.guard_ratio_spin.setValue(round(mv._guard_ratio * 100))
            self.guard_ratio_spin.setToolTip(tr("警戒半径占可视区边长的比例，同时用于附近队友阵亡告警。"))
            self.guard_ratio_spin.valueChanged.connect(lambda percent: win._on_guard_radius(percent / 100))
            self._field(group, tr("警戒比例"), self.guard_ratio_spin)

            # 轨迹与地图标记: 这些开关直接写 map_view.settings(不落 ui_prefs)
            group = self._group(layout, tr("轨迹与地图标记"))
            labels = {
                "player_trail": tr("玩家轨迹"),
                "teammate_trails": tr("队友轨迹"), "teammate_deaths": tr("队友死亡标记"),
                "own_deaths": tr("我被击落"),
            }
            for key, label in labels.items():
                # k=key 同样是修正闭包捕获
                self._check(group, key, label, lambda k=key: bool(getattr(mv.settings, k)),
                            lambda on, k=key: win.set_map_display_option(k, on))
            self._check(group, "teammate_heading", tr("队友方向环"),
                        lambda: mv.settings.teammate_heading, win.set_teammate_heading)
            clear = QPushButton(tr("清除轨迹与事件标记"))
            clear.clicked.connect(mv.clear_trail)
            layout.addWidget(clear)
        layout.addStretch(1)      # 内容不满一屏时把剩余空间留白, 控件不被拉高
        self.refresh()            # 建完立刻按真实状态回填一次

    @staticmethod
    def _group(layout, title, hint=None):
        """新建一个 QGroupBox 挂到 layout, 返回其内部布局; hint 是标题下的灰色说明。"""
        box = QGroupBox(title)
        inner = QVBoxLayout(box)
        inner.setContentsMargins(10, 18, 10, 10)
        inner.setSpacing(8)
        if hint:
            label = QLabel(hint)
            label.setWordWrap(True)
            label.setProperty("muted", True)
            inner.addWidget(label)
        layout.addWidget(box)
        return inner

    def _check(self, layout, key, label, getter, setter):
        """注册一个复选框: 勾选 → setter(on); refresh() 时用 getter() 回填。

        key 同时是 checks / bindings 的字典键, 供 refresh() 批量回填。
        """
        check = QCheckBox(label)
        check.toggled.connect(setter)
        self.checks[key] = check
        self.bindings[key] = getter
        layout.addWidget(check)

    @staticmethod
    def _field(layout, title, editor):
        """一行"左标签 + 右编辑器"; 顺手建立 buddy 关联与无障碍名。"""
        row = QHBoxLayout()
        label = QLabel(title)
        label.setBuddy(editor)
        editor.setAccessibleName(title)
        row.addWidget(label)
        row.addStretch(1)
        row.addWidget(editor)
        layout.addLayout(row)

    def refresh(self):
        """把界面回填到真实状态(不产生副作用)。

        每个控件都套 QSignalBlocker: 否则 setChecked / setCurrentIndex 会触发 setter,
        刷新时反向写配置, 甚至形成"刷新 → 写 → 再刷新"的循环。
        activity_fit 额外处理: 空战图或驾驶飞机时不可用, 要置灰并说明原因。
        """
        if hasattr(self, "map_mode"):
            on = self.win.dma_mode.enabled
            self.map_mode.setEnabled(not on)
            self.map_note.setVisible(on)
            self.follow_note.setVisible(on)
            self.checks["follow_player"].setEnabled(not on)
            self.follow_zoom_spin.setEnabled(not on)
            self.follow_zoom_spin.setToolTip(self.follow_note.text() if on else
                                             tr("相对整图视角的放大倍数。1.0× 为整图大小。"))
            self.checks["activity_edge_pan"].setEnabled(not self.win.map_view.link_follow_active())
        if hasattr(self, "translation_status"):
            self.translation_status.setText(self.win._chat_status if self.win.ui_prefs.chat_translation
                                            else tr("已关闭"))
        if self.section == "vehicle":
            self.hint.setText(tr("已显示") if self.win.map_view.overlay.flight_active else tr("已隐藏 · 仅限飞机"))
            blocker = QSignalBlocker(self.attitude_style)
            self.attitude_style.setCurrentIndex(1 if self.win.map_view.overlay.aircraft_tilt else 0)
            del blocker          # 析构即解除阻塞, 尽早释放
        for key, check in self.checks.items():
            blocker = QSignalBlocker(check)
            check.setChecked(bool(self.bindings[key]()))
            if key == "activity_fit":
                view = self.win.map_view
                available = view.activity_fit_available()
                check.setEnabled(available)
                check.setToolTip("" if available else
                                 tr("显示空战地图时停用" if view.air_map_active else "驾驶飞机时停用"))
            del blocker

    def _vehicle(self, key, on):
        """载具读数开关: 只在状态真的不同才切换, 避免重复重绘。"""
        mv = self.win.map_view
        if mv.overlay.is_on(key) != on:
            mv._toggle_overlay(key)

    def _set_language(self):
        """切换界面语言; 失败时把下拉回退, 不给用户"已切换"的假状态。"""
        if not self.win.set_interface_language(self.language_combo.currentData()):
            with QSignalBlocker(self.language_combo):
                self.language_combo.setCurrentIndex(
                    self.language_combo.findData(self.win.ui_prefs.language))

    def _fit(self, on):
        """自动放大开关; 只在状态真的变化时切换(切换成本是一次视口重算)。"""
        mv = self.win.map_view
        if mv.activity_fit_enabled() != on:
            mv.toggle_activity_fit()
