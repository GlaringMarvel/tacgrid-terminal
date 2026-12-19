"""换图 / 重开相同地图时, 选方案或重命名的弹窗。

职责: 让用户挑一套已有方案、新建方案、或给场景改个名字; 自身只做选择, 不直接落盘。
输入/输出: 输入 scene 与候选 schemes; 选中后调 win.choose_scheme_for(), self.selected 记录选择(空白为 None)。
被谁调用: main_window 换图流程构造并 exec(); 方案数据由调用方传入, 新建/改名后重新拉取。
注意: schemes 列表可能在对话框打开后过时, 新建/改名后必须重新取 _visible_schemes()。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QHBoxLayout, QInputDialog, QMessageBox,
)

from ..i18n import map_name, tr
from ..store.models import Scheme


if TYPE_CHECKING:
    from .main_window import MainWindow


class SchemePicker(QDialog):
    def __init__(self, win: "MainWindow", scene: str, schemes: list[Scheme], parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("切换地图 / 选择方案"))
        self.setMinimumWidth(380)
        self.win = win
        self.scene = scene
        self.schemes = schemes
        self.selected: Scheme | None = None

        v = QVBoxLayout(self)
        v.addWidget(QLabel(tr('当前已切换到地图: <b>{0}</b>', map_name(scene))))

        self.lst = QListWidget()
        self._refresh()
        v.addWidget(self.lst, 1)

        row = QHBoxLayout()
        b_new = QPushButton(tr("新建方案")); b_new.clicked.connect(self._new)
        b_rename = QPushButton(tr("重命名场景")); b_rename.clicked.connect(self._rename_scene)
        b_open = QPushButton(tr("应用选中并打开")); b_open.clicked.connect(self._open)
        b_blank = QPushButton(tr("打开空白")); b_blank.clicked.connect(self._blank)
        row.addWidget(b_new); row.addWidget(b_rename); row.addWidget(b_open); row.addWidget(b_blank)
        v.addLayout(row)

    def _refresh(self):
        """重建列表项; 没有方案时放一条不可选提示, 避免用户以为界面坏了。"""
        self.lst.clear()
        if not self.schemes:
            it = QListWidgetItem(tr("(无方案) - 点'新建方案'"))
            it.setFlags(it.flags() & ~Qt.ItemIsSelectable)
            self.lst.addItem(it)
        for s in self.schemes:
            n = len(s.markers)
            it = QListWidgetItem(tr('{0}   [{1} 个标点 · {2} 个区域]', s.name, n, len(s.areas)))
            # 存方案 id 而不是行号: _refresh 会重建列表, 行号不可靠
            it.setData(Qt.UserRole, s.id)
            self.lst.addItem(it)

    def _new(self):
        """新建方案后重新拉取候选列表再刷新(新建会改变当前场景的方案集)。"""
        name, ok = QInputDialog.getText(self, tr("新建方案"), tr('为地图 [{0}] 命名:', map_name(self.scene)))
        if ok and name:
            self.win.create_scheme_for(self.scene, name)
            # 只有当前场景还是这张图时才重取候选, 否则会把别的图的方案混进来
            self.schemes = self.win._visible_schemes() if self.scene == self.win._scene else self.schemes
            self._refresh()

    def _rename_scene(self):
        """重命名场景; 成功才更新本地 scene/候选列表并刷新, 失败保持原选择。"""
        new, ok = QInputDialog.getText(self, tr("重命名场景"), tr("把当前场景名改为:"), text=self.scene)
        if ok and new and new != self.scene:
            if self.win.rename_scene(self.scene, new):
                self.scene = new
                self.schemes = self.win._visible_schemes()
                self._refresh()

    def _open(self):
        """按列表项存的方案 id 找到并应用; 找不到时静默返回(列表可能已过时)。"""
        it = self.lst.currentItem()
        if not it:
            QMessageBox.information(self, tr("提示"), tr("请选择一个方案。")); return
        sid = it.data(Qt.UserRole)
        s = next((x for x in self.schemes if x.id == sid), None)
        if not s:
            return
        self.selected = s
        self.win.choose_scheme_for(self.scene, s)
        self.accept()

    def _blank(self):
        """不选方案直接打开空白图; selected=None 是调用方判断"打开空白"的标记。"""
        self.selected = None
        self.win.choose_scheme_for(self.scene, None)
        self.accept()
