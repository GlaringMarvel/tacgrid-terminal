"""自绘标题栏与窗口边缘；移动/缩放优先交给系统，保留正常窗口行为。

职责: 无边框主窗口的标题栏(拖动/双击最大化/最小化/关闭)、四边+四角缩放热区与窗口状态同步。
输入/输出: 输入宿主 QMainWindow; 输出原生窗口行为(拖动/缩放/贴靠)与标题按钮点击, 不碰业务数据。
被谁调用: main_window.MainWindow 继承 FramelessWindow; windows_frame 由本文件 showEvent 在 Windows 上懒加载。
注意: 优先用 startSystemMove/startSystemResize(系统原生贴靠与多屏表现); Qt 回退分支只在平台不支持时走。
"""
from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QHBoxLayout, QLabel, QMainWindow, QWidget

from ..i18n import tr
from . import theme


# ---- 区块：标题栏按钮 ----


class CaptionButton(QAbstractButton):
    """标题栏按钮: 自绘最小化/最大化(还原)/关闭图标与悬停态。

    注意: 不画可见文字, 标签只进 tooltip/无障碍名; Windows 上最大化按钮的贴靠菜单由 windows_frame 接管。
    """

    def __init__(self, action, parent=None):
        super().__init__(parent)
        self.action = action
        self.restore = False
        self._native_hover = False
        self.setFixedSize(44, 36)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_label({"sidebar": tr("收起侧栏"), "fullscreen": tr("进入全屏"), "minimize": tr("最小化"),
                        "maximize": tr("最大化"), "close": tr("关闭")}[action])

    def set_label(self, text):
        """只设提示与无障碍名: 图标按钮没有可见文字。"""
        self.setToolTip(text)
        self.setAccessibleName(text)

    def set_native_hover(self, hover):
        """Windows 原生非客户区悬停状态, 由 windows_frame 喂入, 与 Qt 的 underMouse 互补。"""
        if self._native_hover != hover:
            self._native_hover = hover
            self.update()

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        hover = self._native_hover or self.underMouse() or self.isDown()
        fill = theme.DANGER if hover and self.action == "close" else theme.RAISED if hover else theme.PANEL
        p.fillRect(self.rect(), QColor(fill))
        p.setPen(QPen(QColor(theme.TEXT), 1.3))
        x, y = self.width() // 2, self.height() // 2
        if self.action == "sidebar":
            p.drawRect(x - 8, y - 6, 16, 12)
            p.drawLine(x + 3, y - 6, x + 3, y + 6)
            tip, tail = (-5, -2) if self.restore else (-2, -5)
            p.drawLine(x + tail, y - 3, x + tip, y)
            p.drawLine(x + tail, y + 3, x + tip, y)
        elif self.action == "fullscreen":
            corner, end = (3, 7) if self.restore else (7, 3)
            for dx in (-1, 1):
                for dy in (-1, 1):
                    cx, cy = x + dx * corner, y + dy * corner
                    p.drawLine(cx, cy, x + dx * end, cy)
                    p.drawLine(cx, cy, cx, y + dy * end)
        elif self.action == "minimize":
            p.drawLine(x - 5, y + 3, x + 5, y + 3)
        elif self.action == "close":
            p.drawLine(x - 4, y - 4, x + 4, y + 4)
            p.drawLine(x - 4, y + 4, x + 4, y - 4)
        elif self.restore:
            p.drawRect(x - 2, y - 6, 8, 8)
            p.fillRect(x - 5, y - 3, 8, 8, QColor(fill))
            p.drawRect(x - 5, y - 3, 8, 8)
        else:
            p.drawRect(x - 5, y - 5, 10, 10)
        if self.hasFocus():
            p.setPen(QPen(QColor(theme.ACCENT), 1))
            p.drawRoundedRect(self.rect().adjusted(3, 3, -3, -3), 3, 3)
        p.end()


# ---- 区块：拖动区域 ----


