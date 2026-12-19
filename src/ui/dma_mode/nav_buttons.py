"""数据链模式的扩展按钮：配置表 DMA_TABS + 图标按钮控件 DmaNavButton。

职责:
    定义“按钮 key / 中文名称 / 悬停提示 / 图标符号”的纯数据表 DMA_TABS，
    以及沿用侧栏导航按钮外观（自绘线性图标、选中琥珀色）的 DmaNavButton。
    前三个按钮仍用居中数字 1/2/3 占位，等用途确定后按下面的“换图标”说明替换；
    第四个按钮是“网络状态”（后端数据链连接状态页），已用信号格图标。
输入输出:
    DMA_TABS 是纯数据：增删条目即可增删按钮（按钮行按条目数自动均分宽度）；
    DmaNavButton(symbol, title, tooltip) 只负责外观，点击行为由 controller.py 连接。
被谁调用:
    src/ui/dma_mode/controller.py 在 mount() 里按 DMA_TABS 逐个创建按钮；
    其他界面不直接引用本模块。
注意:
    * 改按钮名称: 改 DMA_TABS 里对应条目的 label(无障碍名/默认 tooltip) 与 tooltip 文案。
    * 换按钮图标: 改 DmaNavButton._draw_symbol() 里对应 symbol 分支即可；
      坐标系是基类约定的 24×24 画布（原点已平移到按钮中心，不要自己再算按钮尺寸），
      图标颜色由本类按基类规则取（选中=琥珀 ACCENT、禁用=灰 DIM、其余=正文 TEXT）。
    * 想加第 5 个按钮: 在 DMA_TABS 末尾追加一条即可；页面在 pages.py 里懒创建，
      不需要改 main_window.py 的布局代码。
    * 本功能只做中文界面，文案直接写中文，不走 i18n.tr()。
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen

from ..nav_icons import NavButton
from .. import theme

# 扩展按钮配置表（顺序即按钮从左到右的顺序；1/2/3 占位，4=网络状态）
# key: 页面唯一标识（controller 用它做页面缓存键，不要与 live/library/phone 等重名即可）
# label: 按钮无障碍名/默认悬停提示（显示为 tooltip）
# tooltip: 悬停提示（写“待定”方便日后替换成正式说明）
# symbol: 图标符号名，对应 DmaNavButton._draw_symbol() 的分支
DMA_TABS = (
    {"key": "dma_func_1", "label": "地图设置", "tooltip": "地图设置", "symbol": "link_layers"},
    {
        "key": "dma_func_2",
        "label": "玩家设置",
        "tooltip": "玩家设置（本人识别、显示信息与数据展示圈）",
        "symbol": "link_player",
    },
    {
        "key": "dma_func_3",
        "label": "弹药设置",
        "tooltip": "弹药设置（火箭弹和炸弹的显示与筛选）",
        "symbol": "link_ammo",
    },
    {"key": "dma_func_4", "label": "网络状态", "tooltip": "网络状态（后端数据链连接）", "symbol": "net"},
)


class DmaNavButton(NavButton):
    """数据链扩展按钮：沿用 NavButton 的侧栏外观，换成占位数字（1/2/3）或信号格（网络状态）图标。

    基类 NavButton 的 paintEvent 对未知 symbol 只画背景/焦点、不画图标，
    所以这里先调基类把按钮底和选中态画好，再叠一层自己的 24×24 图标。
    """

    def __init__(self, symbol: str, title: str, tooltip: str | None = None, parent=None):
        super().__init__(symbol, title, parent)
        # 基类把 title 同时用作 tooltip/无障碍名；扩展按钮额外允许更详细的 tooltip
        if tooltip:
            self.setToolTip(tooltip)

    def paintEvent(self, event) -> None:
        """先让基类画按钮背景/选中态，再按基类同款颜色画本类图标。"""
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        # 颜色规则与 nav_icons.NavButton 保持一致：禁用灰、选中琥珀、其余正文白
        color = theme.DIM if not self.isEnabled() else theme.ACCENT if self.isChecked() else theme.TEXT
        p.setPen(QPen(QColor(color), 1.4, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        # 与基类相同：所有坐标按 24×24 画布写，这里只平移到按钮中心
        p.translate(self.width() / 2 - 12, self.height() / 2 - 12)
        self._draw_symbol(p)
        p.end()

    def _draw_symbol(self, p: QPainter) -> None:
        """在 24×24 坐标系里画图标：dma1~dma3 为数字占位，net 为网络状态信号格。

        换图标方法:
            1) 简单图形: 直接改对应分支的 p.drawXxx(...) 调用；
            2) 新增图标: 加一个 elif self.symbol == "你的符号" 分支，并在 DMA_TABS 里引用；
            3) 用现成图标: 可把某个分支换成 p.drawPixmap/绘制 QPainterPath 的写法；
               颜色仍建议用上面 paintEvent 传入的 pen（本方法里通过 p.pen() 取当前色）。
        """
        if self.symbol == "link_player":

            # 人物头部

            p.drawEllipse(
                QPointF(12, 7),
                4,
                4,
            )

            # 肩部轮廓

            p.drawArc(
                QRectF(3, 13, 18, 14),
                0,
                180 * 16,
            )

            p.drawLine(
                QPointF(3, 20),
                QPointF(21, 20),
            )

            return

        if self.symbol == "link_layers":

            # 上层菱形

            p.drawLine(
                QPointF(2.7, 7),
                QPointF(12, 2.7),
            )

            p.drawLine(
                QPointF(12, 2.7),
                QPointF(21.3, 7),
            )

            # 两层折线

            for y in (7, 11.6):

                p.drawLine(
                    QPointF(2.7, y),
                    QPointF(12, y + 4.3),
                )

                p.drawLine(
                    QPointF(12, y + 4.3),
                    QPointF(21.3, y),
                )

            # 底部滑杆

            p.drawLine(
                QPointF(3, 20),
                QPointF(13, 20),
            )

            p.drawEllipse(
                QPointF(15.1, 20),
                2.1,
                2.1,
            )

            p.drawLine(
                QPointF(17.2, 20),
                QPointF(21, 20),
            )

            return

        if self.symbol == "link_ammo":
            # 斜向右上方的火箭弹，沿用导航栏的线宽和状态色。
            p.save()
            p.translate(12, 12)
            p.rotate(45)
            body = QPainterPath(QPointF(0, -12))
            body.quadTo(3.2, -8.6, 3.2, -4)
            body.lineTo(3.2, 1.5)
            body.lineTo(6.2, 5.5)
            body.lineTo(6.2, 9)
            body.lineTo(2.7, 7)
            body.lineTo(-2.7, 7)
            body.lineTo(-6.2, 9)
            body.lineTo(-6.2, 5.5)
            body.lineTo(-3.2, 1.5)
            body.lineTo(-3.2, -4)
            body.quadTo(-3.2, -8.6, 0, -12)
            body.closeSubpath()
            p.drawPath(body)
            p.drawLine(QPointF(-3.2, -4), QPointF(3.2, -4))
            p.drawLine(QPointF(0, 9.5), QPointF(0, 12.5))
            p.restore()
            return

        if self.symbol == "net":
            self._draw_network(p)
            return
        if self.symbol not in ("dma1", "dma2", "dma3"):
            return
        number = self.symbol[-1]
        # 占位样式：24×24 里画一个圆角方框 + 居中数字
        p.drawRoundedRect(QRectF(4, 4, 16, 16), 3, 3)
        font = QFont(p.font())
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        p.drawText(QRectF(4, 4, 16, 16), Qt.AlignmentFlag.AlignCenter, number)

    def _draw_network(self, p: QPainter) -> None:
        """网络状态图标：4 根递增竖条（信号格），“信号/状态”语义在小尺寸下最直白。

        坐标仍在 24×24 画布内：x=4.5/9.5/14.5/19.5，底边 y=20，顶端 15/11/7/3。
        线宽比基类 1.4 略粗（2.2），让它在 40px 按钮里看起来像“柱”而不是细线；
        颜色沿用 paintEvent 已设置好的 pen（选中琥珀 / 正文白 / 禁用灰自动生效）。
        """
        pen = p.pen()
        pen.setWidthF(2.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        for x, top in ((4.5, 15), (9.5, 11), (14.5, 7), (19.5, 3)):
            p.drawLine(QPointF(x, 20), QPointF(x, top))
