"""数据链地图设置页和悬浮配对按钮。"""

from PySide6.QtCore import QPoint, Qt, QSize, QSignalBlocker
from PySide6.QtGui import QIcon

from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QComboBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QApplication,
    QScrollArea,
    QHBoxLayout,
    QCheckBox,
    QSpinBox,
    QSizePolicy,
)

from ...agent import mapimg
from ...i18n import matches_map, tr

from .map_catalog import SIDES
from .map_hotkey import DEFAULT, choose_key
from .map_overlay import border
from .map_tracks import (
    ICON_PX_MAX,
    ICON_PX_MIN,
    SPAWN_OPACITY_MAX,
    SPAWN_OPACITY_MIN,
)


SOURCES = (
    "auto",
    "ground",
    "air",
    "manual",
)


class PairButton(QPushButton):
    """地图视口内可拖动的配对按钮。"""

    def __init__(self, maps):
        super().__init__(maps.v)

        self.maps = maps

        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(100, 32)

        self.clicked.connect(maps.swap)

        self.anchor = None

        self.hide()

    def limits(self):

        vp = self.parentWidget()

        return (
            max(0, vp.width() - self.width()),
            max(0, vp.height() - self.height()),
        )

    def place(self):
        """根据保存的位置比例恢复按钮位置。"""

        if self.anchor is not None:
            return

        width, height = self.limits()

        win = self.maps.w
        x, y = win.ui_prefs.dma_button
        pos = QPoint(round(x * width), round(y * height))
        if win.isFullScreen():
            # 临时给右上角窗口按钮让位，不改用户保存的相对位置。
            corner = self.parentWidget().mapTo(win, pos)
            controls = win.view_controls
            if corner.x() + self.width() > win.width() - controls.width():
                offset = max(0, controls.height() + 4 - corner.y())
                pos.setY(min(height, pos.y() + offset))
        self.move(pos)

    def mousePressEvent(self, e):

        if e.button() == Qt.LeftButton:

            self.anchor = e.globalPosition().toPoint()
            self.origin = self.pos()
            self.drag = False

        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):

        if self.anchor is None:
            return super().mouseMoveEvent(e)

        delta = e.globalPosition().toPoint() - self.anchor

        if (
            self.drag
            or delta.manhattanLength()
            >= QApplication.startDragDistance()
        ):

            self.drag = True

            width, height = self.limits()

            point = self.origin + delta

            self.move(
                max(0, min(width, point.x())),
                max(0, min(height, point.y())),
            )

    def mouseReleaseEvent(self, e):

        if (
            self.anchor is not None
            and e.button() == Qt.LeftButton
        ):

            self.anchor = None

            if self.drag:

                self.setDown(False)

                width, height = self.limits()

                self.maps.w.ui_prefs.dma_button = (
                    self.x() / max(width, 1),
                    self.y() / max(height, 1),
                )

                self.maps.w._save_ui_prefs()
                self.place()

                e.accept()
                return

        super().mouseReleaseEvent(e)


