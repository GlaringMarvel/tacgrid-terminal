"""当前战况中的数据链玩家列表和玩家设置页中的队友名单。"""

from html import escape

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...agent.mapobj import TEAM_COLORS
from ...agent.roster import normalize_key
from ...i18n import tr


class PlayerListPanel(QWidget):

    def __init__(self, directory):

        super().__init__()

        self.d = directory

        self.shown = []

        box = QVBoxLayout(self)

        box.setContentsMargins(2, 2, 2, 2)
        box.setSpacing(4)

        # 本人昵称

        self.me = QLabel()

        self.me.setTextFormat(Qt.PlainText)

        box.addWidget(self.me)

        # 友军与敌军切换

        self.tabs = QTabBar()

        self.tabs.setObjectName("workspaceTabs")
        self.tabs.setExpanding(True)

        self.tabs.addTab("友军 0")
        self.tabs.addTab("敌军 0")

        box.addWidget(self.tabs)

        # 搜索和死亡过滤

        line = QHBoxLayout()

        self.search = QLineEdit()

        self.search.setPlaceholderText(
            "搜索玩家ID/载具…"
        )

        self.search.setClearButtonEnabled(True)

        self.hide_dead = QCheckBox("隐藏已死亡")

        line.addWidget(self.search, 1)
        line.addWidget(self.hide_dead)

        box.addLayout(line)

        # 清空标记

        self.clear = QPushButton("清空所有标记")

        self.clear.setToolTip(
            "清空敌我双方全部标记；不影响已保存的组队队友"
        )

        box.addWidget(self.clear)

        # 数据状态提示

        self.note = QLabel(
            tr("数据链中断 · 等待新数据")
        )

        self.note.setWordWrap(True)

        self.note.setStyleSheet(
            "color:#ffce63"
        )

        box.addWidget(self.note)

        self.empty = QLabel()

        self.empty.setProperty("muted", True)

        box.addWidget(self.empty)

        # 玩家列表
        # 五列分别为标记、昵称、身份、载具、状态

        t = self.tree = QTreeWidget()

        t.setColumnCount(5)

        t.setHeaderLabels([""] * 5)

        t.setHeaderHidden(True)

        t.setRootIsDecorated(False)

        t.setUniformRowHeights(True)

        t.setAlternatingRowColors(True)

        t.setSelectionMode(
            QAbstractItemView.NoSelection
        )

        t.setTextElideMode(Qt.ElideRight)

        t.setSizePolicy(
            QSizePolicy.Expanding,
            QSizePolicy.Ignored,
        )

        t.setMinimumHeight(90)

        h = t.header()

        h.setStretchLastSection(False)

        h.setMinimumSectionSize(8)

        for i in range(5):

            mode = (
                QHeaderView.Stretch
                if i in (1, 3)
                else QHeaderView.ResizeToContents
            )

            h.setSectionResizeMode(i, mode)

        box.addWidget(t, 1)

        # 右键菜单

        t.setContextMenuPolicy(
            Qt.CustomContextMenu
        )

        t.customContextMenuRequested.connect(
            self.menu
        )

        # 事件接线

        self.tabs.currentChanged.connect(
            self.refresh
        )

        self.search.textChanged.connect(
            self.refresh
        )

        self.hide_dead.toggled.connect(
            self.refresh
        )

        self.clear.clicked.connect(
            directory.clear_marks
        )

        directory.changed.connect(
            self.refresh
        )

        self.refresh()

    def refresh(self, *_):
        """刷新当前阵营、搜索结果和玩家状态。"""

        d = self.d

        title = "我：" + (
            d.nick or "未设置游戏昵称"
        )

        self.me.setText(
            self.me.fontMetrics().elidedText(
                title,
                Qt.ElideRight,
                205,
            )
        )

        self.me.setToolTip(
            "<qt>" + escape(title) + "</qt>"
        )

        self.note.setVisible(d.stale)

        self.clear.setEnabled(
            bool(d.marks)
        )

        # 人数始终使用完整快照统计
        # 不受搜索和隐藏死亡影响

        enemies = sum(
            r.enemy for r in d.rows
        )

        self.tabs.setTabText(
            0,
            f"友军 {len(d.rows) - enemies}",
        )

        self.tabs.setTabText(
            1,
            f"敌军 {enemies}",
        )

        enemy = self.tabs.currentIndex() == 1

        team = [
            r for r in d.rows
            if r.enemy == enemy
        ]

        term = (
            self.search.text()
            .strip()
            .casefold()
        )

        rows = [
            r for r in team
            if not (
                r.dead
                and self.hide_dead.isChecked()
            )
            and (
                not term
                or term in r.name.casefold()
                or term in r.vehicle.casefold()
            )
        ]

        # 存活优先，其次按昵称排序

        rows.sort(
            key=lambda r: (
                r.dead,
                normalize_key(r.name),
            )
        )

        # 空状态

        if d.frame is None:

            text = "等待数据链数据…"

        elif not team:

            text = (
                "暂无敌军玩家"
                if enemy
                else "暂无友军玩家"
            )

        else:

            text = "没有符合条件的玩家"

        self.empty.setText(text)

        self.empty.setVisible(not rows)

        # 当前显示内容没有变化时，不刷新树控件

        if rows == self.shown:
            return

        self.shown = rows

        t = self.tree

        # 复用已有项目，避免重新创建整个列表

        while t.topLevelItemCount() > len(rows):

            t.takeTopLevelItem(
                t.topLevelItemCount() - 1
            )

        for i, r in enumerate(rows):

            item = t.topLevelItem(i)

            if item is None:

                item = QTreeWidgetItem(t)

            fields = (
                "◆" if r.marked else "",
                r.name or "识别中…",
                (
                    "本人"
                    if r.mine
                    else ("队友" if r.squad else "")
                ),
                r.vehicle or "未知载具",
                "已死亡" if r.dead else "存活",
            )

            tip = "  ".join(
                x for x in fields[1:] if x
            )

            if r.marked:
                tip += "  已标记"

            if not r.eid:
                tip += "  暂无稳定编号，无法标记"

            for col, text in enumerate(fields):

                item.setText(col, text)

                item.setToolTip(
                    col,
                    "<qt>" + escape(tip) + "</qt>",
                )

            # 金色标记

            item.setForeground(
                0,
                QColor("#FFD60A"),
            )

            # 昵称只使用敌我颜色

            item.setForeground(
                1,
                QColor(
                    TEAM_COLORS[
                        "enemy" if r.enemy else "friend"
                    ]
                ),
            )

            # 队友绿色，本人白色

            item.setForeground(
                2,
                QColor(
                    "#39D921"
                    if r.squad
                    else "#f2f6fa"
                ),
            )

    def menu(self, pos):
        """玩家列表右键菜单。"""

        item = self.tree.itemAt(pos)

        if item is None:
            return

        r = self.shown[
            self.tree.indexOfTopLevelItem(item)
        ]

        # 本人不显示右键操作

        if r.locked:
            return

        d = self.d

        epoch = d.epoch

        menu = QMenu(self)

        mark = mate = None

        # 标记操作

        if r.eid:

            mark = menu.addAction(
                "取消标记"
                if r.marked
                else "添加标记"
            )

        else:

            menu.addAction(
                "暂无稳定编号，无法标记"
            ).setEnabled(False)

        # 组队队友操作

        if not r.enemy and normalize_key(r.name):

            mate = menu.addAction(
                "取消组队队友"
                if r.squad
                else "设为组队队友"
            )

        action = menu.exec(
            self.tree.viewport().mapToGlobal(pos)
        )

        menu.deleteLater()

        # 右键菜单打开期间可能发生换局

        if action is None or d.epoch != epoch or d.expired():
            return

        if action is mark:

            d.set_mark(
                r.eid,
                not r.marked,
            )

        elif action is mate and any(
            x.eid == r.eid
            and x.name == r.name
            and not x.enemy
            and not x.locked
            for x in d.rows
        ):

            d.set_squad(
                r.name,
                not r.squad,
            )