class TitleDragArea(QWidget):
    """标题栏空白区: 系统拖动 + 双击最大化; 平台不支持系统移动时用鼠标事件回退。"""

    def __init__(self, window):
        super().__init__()
        self.window = window
        self._press = None
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 0, 8, 0)
        title = QLabel(tr("WT  ·  战术终端"))
        title.setObjectName("windowTitleText")
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        row.addWidget(title)
        row.addStretch(1)
        self.setToolTip(tr("拖动移动窗口，双击最大化或还原"))

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press = None
            self.window.toggle_maximized()
            event.accept()

    def mousePressEvent(self, event):
        """按下左键优先交给系统移动; 平台不支持时才走 Qt 回退(最大化时先还原再按光标比例定位)。"""
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        handle = self.window.windowHandle()
        if handle and handle.startSystemMove():
            event.accept()
            return
        # 不支持系统移动的窗口平台使用拖动回退。
        pos = event.globalPosition().toPoint()
        if self.window.isMaximized():
            fraction = event.position().x() / max(1, self.width())
            self.window.showNormal()
            self.window.move(pos.x() - int(self.window.width() * fraction), pos.y() - 18)
        self._press = pos - self.window.pos()
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.window.move(event.globalPosition().toPoint() - self._press)
            event.accept()

    def mouseReleaseEvent(self, event):
        self._press = None
        super().mouseReleaseEvent(event)


# ---- 区块：缩放计算与边缘热区 ----


def resized_rect(rect, delta, edges, minimum, maximum):
    """回退缩放：钉住对边，遵守 Qt 布局的最小/最大尺寸。"""
    result = QRect(rect)
    if edges & Qt.Edge.LeftEdge:
        width = min(maximum.width(), max(minimum.width(), rect.width() - delta.x()))
        result.setLeft(rect.right() - width + 1)
    elif edges & Qt.Edge.RightEdge:
        result.setWidth(min(maximum.width(), max(minimum.width(), rect.width() + delta.x())))
    if edges & Qt.Edge.TopEdge:
        height = min(maximum.height(), max(minimum.height(), rect.height() - delta.y()))
        result.setTop(rect.bottom() - height + 1)
    elif edges & Qt.Edge.BottomEdge:
        result.setHeight(min(maximum.height(), max(minimum.height(), rect.height() + delta.y())))
    return result


class ResizeEdge(QWidget):
    """一条边/角的缩放热区: 优先系统缩放, 平台不支持时才按 resized_rect 回退。"""

    def __init__(self, window, edges, cursor):
        super().__init__(window)
        self.window = window
        self.edges = edges
        self._press = None
        self.setCursor(cursor)
        self.setObjectName("windowResizeEdge")
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self.window.isMaximized():
            return
        handle = self.window.windowHandle()
        if not handle or not handle.startSystemResize(self.edges):
            self._press = (event.globalPosition().toPoint(), self.window.geometry())
        event.accept()

    def mouseMoveEvent(self, event):
        if self._press and event.buttons() & Qt.MouseButton.LeftButton:
            point, rect = self._press
            minimum = self.window.minimumSize().expandedTo(self.window.minimumSizeHint())
            self.window.setGeometry(resized_rect(rect, event.globalPosition().toPoint() - point,
                                                self.edges, minimum, self.window.maximumSize()))
            event.accept()

    def mouseReleaseEvent(self, event):
        self._press = None
        super().mouseReleaseEvent(event)


# ---- 区块：无边框主窗口 ----