class MapPage(QScrollArea):
    """数据链地图设置页面。"""

    def __init__(self, maps):

        super().__init__()

        self.m = maps
        maps.page = self

        self.layer = maps.layer
        self._shown = None

        self.setWidgetResizable(True)

        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff
        )

        body = QWidget()

        layout = QVBoxLayout(body)

        layout.setContentsMargins(5, 5, 5, 8)
        layout.setSpacing(6)

        self.setWidget(body)

        # ----------------------------------------------
        # 页面通用控件
        # ----------------------------------------------

        def title(text):

            label = QLabel(text)

            label.setProperty("pageTitle", True)

            layout.addWidget(label)

        def row(*widgets):

            line = QHBoxLayout()
            line.setSpacing(4)

            for widget in widgets:
                line.addWidget(widget)

            layout.addLayout(line)

        def combo(items):

            w = QComboBox()

            w.addItems(items)

            w.setSizeAdjustPolicy(
                QComboBox.AdjustToMinimumContentsLengthWithIcon
            )

            w.setMinimumContentsLength(5)

            w.setSizePolicy(
                QSizePolicy.Expanding,
                QSizePolicy.Fixed,
            )

            return w

        def check(k, text):

            w = QCheckBox(text)

            w.setChecked(
                self.layer.opt[k]
            )

            w.toggled.connect(
                lambda on: self.change(k, on)
            )

            return w

        def seconds(k, limit):

            w = QSpinBox()

            w.setRange(5, limit)
            w.setSuffix(" 秒")
            w.setKeyboardTracking(False)

            w.setValue(
                self.layer.opt[k]
            )

            w.valueChanged.connect(
                lambda n: self.change(k, n)
            )

            return w

        def pixels(k):

            w = QSpinBox()

            w.setRange(ICON_PX_MIN, ICON_PX_MAX)
            w.setSingleStep(1)
            w.setSuffix(" px")
            w.setKeyboardTracking(False)

            w.setValue(
                self.layer.opt[k]
            )

            w.valueChanged.connect(
                lambda n: self.change(k, n)
            )

            return w

        def percent(k):

            w = QSpinBox()

            w.setRange(SPAWN_OPACITY_MIN, SPAWN_OPACITY_MAX)
            w.setSingleStep(5)
            w.setSuffix(" %")
            w.setKeyboardTracking(False)

            w.setValue(
                self.layer.opt[k]
            )

            w.valueChanged.connect(
                lambda n: self.change(k, n)
            )

            return w

        # ----------------------------------------------
        # 地图模式与来源
        # ----------------------------------------------

        title("地图设置")

        self.mode = combo([
            "完全数据链模式",
            "8111模式",
        ])

        self.source = combo([
            "自动跟随游戏",
            "固定陆战地图",
            "固定空战地图",
            "手动指定地图",
        ])

        self.state = QLabel()

        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.PlainText)

        for w in (
            self.mode,
            self.source,
            self.state,
        ):
            layout.addWidget(w)

        # ----------------------------------------------
        # 三个操作按钮同行
        # ----------------------------------------------

        self.flip = QPushButton(
            "切换地图"
        )

        self.key_button = QPushButton(
            "修改地图快捷键"
        )

        self.reset_key = QPushButton(
            "恢复快捷键默认"
        )

        self.actions = (
            self.flip,
            self.key_button,
            self.reset_key,
        )

        for b in self.actions:

            b.setStyleSheet(
                "QPushButton {padding:4px 5px;}"
            )

        row(*self.actions)

        self.flip.clicked.connect(
            maps.swap
        )

        self.key_button.clicked.connect(
            self.change_key
        )

        self.reset_key.clicked.connect(
            lambda: maps.set_hotkey(DEFAULT)
        )

        self.mode.activated.connect(
            maps.set_mode
        )

        self.source.activated.connect(
            self.pick_source
        )

        # ----------------------------------------------
        # 地图搜索与列表
        # ----------------------------------------------

        self.search = QLineEdit()

        self.search.setPlaceholderText(
            "搜索地图名称、别名或英文名"
        )

        self.search.setClearButtonEnabled(True)

        self.kind = combo([])

        self.kind.addItem("全部", "")

        for key, label in SIDES.items():
            self.kind.addItem(label, key)

        self.listing = QListWidget()

        self.listing.setIconSize(
            QSize(60, 60)
        )

        self.listing.setWordWrap(True)

        self.listing.setMinimumHeight(192)

        layout.addWidget(self.search)
        layout.addWidget(self.kind)
        layout.addWidget(self.listing, 1)

        self.search.textChanged.connect(
            self.filter_items
        )

        self.kind.currentIndexChanged.connect(
            self.filter_items
        )

        self.listing.itemClicked.connect(
            lambda it: maps.choose(
                it.data(Qt.UserRole)
            )
        )

        # ----------------------------------------------
        # 数据链地图显示选项
        # ----------------------------------------------

        title("显示选项")

        self.show_grid = check("show_grid", tr("显示地图网格"))
        layout.addWidget(self.show_grid)

        self.edge = check(
            "edge",
            "敌军超视野预警",
        )

        layout.addWidget(self.edge)

        self.friend = check(
            "friend",
            "友军阵亡标记",
        )

        self.friend_s = seconds(
            "friend_s",
            1800,
        )

        row(
            self.friend,
            self.friend_s,
        )

        self.enemy = check(
            "enemy",
            "敌军阵亡标记",
        )

        self.enemy_s = seconds(
            "enemy_s",
            1800,
        )

        row(
            self.enemy,
            self.enemy_s,
        )

        self.ghost = check(
            "ghost",
            "敌军玩家/载具残影",
        )

        self.ghost_s = seconds(
            "ghost_s",
            600,
        )

        self.hold = combo([
            "定时消失",
            "直到恢复绘制",
        ])

        self.hold.setCurrentIndex(
            int(self.layer.opt["hold"])
        )

        self.hold.activated.connect(
            lambda i: self.change("hold", i == 1)
        )

        layout.addWidget(self.ghost)

        row(
            self.hold,
            self.ghost_s,
        )

        # ----------------------------------------------
        # 公开任务布局
        # ----------------------------------------------

        title("任务布局叠加")

        self.brief = combo([])

        self.brief.activated.connect(
            self.select_layout
        )

        self.hint = QLabel()

        self.hint.setWordWrap(True)
        self.hint.setTextFormat(Qt.PlainText)

        layout.addWidget(self.brief)
        layout.addWidget(self.hint)

        # ----------------------------------------------
        # 载具图标大小（页面最底部）
        # ----------------------------------------------

        title("图标大小")

        self.air_size = pixels("air_icon_px")

        row(
            QLabel("空战载具图标大小"),
            self.air_size,
        )

        self.ground_size = pixels("ground_icon_px")

        row(
            QLabel("地面载具图标大小"),
            self.ground_size,
        )

        self.size_hint = QLabel(
            "空战类含无人机。数值为屏幕方盒边长，不随地图缩放；"
            "只影响数据链载具图标。"
        )

        self.size_hint.setWordWrap(True)
        self.size_hint.setTextFormat(Qt.PlainText)

        layout.addWidget(self.size_hint)

        # ----------------------------------------------
        # 出生点图标不透明度（按当前底图类型自动选用）
        # ----------------------------------------------

        title("出生点图标")

        self.spawn_ground = percent("spawn_opacity_ground")

        row(
            QLabel("陆战地图不透明度"),
            self.spawn_ground,
        )

        self.spawn_air = percent("spawn_opacity_air")

        row(
            QLabel("空战地图不透明度"),
            self.spawn_air,
        )

        self.spawn_hint = QLabel(
            "按当前显示的底图类型自动选用；只影响出生点图标，0% 为完全隐藏。"
        )

        self.spawn_hint.setWordWrap(True)
        self.spawn_hint.setTextFormat(Qt.PlainText)

        layout.addWidget(self.spawn_hint)

        self.sync()

    # --------------------------------------------------
    # 横竖屏与按钮宽度
    # --------------------------------------------------

    def resizeEvent(self, event):

        super().resizeEvent(event)

        if hasattr(self, "actions"):
            self.fit_actions()

    def fit_actions(self):

        labels = (
            "切换地图",
            "修改地图快捷键",
            "恢复快捷键默认",
        )

        fm = self.flip.fontMetrics()

        need = sum(
            fm.horizontalAdvance(x)
            for x in labels
        ) + 54

        if self.viewport().width() < need:

            labels = (
                "切换地图",
                "修改快捷键",
                "恢复默认",
            )

        for b, label in zip(self.actions, labels):

            b.setText(label)

            b.setFixedHeight(
                32 if self.m.w._portrait else 40
            )

    # --------------------------------------------------
    # 显示设置
    # --------------------------------------------------

    def change(self, key, value):

        self.layer.set_option(key, value)

        self.sync_options()

    def select_layout(self, i):

        if self.m.active and self.m.full:

            self.layer.overlay.select(i)

            # 重新显示或隐藏 8111 同类点位
            self.m.v.refresh_display()

            self.m.v.viewport().update()

            self.sync_options()

    def sync_options(self):

        active = self.m.active

        full = active and self.m.full

        self.show_grid.setEnabled(active)
        with QSignalBlocker(self.show_grid):
            self.show_grid.setChecked(self.layer.opt["show_grid"])

        self.edge.setEnabled(active)

        self.air_size.setEnabled(active)

        self.ground_size.setEnabled(active)

        self.spawn_ground.setEnabled(active)

        self.spawn_air.setEnabled(active)

        self.friend.setEnabled(full)

        self.friend.setToolTip(
            ""
            if full
            else "仅完全数据链模式可用"
        )

        self.friend_s.setEnabled(
            full and self.friend.isChecked()
        )

        self.enemy.setEnabled(active)

        self.enemy_s.setEnabled(
            active and self.enemy.isChecked()
        )

        self.ghost.setEnabled(active)

        on = active and self.ghost.isChecked()

        self.hold.setEnabled(on)

        self.ghost_s.setEnabled(
            on and self.hold.currentIndex() == 0
        )

        # ----------------------------------------------
        # 当前地图布局列表
        # ----------------------------------------------

        ov = self.layer.overlay

        if self._shown is not ov:

            self._shown = ov

            self.brief.clear()
            self.brief.addItem("关闭")

            for d in ov.choices:

                label = str(
                    d.get("name")
                    or d.get("id")
                    or "未命名"
                )

                if not border(d):
                    label += "（仅点位）"

                self.brief.addItem(label)

                self.brief.setItemData(
                    self.brief.count() - 1,
                    label,
                    Qt.ToolTipRole,
                )

        self.brief.setCurrentIndex(
            ov.index
        )

        self.brief.setEnabled(
            full and bool(ov.choices)
        )

        self.brief.setToolTip(
            self.brief.currentText()
        )

        if not full:

            text = "仅完全数据链模式可用"

        elif not ov.choices:

            text = "当前地图没有公开布局"

        elif ov.index:

            text = (
                self.brief.currentText()
                + "\n简报颜色代表任务双方，已替换同类实时点位"
            )

        else:

            text = "切图或换局后需重新选择"

        self.hint.setText(text)

    def change_key(self):
        """修改地图切换快捷键。"""

        self.m.set_hotkey(
            choose_key(
                self,
                self.m.hotkey,
            )
        )

    def pick_source(self, index):
        """处理地图来源选择。"""

        side = SOURCES[index]

        if side == "manual":

            if not self.m.manual:

                self.source.setCurrentIndex(
                    SOURCES.index(
                        self.m.prefer
                    )
                )

                self.search.setFocus()

                self.ensureWidgetVisible(self.search)

                self.state.setText(
                    "请选择下方地图，选中后切换到手动。"
                )

            return

        self.m.select_side(side)

    def refresh(self):
        """重新枚举地图库，不触发地图库整理和写盘。"""

        self.listing.clear()

        cat = self.m.cat

        for name, base in mapimg.list_maps(cat.root):

            entry = cat.get(name)

            thumb = base.with_name("thumb.png")

            item = QListWidgetItem(
                QIcon(str(thumb)),
                entry.title,
            )

            item.setData(Qt.UserRole, name)
            item.setData(Qt.UserRole + 1, entry.side)

            item.setToolTip(name)

            self.listing.addItem(item)

        self.filter_items()
        self.sync()

    def filter_items(self, *_):
        """搜索逻辑名、本地目录名和原项目英文译名。"""

        query = self.search.text().strip().casefold()

        kind = self.kind.currentData()

        for i in range(self.listing.count()):

            item = self.listing.item(i)

            name = item.data(Qt.UserRole)

            category_ok = (
                not kind
                or item.data(Qt.UserRole + 1) == kind
            )

            search_ok = (
                query in item.text().casefold()
                or matches_map(name, query)
            )

            item.setHidden(
                not (category_ok and search_ok)
            )

    def sync(self):
        """仅同步页面状态，不重复扫描地图目录。"""

        m = self.m

        self.mode.setCurrentIndex(
            0 if m.full else 1
        )

        self.source.setCurrentIndex(
            SOURCES.index(
                "manual"
                if m.manual
                else m.prefer
            )
        )

        self.fit_actions()

        self.key_button.setEnabled(
            m.active
        )

        self.key_button.setToolTip(
            "修改地图快捷键 · " + m.hotkey
        )

        self.reset_key.setEnabled(
            m.active
            and m.hotkey != DEFAULT
        )

        self.reset_key.setToolTip(
            "恢复为 " + DEFAULT
        )

        self.flip.setEnabled(
            m.active and bool(m.other)
        )

        self.flip.setToolTip(
            m.button.toolTip()
            if m.other
            else "无可用配对"
        )

        self.sync_options()

        for widget in (
            self.mode,
            self.source,
            self.listing,
        ):
            widget.setEnabled(m.active)

        if not m.active:

            self.state.setText(
                "请先退出原地图库的离线规划。"
            )

            return

        info = [
            self.source.currentText()
            + " · "
            + m.title
        ]

        info.append(
            "切图快捷键 · " + m.hotkey
        )

        if m.other:

            info.append(
                "配对目标 · "
                + m.cat.get(m.other).title
            )

        if m.entry:

            info.append(
                "坐标已配置"
                if m.entry.bounds
                else "该地图未配置坐标"
            )

        if (
            m.scene
            and m.w._desktop_live_map is None
        ):

            info.append(
                "当前没有匹配的 8111 地图信息"
            )

        if (
            m.scene
            and not m.manual
            and m.prefer != "auto"
            and m.entry.side != m.prefer
        ):

            info.append(
                "固定侧暂不可用，当前跟随游戏"
            )

        if m.cat.error:
            info.append(m.cat.error)

        self.state.setText("\n".join(info))
