"""数据链第三页，弹药显示和筛选。"""

from PySide6.QtCore import Qt

from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QGridLayout,
    QLabel,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .ammo_info import (
    FIELDS,
    KINDS,
    RULES,
)

from .player_info import GROUPS
from ...i18n import tr
from .warning_controls import MissileControls


class AmmoPage(QScrollArea):

    def __init__(self, maps):

        super().__init__()

        self.maps = maps

        self.ammo = maps.layer.ammo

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
        # 通用文字
        # ------------------------------------------

        def label(text, title=False):

            w = QLabel(text)

            w.setWordWrap(True)

            w.setTextFormat(Qt.PlainText)

            w.setProperty(
                "pageTitle" if title else "muted",
                True,
            )

            box.addWidget(w)

            return w

        # ------------------------------------------
        # 页面标题
        # ------------------------------------------

        label("弹药设置", True)

        self.shared = label("")

        label(
            "圈内优先于快捷键，整列替换。"
            "全部取消时只保留图标。"
        )

        label(tr("弹药没有队伍字段。普通弹药满足任一隐藏条件就不绘制，缺值跳过，等于阈值保留。"))
        self.missile = MissileControls(maps)
        box.addWidget(self.missile)

        # ------------------------------------------
        # 火箭弹与炸弹分别建立设置区域
        # ------------------------------------------

        for kind, title in KINDS:

            cfg = self.ammo.opt[kind]

            box.addSpacing(8)

            label(title, True)

            # 绘制总开关

            box.addWidget(
                self.check(
                    "绘制" + title,
                    cfg,
                    "draw",
                )
            )

            # --------------------------------------
            # 筛选条件
            # --------------------------------------

            label("隐藏条件")

            grid = QGridLayout()

            for i, (
                name,
                text,
                field,
                _,
                lo,
                hi,
                step,
                unit,
            ) in enumerate(RULES):

                rule = cfg["filters"][name]

                cb = self.check(
                    text,
                    rule,
                    "on",
                )

                if name == "distance":

                    spin = QDoubleSpinBox()
                    spin.setDecimals(1)

                else:

                    spin = QSpinBox()

                spin.setRange(lo, hi)

                spin.setSingleStep(step)

                spin.setSuffix(unit)

                spin.setKeyboardTracking(False)

                spin.setValue(rule[field])

                spin.setEnabled(rule["on"])

                cb.toggled.connect(
                    spin.setEnabled
                )

                spin.valueChanged.connect(
                    lambda value, d=rule, k=field:
                    self.change(d, k, value)
                )

                grid.addWidget(cb, i, 0)
                grid.addWidget(spin, i, 1)

            box.addLayout(grid)

            # --------------------------------------
            # 信息显示矩阵
            # --------------------------------------

            grid = QGridLayout()

            grid.addWidget(
                QLabel("显示项目"),
                0,
                0,
            )

            for i, (_, text) in enumerate(
                FIELDS,
                1,
            ):

                grid.addWidget(
                    QLabel(text),
                    i,
                    0,
                )

            for j, (group, text) in enumerate(
                GROUPS,
                1,
            ):

                grid.addWidget(
                    QLabel(text),
                    0,
                    j,
                    Qt.AlignCenter,
                )

                for i, (field, desc) in enumerate(
                    FIELDS,
                    1,
                ):

                    cb = self.check(
                        "",
                        cfg[group],
                        field,
                    )

                    cb.setAccessibleName(
                        f"{title} {text} {desc}"
                    )

                    grid.addWidget(
                        cb,
                        i,
                        j,
                        Qt.AlignCenter,
                    )

            grid.setColumnStretch(0, 2)

            box.addLayout(grid)

        box.addStretch()

        self.refresh()

    # ----------------------------------------------
    # 通用设置修改
    # ----------------------------------------------

    def check(self, text, data, key):

        cb = QCheckBox(text)

        cb.setChecked(data[key])

        cb.toggled.connect(
            lambda on:
            self.change(data, key, on)
        )

        return cb

    def change(self, data, key, value):
        """设置修改后立即重新筛选、保存、重绘。"""

        data[key] = value

        self.ammo.rebuild(
            self.ammo.me
        )

        self.maps.w._save_ui_prefs()

        self.maps.v.viewport().update()

    def refresh(self):
        """进入页面时更新共享快捷键与鼠标圈说明。"""

        opt = self.maps.player.opt

        mode = (
            "切换"
            if opt["hotkey_mode"] == "toggle"
            else "按住"
        )

        self.shared.setText(
            f"沿用玩家设置的 "
            f"{opt['hotkey_key']}（{mode}）和 "
            f"{opt['radius_px']} px 鼠标展示圈。"
        )
