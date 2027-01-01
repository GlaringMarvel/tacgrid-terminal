"""数据链扩展页 2，玩家设置。"""

from PySide6.QtCore import (
    Qt,
    QSignalBlocker,
)

from PySide6.QtWidgets import (
    QWidget,
    QScrollArea,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QLabel,
    QPushButton,
    QComboBox,
    QSpinBox,
    QDoubleSpinBox,
    QCheckBox,
)

from ...i18n import tr
from .map_hotkey import (
    choose_key,
    allow_key,
)

from .player_info import (
    FIELDS,
    GROUPS,
    options,
)

from .player_list_panel import SquadEditor
from .warning_controls import AimControls


class PlayerPage(QScrollArea):

    def __init__(self, maps):

        super().__init__()

        self.m = maps

        self.p = maps.player
        self.p.page = self

        self.opt = self.p.opt

        self.setWidgetResizable(True)

        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarAlwaysOff
        )

        body = QWidget()

        self.setWidget(body)

        box = QVBoxLayout(body)

        box.setContentsMargins(5, 5, 5, 8)
        box.setSpacing(6)

        # ------------------------------------------
        # 页面通用控件
        # ------------------------------------------

        def label(text, title=False):

            w = QLabel(text)

            w.setTextFormat(Qt.PlainText)
            w.setWordWrap(True)

            w.setProperty(
                "pageTitle" if title else "muted",
                True,
            )

            box.addWidget(w)

            return w

        def row(*widgets):

            line = QHBoxLayout()

            for w in widgets:
                line.addWidget(w)

            box.addLayout(line)

        # ------------------------------------------
        # 本人身份
        # ------------------------------------------

        label("玩家设置", True)

        self.identity = label("")

        label(
            "请在右上角修改游戏昵称。"
            "未识别本人时，距我和接近率不可用。"
        )

        self.follow = QCheckBox(tr("跟随玩家"))
        self.pause_s = QSpinBox()
        self.pause_s.setRange(1, 30)
        self.pause_s.setSuffix(tr(" 秒"))
        self.pause_s.setKeyboardTracking(False)
        row(self.follow, QLabel(tr("暂停时间")), self.pause_s)

        self.follow_zoom = QDoubleSpinBox()
        self.follow_zoom.setRange(0.25, 50.0)
        self.follow_zoom.setDecimals(2)
        self.follow_zoom.setSingleStep(0.10)
        self.follow_zoom.setSuffix("×")
        self.follow_zoom.setKeyboardTracking(False)
        row(QLabel(tr("跟随玩家放大比例")), self.follow_zoom)
        label(tr("拖动或滚轮缩放后，暂停跟随。恢复时保留滚轮调整的倍率。"))
        self.follow.toggled.connect(lambda on: self.p.set_follow_option("follow_enabled", on))
        self.pause_s.valueChanged.connect(lambda n: self.p.set_follow_option("follow_pause_s", n))
        self.follow_zoom.valueChanged.connect(lambda z: self.p.set_follow_option("follow_zoom", z))

        # ------------------------------------------
        # 数据展示圈
        # ------------------------------------------

        radius = QSpinBox()

        radius.setRange(10, 4096)
        radius.setSuffix(" px")

        radius.setKeyboardTracking(False)

        radius.setValue(
            self.opt["radius_px"]
        )

        radius.valueChanged.connect(
            self.set_radius
        )

        row(
            QLabel("数据展示圈半径"),
            radius,
        )

        label(
            "仅在当前战况显示敌军信息。"
            "展示圈半径不随地图缩放。"
        )

        # ------------------------------------------
        # 快捷键设置
        # ------------------------------------------

        label("快捷键设置", True)

        self.key = QPushButton()

        self.key.clicked.connect(
            self.change_key
        )

        box.addWidget(self.key)

        self.mode = QComboBox()

        self.mode.addItems([
            "按住启用",
            "按一下切换",
        ])

        self.mode.activated.connect(
            self.change_mode
        )

        row(
            QLabel("触发方式"),
            self.mode,
        )

        reset = QPushButton(
            "恢复快捷键默认"
        )

        reset.clicked.connect(
            lambda: self.bind("F3", "hold")
        )

        box.addWidget(reset)

        # ------------------------------------------
        # 信息设置矩阵
        # 信息矩阵使用默认、快捷、圈内三列
        # ------------------------------------------

        label("信息显示", True)

        grid = QGridLayout()

        # 保存全部复选框引用
        # 用于恢复三列显示默认设置

        self.checks = {}

        grid.addWidget(
            QLabel("显示项目"),
            0,
            0,
        )

        for j, (group, title) in enumerate(
            GROUPS,
            1,
        ):

            grid.addWidget(
                QLabel(title),
                0,
                j,
                Qt.AlignCenter,
            )

            for i, (k, name) in enumerate(
                FIELDS,
                1,
            ):

                if j == 1:

                    grid.addWidget(
                        QLabel(tr(name)),
                        i,
                        0,
                    )

                cb = QCheckBox()

                self.checks[group, k] = cb

                cb.setAccessibleName(
                    title + " " + name
                )

                cb.setChecked(
                    self.opt[group][k]
                )

                cb.toggled.connect(
                    lambda on, g=group, f=k:
                    self.check(g, f, on)
                )

                grid.addWidget(
                    cb,
                    i,
                    j,
                    Qt.AlignCenter,
                )

        grid.setColumnStretch(0, 2)

        box.addLayout(grid)

        label(
            "圈外或无圈时使用默认列，"
            "快捷键激活时改用快捷列。"
            "圈内只用圈内列，"
            "全部取消时只保留图标。"
        )

        # 独立恢复三列信息设置
        # 不修改快捷键和展示圈半径

        reset_display = QPushButton(
            "恢复显示默认"
        )

        reset_display.setToolTip(
            "默认列只选玩家 ID 和与本人距离，"
            "快捷、圈内两列全选。"
            "保留半径和快捷键设置。"
        )

        reset_display.clicked.connect(
            self.reset_display
        )

        box.addWidget(reset_display)

        # ------------------------------------------
        # 保存组队队友昵称
        # ------------------------------------------

        label(
            "保存组队队友昵称",
            True,
        )

        box.addWidget(
            SquadEditor(maps.directory)
        )

        self.aim = AimControls(maps)
        box.addWidget(self.aim)

        box.addStretch()

        self.refresh()

    # --------------------------------------------------
    # 页面刷新
    # --------------------------------------------------

    def refresh(self):

        title = (
            "修改键位 · "
            + self.opt["hotkey_key"]
        )

        self.key.setToolTip(title)

        self.key.setText(
            self.key.fontMetrics().elidedText(
                title,
                Qt.ElideMiddle,
                230,
            )
        )

        self.mode.setCurrentIndex(
            int(
                self.opt["hotkey_mode"]
                == "toggle"
            )
        )

        self.sync_follow()
        self.show_identity()

    def sync_follow(self):
        """只在切页或设置有变化时回填，避免取帧时覆盖输入中的倍率。"""
        with QSignalBlocker(self.follow), QSignalBlocker(self.pause_s), QSignalBlocker(self.follow_zoom):
            self.follow.setChecked(self.opt["follow_enabled"])
            self.pause_s.setValue(self.opt["follow_pause_s"])
            self.follow_zoom.setValue(self.opt["follow_zoom"])

    def show_identity(self):
        """显示原项目昵称及本人识别结果。"""

        nick = (
            self.m.w.cfg.identity.my_nick
            or "未设置"
        )

        self.identity.setToolTip(nick)

        nick = self.identity.fontMetrics().elidedText(
            nick,
            Qt.ElideRight,
            210,
        )

        state = (
            "数据链已中断"
            if self.m.layer.stale
            else self.p.status
        )

        self.identity.setText(
            f"游戏昵称  {nick}\n{tr(state)}"
        )

    # --------------------------------------------------
    # 设置修改
    # --------------------------------------------------

    def reset_display(self):
        """恢复三列信息显示默认设置。

        不修改展示圈半径。
        不修改快捷键及触发方式。
        全部更新完成后统一保存一次。
        """

        # 使用与首次启动完全相同的默认配置

        defaults = options({})

        for (group, field), cb in self.checks.items():

            value = defaults[group][field]

            # 更新当前玩家设置

            self.opt[group][field] = value

            # 更新界面勾选状态
            # 避免逐个复选框触发重复保存

            with QSignalBlocker(cb):

                cb.setChecked(value)

        # 三列复选框更新完成后只保存一次

        self.p.save()

    def set_radius(self, value):

        self.opt["radius_px"] = value

        self.p.save()

    def check(self, group, field, value):

        self.opt[group][field] = value

        self.p.save()

    def change_key(self):

        key = choose_key(
            self,
            self.opt["hotkey_key"],
            "修改玩家信息快捷键",
        )

        if key:

            self.bind(
                key,
                self.opt["hotkey_mode"],
            )

    def change_mode(self, index):

        self.bind(
            self.opt["hotkey_key"],
            ("hold", "toggle")[index],
        )

    def bind(self, key, mode):
        """修改或恢复玩家快捷键。"""

        if (
            key != self.opt["hotkey_key"]
            and not allow_key(
                self.m.w,
                key,
                self.m.hotkey,
            )
        ):

            return

        self.opt.update(
            hotkey_key=key,
            hotkey_mode=mode,
        )
        self.m.w.sync_view_controls()

        self.p.save()

        self.refresh()
