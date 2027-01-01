"""数据链桌面地图。游戏场景负责采集，桌面目标负责显示。"""

from dataclasses import replace

from PySide6.QtCore import (
    QObject,
    Qt,
    QEvent,
    QTimer,
)

from PySide6.QtGui import (
    QKeySequence,
    QShortcut,
)

from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QTextEdit,
    QPlainTextEdit,
    QAbstractSpinBox,
    QComboBox,
)

from ...agent.live_maps import (
    LiveMap,
    map_geometry,
)

from ...agent.mapinfo import MapInfo

from .map_catalog import Catalog, SIDES

from .map_hotkey import (
    CONFLICTS,
    DEFAULT,
    FORMAT,
    key_text,
    allow_key,
)

from .map_grid import MapGrid
from .map_layer import Layer
from .player_follow import PlayerFollow
from .player_layer import PlayerLayer
from .map_page import PairButton


class LinkMap(QObject):

    def __init__(self, win):
        super().__init__(win)

        self.w = win
        self.v = win.map_view

        self.cat = Catalog(win)

        # 数据链绘制模式
        self.full = win.ui_prefs.dma_full

        # 自动、固定陆战、固定空战
        self.prefer = win.ui_prefs.dma_side

        # 手动指定地图只在本次运行期间有效
        self.manual = None

        # 当前是否已经收到有效游戏底图
        self.ready = False

        self.page = None

        # 当前实际显示的地图
        self.scene = None
        self.entry = None
        self.other = None

        self.key = None
        self.image_id = None

        # 数据链玩家共享状态
        # 由 MainWindow 在构建玩家列表时创建

        self.directory = win.dma_players

        self.directory.changed.connect(
            self.v.viewport().update
        )

        self.layer = Layer(self.v)
        self.grid = MapGrid(self)

        self.button = PairButton(self)

        # 主窗口已经完成 _wire
        # 记录原有标点快捷键，供启用和恢复使用

        self.plan_keys = [
            s
            for s in win.findChildren(QShortcut)
            if s.key().toString(FORMAT) in CONFLICTS
        ]

        # 加载地图切换快捷键

        seq = QKeySequence.fromString(
            win.ui_prefs.dma_hotkey,
            FORMAT,
        )

        self.hotkey = key_text(seq) or DEFAULT

        self.shortcut = QShortcut(
            QKeySequence(self.hotkey),
            win,
        )

        self.shortcut.setAutoRepeat(False)
        self.shortcut.setEnabled(False)

        self.shortcut.activated.connect(
            self.swap
        )

        QApplication.instance().focusChanged.connect(
            self.update_shortcut
        )

        # 数据链绘制刷新

        self.timer = QTimer(self)

        self.timer.timeout.connect(
            self.tick
        )

        # 只有主窗口地图接入此控制器

        # 数据链玩家设置、信息显示与快捷键

        self.player = PlayerLayer(self)
        self.follow = PlayerFollow(self)

        self.v.link = self

        self.v.installEventFilter(self)
        self.v.viewport().installEventFilter(self)

        win.dma_mode.switch.toggled.connect(
            self.switch
        )

    # --------------------------------------------------
    # 基本状态
    # --------------------------------------------------

    @property
    def active(self):

        return (
            self.w.dma_mode.enabled
            and not self.w._map_locked
        )

    @property
    def title(self):

        if self.entry:
            return self.entry.title

        return "等待地图"

    # --------------------------------------------------
    # 刷新
    # --------------------------------------------------

    def tick(self):
        """用同一帧刷新数据链玩家目录、地图、位置动画和跟随视角。"""

        if self.active:

            # 每次刷新只从网络层读取一次快照

            s = self.w.dma_mode.net.get_latest_snapshot()

            # 玩家目录先接受快照
            # 即使当前地图没有坐标，也能正常更新玩家名单

            epoch = self.directory.epoch
            frame = self.directory.accept(s)
            if self.directory.epoch != epoch:
                self.follow.reset()

            # 地图和玩家列表使用同一份快照

            self.layer.update(
                frame,
                self.entry,
                self.full,
            )

            # 再同步当前快照中的本人身份

            self.player.sync()

            # 先建立图标的位置过渡，再让视角使用同一条路径

            self.layer.sync_motion(
                self.player
            )

            self.follow.sync(has_snapshot=frame is not None)

    def refresh(self):

        if self.page is not None:
            self.page.sync()

        self.w._refresh_context()

    def pin_overlays(self):
        """保持悬浮按钮和中断提示的位置。"""

        self.button.place()
        self.layer.place_note()

        if self.active and (
            self.layer.opt["edge"]
            or self.player.live
        ):

            self.v.viewport().update()

    # --------------------------------------------------
    # 快捷键及悬浮按钮
    # --------------------------------------------------

    def update_shortcut(self, *_):

        focus = QApplication.focusWidget()

        editing = isinstance(
            focus,
            (
                QLineEdit,
                QTextEdit,
                QPlainTextEdit,
                QAbstractSpinBox,
            ),
        ) or (
            isinstance(focus, QComboBox)
            and focus.isEditable()
        )

        self.shortcut.setEnabled(
            bool(
                self.active
                and self.other
                and not editing
            )
        )

    def update_button(self):

        if self.other:

            other = self.cat.get(self.other)

            self.button.setText(
                "切至" + SIDES[other.side] + "图"
            )

            self.button.setToolTip(
                f"{other.title} · {self.hotkey}"
            )

            self.button.place()
            self.button.raise_()

        self.button.setVisible(
            bool(self.other and self.active)
        )

        self.update_shortcut()

    def set_hotkey(self, value):

        if not value or value == self.hotkey:
            return

        # 地图切换键与玩家信息键禁止共用
        # 恢复地图快捷键默认值时同样执行检查

        if not allow_key(
            self.w,
            value,
            self.player.opt["hotkey_key"],
        ):

            return

        self.hotkey = value

        self.shortcut.setKey(
            QKeySequence.fromString(
                value,
                FORMAT,
            )
        )

        self.w.ui_prefs.dma_hotkey = value
        self.w.sync_view_controls()

        self.w._save_ui_prefs()

        self.update_button()
        self.refresh()

    # --------------------------------------------------
    # 标点方案管理
    # --------------------------------------------------

    def enable_plans(self, enabled):
        """数据链实战期间暂停标点方案功能。"""

        panel = self.w.panels["schemes"]

        panel.setEnabled(enabled)

        panel.setToolTip(
            ""
            if enabled
            else "数据链实战地图暂停标点编辑，请进入地图库编辑"
        )

        for shortcut in self.plan_keys:
            shortcut.setEnabled(enabled)

        if enabled:

            self.v.set_scheme(
                self.w._current
            )

            self.w._refresh_references()

        else:

            self.v.set_scheme(None)
            self.v.set_references([])

    # --------------------------------------------------
    # 进入、退出及离线规划
    # --------------------------------------------------

    def cancel_pan(self):

        self.v._pan_position = None
        self.v._select_origin = None

        self.v._band.hide()

        self.v.viewport().unsetCursor()

    def pause(self):
        """暂停数据链地图并恢复原项目功能。"""

        self.w._flush_ui_prefs()
        self.timer.stop()
        self.follow.reset()

        self.cancel_pan()

        self.layer.reset()

        # 停止玩家快捷键和展示圈
        # 恢复进入数据链之前的鼠标跟踪状态

        self.player.sync()

        self.button.hide()

        self.shortcut.setEnabled(False)

        self.scene = None
        self.entry = None
        self.other = None

        self.key = None
        self.image_id = None

        self.w._desktop_live_map = None
        self.w._display_image_scene = None
        self.w._cache_display_scene = None

        self.v.hide_8111 = False

        self.v.on_reconnect()
        self.v.clear_map_grid()
        self.v.reset_fit_lock()

        self.v.set_air_map_active(False)

        self.enable_plans(True)

    def enter_library(self):
        """进入原项目离线地图库。"""

        w = self.w

        w._map_locked = True

        if not self.timer.isActive():
            return

        self.pause()

        if (
            self.ready
            and w._game_image
            and w._game_image[1] == w._scene
        ):

            self.v.load_image(
                w._game_image[0],
                new_scene=True,
            )

            self.v.fit_whole_map()

        else:

            self.v.show_waiting_for_map(
                "请选择规划地图"
            )

        self.refresh()

    def switch(self, on):
        """数据链总开关。"""

        w = self.w

        # 同步数据链玩家列表显隐

        w._sync_workspace_panels()

        # 仅在交还视角时处理冲突，临时使用裁切不应清掉原跟随选择。
        if not on and self.v.fixed_crop and self.v.settings.follow_player:
            self.v.set_follow_player(False)

        w._refresh_sidebar_settings()

        if w._map_locked:
            return

        if on:

            self.resume()

            return

        self.pause()

        if self.ready:

            w._refresh_live_map_choice()

        else:

            w._show_game_scene(None)

            self.v.show_waiting_for_map(
                "等待游戏地图"
            )

        self.refresh()

    def resume(self):
        """启动或恢复数据链地图。"""

        if (
            not self.active
            or self.w._keep_active_plan()
        ):
            return

        self.enable_plans(False)

        self.v.hide_8111 = self.full

        self.timer.start(100)

        if self.follow.active:
            self.follow.sync_view()

        self.sync(force=True)

    def set_mode(self, index):
        """切换完全数据链模式和 8111 模式。"""

        if not self.active:
            return

        if self.full == (index == 0):
            return

        self.full = index == 0

        self.layer.set_mode(self.full)

        self.w.ui_prefs.dma_full = self.full

        self.w._save_ui_prefs()

        self.v.hide_8111 = self.full

        self.v.clear_trail()

        self.v.refresh_display()

        self.tick()

        self.refresh()

    def lost(self, boundary=False):
        """游戏接口断开或者原项目确认新局。"""

        # 只有明确的新局边界才清除玩家目录和标记
        # 普通断流不清除

        if boundary:

            self.directory.boundary()

        if (
            not boundary
            or self.w.battle.hud_closed
            or self.w._awaiting_battle_map
        ):
            self.ready = False

        if self.active:

            self.sync(force=boundary)

    # --------------------------------------------------
    # 地图选择
    # --------------------------------------------------

    def select_side(self, side):
        """选择自动、固定陆战、固定空战。"""

        if not self.active:
            return

        self.manual = None

        self.prefer = side

        self.w.ui_prefs.dma_side = side

        self.w._save_ui_prefs()

        self.sync()

    def choose(self, name):
        """手动指定具体地图，不修改长期偏好。"""

        if not self.active:
            return

        if self.cat.image(name) is None:

            self.w.statusBar().showMessage(
                "底图无法加载，已保留原选择",
                3000,
            )

            self.refresh()

            return

        self.manual = name

        self.sync()

    def swap(self):
        """悬浮按钮、设置页按钮和快捷键共用。"""

        if (
            not self.active
            or not self.other
            or self.v.has_active_plan_edit()
        ):
            return

        other = self.cat.pair(self.scene)

        if not other:

            self.sync()

            return

        if self.manual:

            # 手动地图只切换当前配对
            self.choose(other)

        else:

            # 自动或固定地图切换后保存固定偏好
            self.select_side(
                self.cat.get(other).side
            )

    def pick_image(self, raw, source):
        """按照手动地图和固定偏好选择底图。"""

        # 手动指定地图优先

        if self.manual:

            image = self.cat.image(self.manual)

            if image is not None:
                return self.manual, image

            self.manual = None

            self.w.statusBar().showMessage(
                "手动底图不可用，已恢复原偏好",
                3000,
            )

        # 自动状态下检查固定地图偏好

        if source and self.prefer != "auto":

            other = self.cat.pair(source)

            if (
                other
                and self.cat.get(other).side == self.prefer
            ):

                image = self.cat.image(other)

                if image is not None:
                    return other, image

        # 没有配对图时继续使用原游戏地图
        return source, raw

    # --------------------------------------------------
    # 地图坐标和网格
    # --------------------------------------------------

    def display_target(self, source, raw, image):
        """取得实际显示地图对应的实时地图或临时坐标信息。"""

        maps = self.w._live_maps

        live = maps.current

        # 当前源图必须与原项目登记的实时地图一致

        if (
            not source
            or live is None
            or live.scene != source
            or live.image is not raw
        ):
            return None

        # 避免游戏换图期间出现旧底图配新坐标

        if (
            live.kind
            and maps.by_kind.get(live.kind) is not live
        ):
            return None

        # 当前显示的就是游戏原图

        if self.scene == source:
            return live

        # 手动选择了与当前战场无关的地图
        # 不把当前战场的 8111 对象画到无关地图上

        if self.other != source:
            return None

        # 优先使用本局已经取得的目标地图

        target = maps.by_kind.get(
            self.entry.side
        )

        if (
            target is not None
            and target.scene == self.scene
        ):
            return target

        # 尚未取得目标图网格
        # 使用本地世界边界进行投影

        if not self.entry.bounds:
            return None

        x, y, width, height = self.entry.bounds

        info = MapInfo(
            valid=True,

            map_min=(x, y),

            map_max=(
                x + width,
                y + height,
            ),

            hud_type=(
                0
                if self.entry.side == "air"
                else 1
            ),

            # 没有真实网格时不执行固定裁切
            grid_size=(0, 0),
            grid_steps=(0, 0),
        )

        # 临时地图只用于当前桌面显示
        # 不写进原项目的实时地图库

        return LiveMap(
            image,
            self.scene,
            info,
        )

    # --------------------------------------------------
    # 统一地图显示
    # --------------------------------------------------

    def sync(self, force=False):

        if not self.active:
            return

        w = self.w
        v = self.v

        if self.ready and w._game_image:

            raw, source = w._game_image

        else:

            raw, source = None, None

        # 1. 选择实际显示的底图

        name, image = self.pick_image(
            raw,
            source,
        )

        old_name = self.scene

        old_bounds = (
            self.entry.bounds
            if self.entry
            else None
        )

        self.scene = name

        self.entry = (
            self.cat.get(name)
            if name
            else None
        )

        self.other = self.cat.pair(name)

        # 2. 获取对应坐标和网格

        target = (
            self.display_target(
                source,
                raw,
                image,
            )
            if name
            else None
        )

        info = (
            target.info
            if target
            else None
        )

        geometry = map_geometry(info)

        # 已配置的地图取得实时边界后
        # 让数据链和 8111 使用一致的显示范围

        if (
            geometry
            and name in self.cat.entries
        ):

            left, top, width, height = geometry

            self.entry = replace(
                self.entry,

                bounds=(
                    left,
                    top - height,
                    width,
                    height,
                ),
            )

        # 3. 判断是否发生地图切换

        key = (
            source,
            name,
            geometry,
        )

        changed = (
            force
            or key != self.key
        )

        if changed:

            if force or name != old_name or old_bounds != (self.entry.bounds if self.entry else None):
                self.cancel_pan()
                self.follow.reset()

            if force or name != old_name:

                self.layer.reset(name)

                # 切换地图或进入新局时清除玩家临时状态

                self.player.reset()

            elif old_bounds != (
                self.entry.bounds
                if self.entry
                else None
            ):

                self.layer.reset(
                    keep_layout=True
                )

            w._desktop_live_map = None
            w._cache_display_scene = None

            w._last_live_at = -1e9

            w._nearby.reset()

            # 清除旧图对象、轨迹和事件标记

            v.on_reconnect()

            v.reset_fit_lock()

        # 4. 保留原项目的游戏场景及任务归属

        w._show_game_scene(
            source,
            w._game_task if source else None,
            force=force,
        )

        if not self.active:
            return

        self.key = key

        # 原项目绘制实时对象时使用实际显示目标

        w._desktop_live_map = target

        w._display_image_scene = name

        self.update_button()

        # 5. 加载底图

        if image is None:

            self.image_id = None

            v.set_air_map_active(False)

            v.show_waiting_for_map(
                "等待游戏地图"
            )

        else:

            side = (
                self.entry.side
                if self.entry
                else None
            )

            if (
                name not in self.cat.entries
                and target
            ):
                side = target.kind

            v.set_air_map_active(
                side == "air"
            )

            if (
                changed
                or self.image_id != image.cacheKey()
                or v._base is None
            ):

                self.image_id = image.cacheKey()

                v.load_image(
                    image,
                    new_scene=changed,
                    map_info=info,
                )

            elif info == v._radio_info:

                # 源图更新期间网格会暂时隐藏，配对图参数未变时也要重新判断显隐。
                self.grid.sync()

            else:

                v.set_map_info(info)

            # 6. 复用原项目实时对象显示及跨图投影

            if target is not None:

                w._refresh_live_map_choice()

            elif v.last_objects():

                v.clear_objects()

        # 7. 刷新数据链图层及设置页面

        self.tick()

        self.refresh()

    # --------------------------------------------------
    # 鼠标交互
    # --------------------------------------------------

    def eventFilter(self, obj, event):

        try:

            kind = event.type()

            if kind == QEvent.Type.Resize:

                self.button.place()

            if (kind in (QEvent.Type.WindowDeactivate, QEvent.Type.UngrabMouse)
                    and self.active and self.v._pan_position is not None):
                self.follow.release()
                self.cancel_pan()

            if (
                not self.active
                or obj is not self.v.viewport()
            ):
                return False

        except RuntimeError:

            # 退出时地图控件可能先于本过滤器销毁

            return False

        if kind in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
        ):

            # 数据链模式关闭中键平移

            if event.button() == Qt.MiddleButton:
                return True

            # 左键直接用于地图拖动
            # 不进入标点、框选或快捷标点流程

            if event.button() == Qt.LeftButton:

                self.v.setFocus(
                    Qt.MouseFocusReason
                )

                if not self.v.fixed_crop_active():

                    self.v._pan_position = (
                        event.position().toPoint()
                    )

                    self.v.viewport().setCursor(
                        Qt.ClosedHandCursor
                    )

                return True

        if kind == QEvent.Type.MouseButtonRelease:

            if event.button() in (
                Qt.LeftButton,
                Qt.MiddleButton,
            ):
                self.follow.release()
                self.cancel_pan()

                return True

        return False
