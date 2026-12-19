"""Import a share code with a separate, read-only map preview.

职责: 粘贴分享码 → 离线解码 → 在独立只读预览图上画标点/连线/区域 → 确认后另存为新方案。
输入/输出: 输入分享码文本与所选地图; 成功时设置 self.saved_scheme 并 accept(), 取消/失败不落盘。
被谁调用: main_window 的"导入方案"入口构造并 exec(); 保存时调 win.save_imported_scheme()。
注意: 预览必须复用 area_items / scheme_path_item, 否则"预览看到的"和"保存后看到的"会不一致。
"""
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QGraphicsItem, QGraphicsScene, QGraphicsView,
    QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from ..i18n import map_name, tr
from ..agent import mapimg
from ..store import share_code
from .marker_icons import OUT_PX, marker_pixmap
from .area_items import AreaItem
from .scheme_path_item import SchemePathItem, visible_link_pairs


# ---- 区块：只读预览视图 ----
class _Preview(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.path_items: list[SchemePathItem] = []
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        # 以鼠标位置为锚点缩放: 拖看底图时不容易丢失参考位置
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setMinimumHeight(260)

    def fit(self):
        """缩放到整张底图并重排连线; 首次加载与窗口尺寸变化后调用。"""
        self.fitInView(self.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        self._layout_paths()

    def _layout_paths(self):
        """按当前缩放重排箭标: 字形是屏幕像素口径, 缩放后不重排会变形。"""
        for item in self.path_items:
            item.layout(self.transform().m11(), OUT_PX / 2)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.scene().sceneRect().isEmpty():
            self.fit()

    def wheelEvent(self, event):
        """滚轮缩放, 限制在 0.02~20 倍; 缩放后必须重排箭标。"""
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        # 限幅 0.02~20 倍: 防止滚过头后底图变成一片空白或只剩一个像素
        if .02 < self.transform().m11() * factor < 20:
            self.scale(factor, factor)
            self._layout_paths()
        event.accept()


# ---- 区块：导入对话框 ----
class ImportSchemeDialog(QDialog):
    def __init__(self, win):
        """搭界面; 地图列表来自 mapimg.list_maps(), 默认选中当前地图。"""
        super().__init__(win)
        self.win = win
        self.preview_scheme = None
        self.saved_scheme = None
        self.setWindowTitle(tr("导入标点方案"))
        self.resize(820, 760)
        body = QVBoxLayout(self)
        body.addWidget(QLabel(tr("1. 选择地图")))
        self.maps = QComboBox()
        for scene, _ in mapimg.list_maps(win.data_root):
            self.maps.addItem(map_name(scene), scene)
        # 默认选中当前地图: 多数导入就是同一张图
        index = self.maps.findData(win._scene)
        if index >= 0:
            self.maps.setCurrentIndex(index)
        body.addWidget(self.maps)
        body.addWidget(QLabel(tr("2. 粘贴分享码")))
        self.code = QPlainTextEdit()
        self.code.setPlaceholderText(tr("WT1.… 至 WT5.…（支持汉字短码）"))
        self.code.setMaximumHeight(90)
        body.addWidget(self.code)
        self.preview_button = QPushButton(tr("3. 预览方案"))
        self.preview_button.clicked.connect(self.show_preview)
        body.addWidget(self.preview_button)
        self.preview = _Preview()
        body.addWidget(self.preview, 1)
        self.message = QLabel(tr("请核对标点、路线和区域与地形的位置。滚轮缩放，拖动查看。"))
        self.message.setWordWrap(True)
        body.addWidget(self.message)
        self.name = QLineEdit(tr("导入的方案"))
        self.name.setPlaceholderText(tr("新方案名称"))
        body.addWidget(self.name)
        row = QHBoxLayout()
        self.save_button = QPushButton(tr("4. 保存为新方案"))
        self.save_button.setProperty("primary", True)
        self.save_button.setEnabled(False)
        self.save_button.clicked.connect(self.save_scheme)
        close = QPushButton(tr("取消"))
        close.clicked.connect(self.reject)
        row.addWidget(self.save_button)
        row.addWidget(close)
        body.addLayout(row)
        # 改地图或改码都作废旧预览: 否则保存按钮会用上一份解码结果
        self.maps.currentIndexChanged.connect(self.invalidate)
        self.code.textChanged.connect(self.invalidate)
        if not self.maps.count():
            self.preview_button.setEnabled(False)
            self.message.setText(tr("地图库中还没有底图，请先收录地图。"))

    def invalidate(self, *_args):
        """作废旧预览: 改地图/改码后必须重来, 防止拿上一份解码结果保存。"""
        self.preview_scheme = None
        self.save_button.setEnabled(False)
        self.preview.path_items.clear()
        self.preview.scene().clear()
        self.message.setText(tr("请点击预览，核对所选地图上的标点、路线和区域。"))

    def show_preview(self):
        """解码并画预览; 失败只更新提示文字, 用户可改了再试。"""
        self.invalidate()
        scene = self.maps.currentData()
        if not scene:
            return
        try:
            # decode 内部校验版本/长度/坐标范围, 非法码统一抛 ValueError
            scheme = share_code.decode(self.code.toPlainText(), scene)
        except ValueError as exc:
            self.message.setText(str(exc))
            return
        base = QPixmap(str(mapimg.map_cache_path(self.win.data_root, scene)))
        if base.isNull():
            self.message.setText(tr("所选地图的底图无法读取，请重新选择地图。"))
            return
        canvas = self.preview.scene()
        canvas.addPixmap(base)
        # 场景坐标 = 底图像素: 与 map_view 的 _img_w/_img_h 口径一致
        canvas.setSceneRect(0, 0, base.width(), base.height())
        for area in scheme.areas:
            canvas.addItem(AreaItem(area, base.width(), base.height()))
        # 归一化坐标乘底图尺寸: 标点与连线端点共用同一套像素坐标
        points = {marker.id: QPointF(marker.cx * base.width(), marker.cy * base.height())
                  for marker in scheme.markers}
        types = {marker.id: marker.type for marker in scheme.markers}
        for link, reverse in visible_link_pairs(scheme.paths):
            if link.from_id in points and link.to_id in points:
                line = SchemePathItem(link, points[link.from_id], points[link.to_id],
                                      types[link.from_id], types[link.to_id], reverse)
                line.setZValue(2)
                canvas.addItem(line)
                self.preview.path_items.append(line)
        for marker in scheme.markers:
            item = canvas.addPixmap(marker_pixmap(marker.type))
            # 图标以中心定位: marker_pixmap 画出的是一张 OUT_PX 见方的图
            item.setOffset(-OUT_PX / 2, -OUT_PX / 2)
            item.setPos(points[marker.id])
            item.setZValue(3)
            # 固定屏幕大小: 缩放预览时标点图标不被拉大
            item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
        self.preview.fit()
        self.preview_scheme = scheme
        self.save_button.setEnabled(True)
        # 出生区能绑任务, 保存后回主界面再绑; 这里提前提示一句
        hint = tr(" 保存后可通过「绑定任务…」为出生区选择对应任务。") if any(a.type == "rally" for a in scheme.areas) else ""
        self.message.setText(tr('{0} · {1} 个标点 · {2} 条可见连线 · {3} 个区域。确认位置后保存。{4}', scene, len(scheme.markers), sum((link.enabled for link in scheme.paths)), len(scheme.areas), hint))

    def save_scheme(self):
        """保存为新方案; 失败保留对话框, 用户可改名字或重试。"""
        scheme = self.preview_scheme
        if scheme is None:
            return
        scheme.name = self.name.text().strip() or tr("导入的方案")
        try:
            self.win.save_imported_scheme(scheme)
        except (OSError, ValueError) as exc:
            self.message.setText(tr('保存失败，可以重试。{0}', exc))
            return
        self.saved_scheme = scheme
        self.accept()