class SquadEditor(QWidget):
    """玩家设置页中的组队队友名单编辑区域。"""

    def __init__(self, directory):

        super().__init__()

        self.d = directory

        box = QVBoxLayout(self)

        box.setContentsMargins(0, 0, 0, 0)

        line = QHBoxLayout()

        self.edit = QLineEdit()

        self.edit.setPlaceholderText(
            "输入玩家ID"
        )

        self.edit.setToolTip(
            "输入完整玩家 ID；只与当前对局中的友军玩家做整串精确匹配"
        )

        save = QPushButton("保存")

        save.setToolTip(
            "保存到本机配置，下次启动仍有效"
        )

        line.addWidget(self.edit, 1)

        line.addWidget(save)

        box.addLayout(line)

        self.empty = QLabel(
            "还没有保存的组队队友"
        )

        self.empty.setProperty("muted", True)

        box.addWidget(self.empty)

        self.listing = QListWidget()

        self.listing.setFixedHeight(120)

        self.listing.setContextMenuPolicy(
            Qt.CustomContextMenu
        )

        self.listing.setToolTip(
            "右键已保存的昵称可删除"
        )

        box.addWidget(self.listing)

        self.edit.returnPressed.connect(
            self.add
        )

        save.clicked.connect(
            self.add
        )

        self.listing.customContextMenuRequested.connect(
            self.remove
        )

        directory.squad_changed.connect(
            self.refresh
        )

        self.refresh()

    def refresh(self):

        self.listing.clear()

        self.listing.addItems(
            self.d.names
        )

        self.empty.setVisible(
            not self.d.names
        )

        self.listing.setVisible(
            bool(self.d.names)
        )

    def add(self):

        if self.d.set_squad(
            self.edit.text(),
            True,
        ):

            self.edit.clear()

            self.listing.scrollToBottom()

    def remove(self, pos):

        item = self.listing.itemAt(pos)

        if item is None:
            return

        name = item.text()

        menu = QMenu(self)

        delete = menu.addAction("删除")

        action = menu.exec(
            self.listing.viewport().mapToGlobal(pos)
        )

        menu.deleteLater()

        if action is delete:

            self.d.set_squad(
                name,
                False,
            )
