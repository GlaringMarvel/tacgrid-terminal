"""One in-progress circle or polygon in the tactical map view.

职责: 区域绘制交互的临时状态机: 圆形拖拽 / 三点定圆 / 多边形逐点加点, 只维护草稿不直接落盘。
输入/输出: map_view 把鼠标事件转成 press/move/release; commit() 校验后调 view._save_area_change()。
被谁调用: map_view.start_area_edit() 构造; 绘制中鼠标/键盘(Enter 提交、Backspace 撤回、Esc 取消)转发进来。
注意: 坐标一律归一化 (cx, cy)∈[0,1]; close() 必须还原鼠标跟踪与拖拽模式, 否则地图视图行为被改坏。
"""
import math

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsEllipseItem, QGraphicsItem, QGraphicsPathItem, QGraphicsView

from ..i18n import tr
from ..store.areas import AREA_TYPES, MAX_AREAS, MAX_VERTICES, Area, circle_through_points
from .area_items import area_path, area_style


# ---- 区块：绘制状态机 ----
class AreaEditor:
    """一次区域绘制会话; 进入时接管视图鼠标状态, close() 时还原。"""

    def __init__(self, view, kind, mode, existing):
        self.view = view
        self.kind = kind
        self.three_points = mode == "circle_three_points"
        self.shape = "circle" if self.three_points else mode
        self.existing = existing
        # 记住开始编辑时的方案: 提交前若地图已切走, commit() 会拒绝, 避免写进另一套方案
        self.scheme = view.current_scheme()
        self.vertices = []
        self.circle = None
        self.pressed = None
        self.center = None
        self.preview = QGraphicsPathItem()
        self.preview.setZValue(1.5)
        pen, brush = area_style(kind, highlighted=True)
        self.preview.setPen(pen)
        self.preview.setBrush(brush)
        self.preview.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        view.scene().addItem(self.preview)
        self.point_items = []
        if self.three_points:
            for _ in range(3):
                dot = QGraphicsEllipseItem(-3, -3, 6, 6, self.preview)
                # 固定屏幕像素大小: 否则地图一放大, 圆周点就跟着变成大圆斑
                dot.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations)
                dot.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                dot.setPen(QPen(QColor("#ffffff"), 1))
                dot.setBrush(QBrush(pen.color()))
                dot.hide()
                self.point_items.append(dot)
        # 记下视图原状态, close() 负责还原: 地图其它逻辑也在用这两个开关
        self.mouse_tracking = view.viewport().hasMouseTracking()
        view.viewport().setMouseTracking(True)
        view.setDragMode(QGraphicsView.DragMode.NoDrag)
        view.setFocus(Qt.FocusReason.MouseFocusReason)
        if self.three_points:
            self._hint_next_point()
        else:
            instructions = (tr("拖拽画圆 · Esc 取消") if self.shape == "circle" else
                            tr("点击添加顶点 · Enter 保存 · Backspace 撤回 · Esc 取消"))
            view._hint(f"{tr(AREA_TYPES[kind])} · {instructions}")

    def _hint_next_point(self, error=None):
        """刷新三点定圆提示; error 非空时把上次的校验错误拼在提示开头。"""
        prefix = error or tr(AREA_TYPES[self.kind])
        self.view._hint(tr('{0} · 点击第 {1} 个圆周点 · Backspace 撤回 · Esc 取消', prefix, len(self.vertices) + 1))

    def _circle_through(self, point):
        return circle_through_points(*self.vertices, point, self.view._img_w, self.view._img_h)

    def close(self):
        """收尾: 移除草稿图元, 并把视图的鼠标跟踪/拖拽模式还原成进入前的样子。"""
        self.view.scene().removeItem(self.preview)
        self.view.viewport().setMouseTracking(self.mouse_tracking)
        self.view.setDragMode(QGraphicsView.DragMode.RubberBandDrag)

    def _map_point(self, viewport_pos):
        """视口坐标 → 归一化地图坐标; 是否落在 [0,1] 内由调用方用 _inside() 判断。"""
        p = self.view.mapToScene(viewport_pos)
        return p.x() / self.view._img_w, p.y() / self.view._img_h

    @staticmethod
    def _inside(point):
        return all(0 <= value <= 1 for value in point)

    # ---- 区块：鼠标交互 ----
    def press(self, position):
        """记录按下起点(起点须在界内); 圆形拖拽模式下顺便把这里定成圆心。"""
        self.view.setFocus(Qt.FocusReason.MouseFocusReason)
        point = self._map_point(position)
        self.pressed = position if self._inside(point) else None
        if self.shape == "circle" and not self.three_points and self.pressed is not None:
            self.center = point
            self.move(position)

    def move(self, position):
        """拖拽中更新圆半径或橡皮筋预览; 指针移出地图时只清预览, 不改已落地的点。"""
        point = self._map_point(position)
        if self.shape == "circle" and not self.three_points and self.pressed is not None:
            cx, cy = self.center
            w, h = self.view._img_w, self.view._img_h
            # 半径按底图短边归一化, 与 store.areas 的存储口径保持一致
            radius = math.hypot((point[0] - cx) * w, (point[1] - cy) * h) / min(w, h)
            self.circle = cx, cy, radius
        self.redraw(point if self._inside(point) else None)

    def release(self, position):
        """松手结算: 圆形直接提交; 点类形状只有位移 ≤4px 才算一次点击加点。"""
        if self.pressed is None:
            return
        self.move(position)
        pressed, self.pressed = self.pressed, None
        if self.shape == "circle" and not self.three_points:
            self.commit()
            return
        # 位移 ≤4px 视为点击而不是拖拽: 手抖不该把顶点加歪
        if (position - pressed).manhattanLength() <= 4:
            point = self._map_point(position)
            if self.three_points:
                self._add_circle_point(point)
                return
            if self._inside(point) and len(self.vertices) < MAX_VERTICES:
                self.vertices.append(point)
            elif len(self.vertices) == MAX_VERTICES:
                self.view._hint(tr('最多 {0} 个顶点 · Enter 保存 · Backspace 撤回', MAX_VERTICES))
        self.redraw()

    def _add_circle_point(self, point):
        """三点定圆: 第 3 个点算出圆后立即提交; 第 2 个点只生成预览。"""
        if not self._inside(point) or len(self.vertices) == 3:
            self.redraw()
            return
        if point in self.vertices:
            self._hint_next_point(tr("圆周点不能重复"))
            self.redraw()
            return
        if len(self.vertices) == 2:
            try:
                self.circle = self._circle_through(point)
            except ValueError as exc:
                self._hint_next_point(str(exc))
                self.redraw()
                return
        self.vertices.append(point)
        self.redraw()
        if self.circle is None:
            self._hint_next_point()
        else:
            self.commit()

    def redraw(self, cursor=None):
        """按当前几何重画草稿; cursor 是尚未落地的鼠标位置(多边形橡皮筋 / 三点定圆预览)。"""
        geometry = self.circle if self.shape == "circle" else self.vertices
        if self.shape == "polygon" and geometry and cursor is not None:
            geometry = [*geometry, cursor]
        if self.three_points and len(self.vertices) == 2 and cursor is not None:
            try:
                geometry = self._circle_through(cursor)
            except ValueError:
                pass  # A third point that cannot be saved has no circle preview.
        w, h = self.view._img_w, self.view._img_h
        path = area_path(self.shape, geometry, w, h) if geometry else QPainterPath()
        # 圆形草稿裁到映射区里: 圆心允许在图外, 但预览不能画到画布之外
        if self.shape == "circle" and geometry:
            frame = QPainterPath()
            frame.addRect(QRectF(0, 0, w, h))
            path = path.intersected(frame)
        self.preview.setPath(path)
        for i, dot in enumerate(self.point_items):
            if i < len(self.vertices):
                x, y = self.vertices[i]
                dot.setPos(x * w, y * h)
                dot.show()
            else:
                dot.hide()

    def undo(self):
        """撤回最后一个圆周点/顶点; 三点定圆退到不足 3 点时连算好的圆心一起清掉。"""
        if (self.three_points or self.shape == "polygon") and self.vertices:
            self.vertices.pop()
            if self.three_points:
                self.circle = None
                self._hint_next_point()
            self.redraw()

    # ---- 区块：校验与提交 ----
    def commit(self):
        """校验并保存区域; 失败只更新提示, 编辑状态保留让用户改正后重试。"""
        # 拖动中或方案已被切换时不提交: 否则区域会被写进另一套方案
        if self.pressed is not None or self.view.current_scheme() is not self.scheme:
            return
        if self.three_points and self.circle is None:
            self._hint_next_point(tr("需要三个圆周点"))
            return
        try:
            if self.existing is None and len(self.scheme.areas) >= MAX_AREAS:
                raise ValueError(tr('每套方案最多保存 {0} 个区域', MAX_AREAS))
            if self.shape == "circle" and not self.three_points and self.circle and self.circle[2] > 1:
                raise ValueError(tr("区域坐标或半径超出范围"))
            area = Area.new(self.kind, self.shape,
                            self.circle if self.shape == "circle" else self.vertices,
                            area_id=self.existing.id if self.existing else None)
        except ValueError as exc:
            edit = (tr("Backspace 撤回") if self.three_points else
                    tr("重新拖拽") if self.shape == "circle" else tr("Backspace 撤回或继续添加顶点"))
            self.view._hint(tr('{0} · {1} · Esc 取消', exc, edit))
            return
        # 保存失败不退出编辑器: 用户可按 Enter 重试, 或 Backspace 撤回后继续改
        if self.view._save_area_change(self.existing, area):
            self.view.cancel_area_edit()
            self.view._hint(tr("区域已保存"), 3000)
        elif self.view._area_editor is self:
            undo = tr(" · Backspace 撤回") if self.three_points else ""
            self.view._hint(tr('区域未保存 · Enter 重试{0} · Esc 取消', undo))
