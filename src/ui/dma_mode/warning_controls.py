"""数据链的两组独立告警控件。回填仅发生在建页、切参数组或恢复默认时。"""

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QLabel, QPushButton,
)

from ...i18n import tr
from .warning_options import AIM, PROFILES, RANGES


class WarningControls(QGroupBox):
    def __init__(self, maps, title, cfg):
        super().__init__(tr(title))
        self.maps = maps
        self.cfg = cfg
        self.fields = {}
        self.form = QFormLayout(self)
        self.form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        self.form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

    def hint(self, text):
        note = QLabel(tr(text))
        note.setWordWrap(True)
        note.setProperty("muted", True)
        self.form.addRow(note)

    def check(self, key, text):
        field = QCheckBox(tr(text))
        field.setChecked(self.cfg[key])
        field.toggled.connect(lambda value: self.change(key, value))
        self.fields[key] = field
        self.form.addRow(field)

    def number(self, key, text, unit=""):
        field = QDoubleSpinBox()
        lo, hi, step = RANGES[key]
        field.setDecimals(2 if key.endswith("_km") else 1)
        field.setRange(lo, hi)
        field.setSingleStep(step)
        field.setSuffix(unit)
        field.setKeyboardTracking(False)
        field.setValue(self.target(key)[key])
        field.valueChanged.connect(lambda value: self.change(key, value))
        self.fields[key] = field
        self.form.addRow(tr(text), field)

    def target(self, key):
        return self.cfg

    def change(self, key, value):
        self.target(key)[key] = value
        self.apply()

    def apply(self):
        self.limits()
        self.maps.layer.refresh_warnings(self.maps.player)
        self.maps.w._save_ui_prefs(defer=True)

    def pair(self, low, high, gap):
        a, b = self.fields[low], self.fields[high]
        a.setMaximum(b.value() - gap)
        b.setMinimum(a.value() + gap)

    def fill(self, keys):
        for key in keys:
            widget = self.fields[key]
            with QSignalBlocker(widget):
                value = self.target(key)[key]
                if isinstance(widget, QCheckBox):
                    widget.setChecked(value)
                else:
                    widget.setRange(*RANGES[key][:2])
                    widget.setValue(value)
        self.limits()


class AimControls(WarningControls):
    def __init__(self, maps):
        super().__init__(maps, "瞄准告警", maps.player.opt["aim_warning"])
        self.check("enabled", "启用瞄准告警")
        self.hint("距离指炮线偏离本人的距离。竖直倍率越大，高度方向的容差越大。")
        self.number("start_m", "开始警戒", " m")
        self.number("full_m", "满强度", " m")
        self.number("vertical_ratio", "竖直倍率", " ×")
        self.number("min_opacity_pct", "最低不透明度", " %")
        self.number("max_opacity_pct", "最高不透明度", " %")
        self.number("line_px", "炮线粗细", " px")
        self.check("ring_enabled", "闪烁红圈")
        self.number("pulse_hz", "闪烁频率", " Hz")
        reset = QPushButton(tr("恢复瞄准告警默认值"))
        reset.clicked.connect(self.reset)
        self.form.addRow(reset)
        self.limits()

    def limits(self):
        self.pair("full_m", "start_m", .1)
        self.pair("min_opacity_pct", "max_opacity_pct", 0)

    def reset(self):
        self.cfg.update(AIM)
        self.fill(AIM)
        self.apply()


class MissileControls(WarningControls):
    def __init__(self, maps):
        super().__init__(maps, "导弹告警", maps.layer.ammo.opt["missile_warning"])
        self.check("enabled", "启用导弹告警")
        self.hint("黄档及以上始终绘制图标。上标跳过速度、接近率和距离筛选，内容按当前信息列勾选。")
        self.check("line_enabled", "威胁连线")
        self.number("line_px", "连线粗细", " px")
        self.check("arcs_enabled", "准星标记")
        self.check("edge_enabled", "屏外方向提示")
        self.check("outer_enabled", "外圈参考点提示")
        self.hint("按本人载具自动选组。下方选择只用于编辑，陆空参数独立保存。")
        self.group = QComboBox()
        self.group.addItem(tr("空中"), "air")
        self.group.addItem(tr("地面"), "ground")
        self.form.addRow(tr("编辑参数"), self.group)
        self.number("q_near_m", "参考点近区", " m")
        self.number("q_cyan_m", "参考点青色节点", " m")
        self.number("q_outer_m", "参考点外圈", " m")
        self.number("red_km", "红色距离", " km")
        self.number("orange_km", "橙色距离", " km")
        self.number("yellow_km", "黄色距离", " km")
        self.group.currentIndexChanged.connect(lambda: self.fill(PROFILES["air"]))
        reset = QPushButton(tr("恢复当前组默认"))
        reset.clicked.connect(self.reset)
        self.form.addRow(reset)
        self.limits()

    def limits(self):
        self.pair("q_near_m", "q_cyan_m", .1)
        self.pair("q_cyan_m", "q_outer_m", .1)
        self.pair("red_km", "orange_km", .01)
        self.pair("orange_km", "yellow_km", .01)

    def target(self, key):
        if key in PROFILES["air"]:
            return self.cfg[self.group.currentData()]
        return self.cfg

    def reset(self):
        group = self.group.currentData()
        self.cfg[group].update(PROFILES[group])
        self.fill(PROFILES[group])
        self.apply()
