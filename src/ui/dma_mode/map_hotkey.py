"""数据链地图的窗口内单次快捷键。"""

from PySide6.QtCore import Qt
from PySide6.QtGui import (
    QKeySequence,
    QShortcut,
    QAction,
)

from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QMessageBox,
    QVBoxLayout,
)


FORMAT = QKeySequence.SequenceFormat.PortableText

DEFAULT = "F2"


# 原项目已经使用的快捷键
CONFLICTS = {
    QKeySequence(key).toString(FORMAT): label

    for key, label in (
        ("Ctrl+Z", "撤销"),
        ("Ctrl+C", "复制标注"),
        ("Ctrl+V", "粘贴标注"),
        ("Ctrl+Shift+V", "原位粘贴"),
        ("Ctrl+X", "移动标注"),
        ("Delete", "删除标注"),
        ("Backspace", "删除标注或撤回区域编辑"),
    )
}


K = Qt.Key


# 保留给原项目及窗口操作
RESERVED = {
    K.Key_Escape,
    K.Key_Return,
    K.Key_Enter,
    K.Key_Tab,
    K.Key_Backtab,
}


# 单独按下这些按键时继续等待
MODIFIERS = {
    K.Key_Control,
    K.Key_Shift,
    K.Key_Alt,
    K.Key_AltGr,
    K.Key_Meta,
}


def key_text(seq):
    """将合法的单次快捷键转换成统一格式。"""

    if seq.count() != 1:
        return ""

    key = seq[0].key()

    if (
        key in RESERVED
        or key in MODIFIERS
        or key == K.Key_unknown
    ):
        return ""

    return seq.toString(FORMAT)


class KeyDialog(QDialog):
    """等待用户按下一个新的快捷键。"""

    def __init__(self, parent):
        super().__init__(parent)

        self.setWindowTitle("修改地图切换快捷键")

        self.value = ""

        self.label = QLabel(
            "请按下新快捷键，Esc 取消"
        )

        QVBoxLayout(self).addWidget(self.label)

    def keyPressEvent(self, event):

        if (
            event.isAutoRepeat()
            or event.key() in MODIFIERS
        ):
            return

        if event.key() == K.Key_Escape:
            self.reject()
            return

        self.value = key_text(
            QKeySequence(event.keyCombination())
        )

        if self.value:
            self.accept()

        else:
            self.label.setText(
                "该按键不可用，请换一个快捷键"
            )


def choose_key(
    parent,
    old,
    title="修改地图切换快捷键",
):
    """通用单次快捷键捕获。"""

    dialog = KeyDialog(parent)

    dialog.setWindowTitle(title)

    value = (
        dialog.value
        if dialog.exec()
        else ""
    )

    dialog.deleteLater()

    if not value or value == old:
        return None

    return value


def occupied(win, key, other):
    """检查快捷键是否已经被其他功能占用。

    other 为另一个数据链功能所使用的快捷键。
    """

    # 原项目已经登记的编辑快捷键
    # 以及另一个数据链功能使用的键位

    if key == other or key in CONFLICTS:
        return True

    # 检查主窗口现有的快捷键与菜单动作

    return any(
        seq.toString(FORMAT) == key
        for cls in (
            QShortcut,
            QAction,
        )
        for obj in win.findChildren(cls)
        for seq in (
            obj.keys()
            if cls is QShortcut
            else obj.shortcuts()
        )
    )


def allow_key(win, key, other):
    """快捷键冲突时拒绝修改。"""

    if not occupied(win, key, other):
        return True

    QMessageBox.warning(
        win,
        "快捷键冲突",
        f"{key} 已被占用，请先更换冲突的快捷键。",
    )

    return False