class FramelessWindow(QMainWindow):
    """无边框主窗口骨架: 把自绘标题栏放到菜单栏位置, 状态变化时同步按钮与热区。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._native_frame = None
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.title_bar = QWidget(self)
        self.title_bar.setObjectName("windowTitleBar")
        self.title_bar.setFixedHeight(36)
        row = QHBoxLayout(self.title_bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.title_drag = TitleDragArea(self)
        row.addWidget(self.title_drag, 1)
        self.view_controls = QWidget(self.title_bar)
        controls = QHBoxLayout(self.view_controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(0)
        row.addWidget(self.view_controls)
        self.caption_buttons = {}
        for name, callback in (("minimize", self.showMinimized), ("maximize", self.toggle_maximized),
                               ("close", lambda: self.close())):
            button = CaptionButton(name, self.title_bar)
            button.clicked.connect(callback)
            row.addWidget(button)
            self.caption_buttons[name] = button
        self.setMenuWidget(self.title_bar)
        E, C = Qt.Edge, Qt.CursorShape
        specs = ((E.LeftEdge, C.SizeHorCursor), (E.RightEdge, C.SizeHorCursor),
                 (E.TopEdge, C.SizeVerCursor), (E.BottomEdge, C.SizeVerCursor),
                 (E.TopEdge | E.LeftEdge, C.SizeFDiagCursor),
                 (E.TopEdge | E.RightEdge, C.SizeBDiagCursor),
                 (E.BottomEdge | E.LeftEdge, C.SizeBDiagCursor),
                 (E.BottomEdge | E.RightEdge, C.SizeFDiagCursor))
        self.resize_edges = [ResizeEdge(self, edges, cursor) for edges, cursor in specs]
        self.statusBar().setSizeGripEnabled(False)

    def add_view_button(self, name, callback):
        button = CaptionButton(name, self.view_controls)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.clicked.connect(callback)
        self.view_controls.layout().addWidget(button)
        self.caption_buttons[name] = button

    def set_fullscreen(self, on):
        """复用同一组操作按钮。Qt 负责当前屏幕和普通窗口几何的恢复。"""
        layout = self.centralWidget().layout()
        controls = self.view_controls
        if on:
            self._was_maximized = self.isMaximized()
            self._window_margins = layout.contentsMargins()
            self.title_bar.hide()
            self.statusBar().hide()
            layout.setContentsMargins(0, 0, 0, 0)
            controls.setParent(self)
            controls.adjustSize()
            self.setAttribute(Qt.WA_Hover, True)
            if self.isVisible():
                self.showFullScreen()
            else:
                # 启动恢复只设置状态，由启动入口统一 show。
                self.setWindowState(Qt.WindowFullScreen)
            self._place_view_controls()
        else:
            self.setAttribute(Qt.WA_Hover, False)
            self.title_bar.layout().insertWidget(1, controls)
            controls.show()
            self.title_bar.show()
            self.statusBar().show()
            layout.setContentsMargins(self._window_margins)
            if self._was_maximized:
                self.showMaximized()
            else:
                self.showNormal()
            if self._native_frame:
                self._native_frame.install()

    def _place_view_controls(self):
        if self.isFullScreen():
            self.view_controls.move(self.width() - self.view_controls.width(), 0)

    def event(self, event):
        kind = event.type()
        if kind in (QEvent.HoverMove, QEvent.HoverEnter, QEvent.Leave, QEvent.WindowDeactivate) and self.isFullScreen():
            controls = self.view_controls
            if kind in (QEvent.Leave, QEvent.WindowDeactivate):
                controls.hide()
            else:
                # 从右上角进入后扩大热区，移向按钮时不闪退。
                area = controls.geometry()
                if controls.isHidden():
                    area.setHeight(12)
                else:
                    area.adjust(-8, 0, 0, 8)
                show = area.contains(event.position().toPoint())
                if show and controls.isHidden():
                    controls.raise_()
                controls.setVisible(show)
        return super().event(event)

    def showEvent(self, event):
        """首次显示时在 Windows 上懒装 WindowsFrame; 其他平台保持纯 Qt 回退。"""
        super().showEvent(event)
        if QApplication.platformName() == "windows":
            if self._native_frame is None:
                from .windows_frame import WindowsFrame
                self._native_frame = WindowsFrame(self)
            if not self.isFullScreen():
                self._native_frame.install()

    def nativeEvent(self, event_type, message):
        """把 Windows 原生消息转给 WindowsFrame; 它处理了就不再交给 Qt 默认逻辑。"""
        frame = getattr(self, "_native_frame", None)
        if frame is not None and event_type == b"windows_generic_MSG":
            handled, result = frame.handle(message)
            if handled:
                return True, result
        return super().nativeEvent(event_type, message)

    def toggle_maximized(self):
        """最大化↔还原(标题按钮和双击标题栏共用)。"""
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def _place_edges(self):
        """按窗口尺寸重排 8 个缩放热区; 最大化/全屏时隐藏(尺寸已由系统接管)。"""
        if not hasattr(self, "resize_edges"):
            return
        w, h, b, corner = self.width(), self.height(), 5, 10
        rects = (QRect(0, corner, b, h - 2 * corner), QRect(w - b, corner, b, h - 2 * corner),
                 QRect(corner, 0, w - 2 * corner, b), QRect(corner, h - b, w - 2 * corner, b),
                 QRect(0, 0, corner, corner), QRect(w - corner, 0, corner, corner),
                 QRect(0, h - corner, corner, corner), QRect(w - corner, h - corner, corner, corner))
        for edge, rect in zip(self.resize_edges, rects):
            edge.setGeometry(rect)
            edge.setVisible(not (self.isMaximized() or self.isFullScreen()))
            edge.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_edges()
        self._place_view_controls()

    def changeEvent(self, event):
        """窗口状态变化: 更新最大化按钮的图标/提示, 并重排缩放热区。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "caption_buttons"):
            button = self.caption_buttons["maximize"]
            button.set_native_hover(False)
            button.restore = self.isMaximized()
            button.set_label(tr("还原") if button.restore else tr("最大化"))
            button.update()
            self._place_edges()
