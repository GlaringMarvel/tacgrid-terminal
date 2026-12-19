"""战场事件面板：按归属染色的击杀/伤害文本流。

行数由 maximumBlockCount 硬截断 —— 重连补收/刷屏时也不会把 UI 线程拖死。
第一人称改写与分类来自 src/agent/events.py，这里只管显示。

职责: 把 build_feed() 产出的 FeedItem 渲染成按归属染色的 HTML 行(时间 + 符号 + 文案)。
输入/输出: add_items() 只追加; 无返回值; 行数封顶交给 maximumBlockCount, 超出自动丢最旧。
被谁调用: main_window 每拿到一批新事件调 add_items(); 换局/重开时 clear_feed()。
注意: 玩家名/文案是外部输入, 拼 HTML 前必须 _esc() 转义, 否则 <>& 会把结构冲坏。
"""
from __future__ import annotations

from typing import Iterable, Optional

from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import QFrame, QPlainTextEdit, QWidget

# 分类 -> (颜色, 是否加粗, 前缀)
_STYLE: dict[str, tuple[str, bool, str]] = {
    "self_action": ("#b8860b", True, "★"),      # 我的战果
    "self_victim": ("#ff2d2d", True, "☠"),      # 我被击落
    "enemy_action": ("#c0392b", False, "▲"),    # 敌方行动(危险)
    "unknown": ("#8e8e93", False, "·"),         # 推不出阵营
}
_MAX_LINES = 400


def _esc(s: str) -> str:
    """HTML 转义: 玩家名/文案含 <>& 时不转义会破坏富文本结构。"""
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


class EventPanel(QPlainTextEdit):
    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setMaximumBlockCount(_MAX_LINES)
        f = QFont("Consolas")       # 等宽: 时间戳与符号对齐; 中文回落到系统字体
        f.setStyleHint(QFont.Monospace)
        f.setPointSize(9)
        self.setFont(f)
        self.setFrameShape(QFrame.Shape.NoFrame)

    # ------------------------------------------------------------------ public
    def add_items(self, items: Iterable) -> None:
        """整批拼接后一次 appendHtml: 逐条 append 会触发多次重排, 刷屏时明显变卡。"""
        html: list[str] = []
        for it in items or ():
            color, bold, mark = _STYLE.get(getattr(it, "category", "unknown"), _STYLE["unknown"])
            t = float(getattr(it, "time", 0.0) or 0.0)
            # 局内秒 → mm:ss; 超过 1 小时分钟继续累加, 不截断
            stamp = f"{int(t // 60):02d}:{int(t % 60):02d}"
            body = _esc(getattr(it, "display", "") or getattr(it, "text", ""))
            weight = "font-weight:bold;" if bold else ""
            html.append(f'<div style="color:{color};{weight}">'
                        f'<span style="color:#7a7a7a">[{stamp}]</span> {mark} {body}</div>')
        if html:
            self.appendHtml("".join(html))

    def clear_feed(self) -> None:
        self.setPlainText("")

    def row_count(self) -> int:
        # 空文档也占 1 个 block, 要单独返回 0
        return 0 if self.document().isEmpty() else self.blockCount()
