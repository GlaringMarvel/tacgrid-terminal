"""Keep map editing submenus open while the pointer moves toward them.

职责: 解决 QMenu 级联子菜单"斜着移过去就关掉"的问题: 用鼠标轨迹判断是否朝子菜单去, 是则延迟 300ms 再确认。
输入/输出: 无外部数据; exec_in_bounds(anchor, bounds) 在指定范围内弹出菜单并返回选中的 action。
被谁调用: map_view 的标点/绘制区域/区域操作右键菜单, main_window 的标注列表右键菜单。
注意: 这是对 QMenu 原生悬停逻辑的接管, 改 mouseMoveEvent 前先弄清 Qt 自带的子菜单关闭定时器。
"""

from PySide6.QtCore import QPoint, QTimer, Qt
from PySide6.QtGui import QCursor, QGuiApplication
from PySide6.QtWidgets import QMenu


_AIM_SIDE_INSET = 16
_AIM_VERTICAL_MARGIN = 8


# ---- 区块：菜单主体 ----
class AimMenu(QMenu):
    """会保护斜向移动的 QMenu; 子菜单也用同类构造, 逐级共享这套判定参数。"""

    def __init__(self, *args):
        super().__init__(*args)
        self._popup_bounds = None
        self._opens_left = False
        self._last_mouse = None
        self._aim_origin = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        # 精确计时器: 300ms 判定窗口不能被粗粒度系统定时器拖长
        self._hover_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._hover_timer.setInterval(300)
        self._hover_timer.timeout.connect(self._settle_hover)
        self.aboutToHide.connect(self._reset_hover)

    def add_submenu(self, title):
        """建一个同款子菜单: 子级也要有斜向移动保护, 不能用原生 addMenu(title)。"""
        submenu = AimMenu(title, self)
        self.addMenu(submenu)
        return submenu

    # ---- 区块：弹出边界 ----
    def exec_in_bounds(self, anchor, bounds):
        """在 bounds(地图视口)内弹出; 右侧/下方放不下就向左/上翻, 并夹回屏幕可用区。"""
        screen = QGuiApplication.screenAt(anchor)
        # 与屏幕可用区求交: 多屏/任务栏下 bounds 可能伸出屏幕, 不交会点到屏幕外
        self._popup_bounds = bounds.intersected(screen.availableGeometry()) if screen else bounds
        if self._popup_bounds.isEmpty():
            return self.exec(anchor)
        size = self.sizeHint()
        x, y = anchor.x(), anchor.y()
        # 右边放不下就翻到锚点左侧; 下边同理, 让菜单整体留在 bounds 内
        if x + size.width() > self._popup_bounds.right() + 1:
            x -= size.width()
        if y + size.height() > self._popup_bounds.bottom() + 1:
            y -= size.height()
        return self.exec(self._bounded_position(x, y, size))

    def _bounded_position(self, x, y, size):
        """把菜单左上角夹进 bounds, 保证整个菜单可见(不做滚动, 只挪位置)。"""
        bounds = self._popup_bounds
        return QPoint(
            max(bounds.left(), min(x, bounds.right() + 1 - size.width())),
            max(bounds.top(), min(y, bounds.bottom() + 1 - size.height())),
        )

    # ---- 区块：子菜单定位 ----
    def showEvent(self, event):
        """子菜单显示时决定开在父菜单左侧还是右侧, 并记下鼠标起点供斜向判定用。"""
        super().showEvent(event)
        parent = self.parentWidget()
        if not isinstance(parent, AimMenu):
            return

        origin = parent._last_mouse
        parent._hover_timer.stop()
        parent._aim_origin = None
        # 只有"从父菜单这一项展开"才记起点, 否则斜向判定没有可用的三角形顶点
        if origin is not None and parent.actionAt(parent.mapFromGlobal(origin)) == self.menuAction():
            parent._aim_origin = origin
        # 父菜单不是经 exec_in_bounds 弹出的(如原生 exec), 不接管子菜单定位
        if not parent._popup_bounds:
            return

        self._popup_bounds = parent._popup_bounds
        parent_rect = parent.frameGeometry()
        left_space = parent_rect.left() - self._popup_bounds.left()
        right_space = self._popup_bounds.right() - parent_rect.right()
        width = self.width()
        # 两侧都够宽就跟父菜单同向, 否则选空间大的一侧
        if left_space >= width and right_space >= width:
            self._opens_left = parent._opens_left
        else:
            self._opens_left = left_space > right_space
        x = parent_rect.left() - width if self._opens_left else parent_rect.right() + 1
        y = parent.mapToGlobal(parent.actionGeometry(self.menuAction()).topLeft()).y()
        self.move(self._bounded_position(x, y, self.size()))

    def _reset_hover(self):
        """清空悬停追踪; 隐藏/按键/按下时都要清, 防止旧起点污染下一次判定。"""
        self._hover_timer.stop()
        self._last_mouse = None
        self._aim_origin = None

    def _reset_ancestor_hover(self):
        """沿父链清状态: 被 grab 的 popup 可能收到祖先菜单的移动事件。"""
        parent = self.parentWidget()
        while isinstance(parent, AimMenu):
            parent._reset_hover()
            parent = parent.parentWidget()

    # ---- 区块：斜向移动判定 ----
    def _toward_submenu(self, origin, current, submenu):
        """判断鼠标是否落在"父菜单项 → 子菜单"的三角走廊内(含横向内缩)。"""
        bounds = submenu.frameGeometry()
        opens_left = bounds.center().x() < self.frameGeometry().center().x()
        direction = -1 if opens_left else 1
        edge_x = bounds.right() if opens_left else bounds.left()
        edge_distance = (edge_x - origin.x()) * direction
        progress_x = (current.x() - origin.x()) * direction
        inset = min(_AIM_SIDE_INSET, bounds.width() - 1)
        # 横向必须朝子菜单方向推进且不越过外缘(再放一点内缩); 往回走就不算走向子菜单
        if edge_distance <= 0 or not 0 < progress_x <= edge_distance + inset:
            return False

        # Continue both sides of the triangle into the submenu at the same angle.
        progress = progress_x / edge_distance
        top = origin.y() + (bounds.top() - _AIM_VERTICAL_MARGIN - origin.y()) * progress
        bottom = origin.y() + (bounds.bottom() + _AIM_VERTICAL_MARGIN - origin.y()) * progress
        return top <= current.y() <= bottom

    def mouseMoveEvent(self, event):
        """核心接管: 指针在往子菜单去的走廊里就压住 Qt 的关闭定时器; 偏出走廊则恢复默认行为。"""
        local = event.position().toPoint()
        current = event.globalPosition().toPoint()
        if event.buttons():
            super().mouseMoveEvent(event)
            return
        # 指针已移出本菜单: 若落在某个祖先菜单上, 交回 Qt 的路由
        if not self.rect().contains(local):
            parent = self.parentWidget()
            while isinstance(parent, AimMenu):
                if parent.frameGeometry().contains(current):
                    # Keep Qt's routing when the grabbed popup receives an ancestor's move.
                    super().mouseMoveEvent(event)
                    return
                parent = parent.parentWidget()
            # A move outside the cascade would otherwise start Qt's submenu close timer.
            self._reset_hover()
            self._reset_ancestor_hover()
            event.accept()
            return

        self._reset_ancestor_hover()
        # 记上一帧位置: 鼠标没动时不要重置悬停判定, 否则子菜单会被反复打开
        previous, self._last_mouse = self._last_mouse, current
        active = self.activeAction()
        submenu = active.menu() if active else None
        if submenu is None or not submenu.isVisible():
            self._hover_timer.stop()
            self._aim_origin = None
            super().mouseMoveEvent(event)
            return

        hovered = self.actionAt(local)
        # 仍停在已展开的项上: 只记起点, 不动 Qt 的激活状态
        if hovered == active:
            self._hover_timer.stop()
            if self._aim_origin is None:
                self._aim_origin = current
        elif current != previous:
            self._hover_timer.stop()
            origin = self._aim_origin if self._aim_origin is not None else previous
            selectable = hovered and hovered.isEnabled() and not hovered.isSeparator()
            if origin is not None and self._toward_submenu(origin, current, submenu):
                # Keep the apex from the departure so small vertical steps do not narrow the triangle.
                self._aim_origin = origin
                if selectable:
                    self._hover_timer.start()
            else:
                self._aim_origin = None
                if selectable:
                    # QMenu opens the selected submenu immediately via setActiveAction.
                    self.setActiveAction(hovered)
        event.accept()

    def _settle_hover(self):
        """延迟 300ms 后光标没再动才真正激活子菜单: 避免途经其他项时反复展开。"""
        self._aim_origin = None
        current = QCursor.pos()
        # 只有鼠标真的停下才激活: 定时器到点时还在动, 就等下一次判定
        if self.isVisible() and current == self._last_mouse:
            hovered = self.actionAt(self.mapFromGlobal(current))
            if hovered and hovered.isEnabled() and not hovered.isSeparator():
                self.setActiveAction(hovered)

    def mousePressEvent(self, event):
        self._reset_hover()
        self._reset_ancestor_hover()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        self._reset_hover()
        self._reset_ancestor_hover()
        super().keyPressEvent(event)
