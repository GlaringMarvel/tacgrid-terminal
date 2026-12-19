"""独立置顶透明小窗: 交战车型速览 + 威胁告警横幅(用户 2026-09-29 定稿"浮在游戏画面右侧")。

为什么是独立窗口而不是地图叠加层: 游戏窗口在最前时, 终端主窗口(连同地图叠加层)根本
看不见。本窗口无边框 / 置顶 / 半透明底 / **点击穿透**, 不抢游戏输入 —— 代价是不能拖拽,
位置默认贴屏幕右缘, 要挪就改 config.yaml → combat_overlay.x/y。

连杀、附近队友阵亡和交战车型共用紧凑卡片，各自显示倒计时。交战记录保留多条。

职责: 把交战伤害/威胁告警/聊天翻译渲染成自绘卡片, 按 TTL 自动过期; 只负责显示, 不判定归属。
输入/输出: add_damage()/banner()/add_translation() 推入内容; 无返回值, 内容与去重都归 main_window。
被谁调用: main_window 创建并 place_default(); 每批事件调 add_damage(); _threat_alert() 调 banner()。
注意: 窗口点击穿透(WindowTransparentForInput)不能拖拽, 位置只能改 config.yaml 的 combat_overlay.x/y。
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from ..agent.events import FeedItem, display_verb
from ..agent.threatwatch import NearbyDeathNotice, RampageNotice
from ..i18n import tr
from .scrolling_text import ScrollingLabel

# ---- 区块：配色常量 ----
_STREAK_AMBER = "#f2c578"
_NEARBY_ORANGE = "#ff9b76"
_DAMAGE_DEALT_GREEN = "#76dfba"
_DAMAGE_TAKEN_RED = "#ff89a4"


# ---- 区块：单张卡片 ----
class _CombatCard(QFrame):
    """小窗里的一张卡片; 长文本可选用滚动标签, 到期由悬浮窗统一清理。"""
    _VALUE_WIDTH = 64

    def __init__(self, parent: QWidget, *, scrolling: bool = True):
        super().__init__(parent)
        self.setObjectName("combatCard")
        self.setStyleSheet("QFrame#combatCard { background: rgba(22, 33, 40, 246); "
                           "border: 1px solid #42535d; border-radius: 7px; }")
        self.summary = ""
        self._duration = 0.0
        self._expires_at = 0.0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 7, 9, 7)
        layout.setSpacing(5)
        row = QHBoxLayout()
        row.setSpacing(7)
        layout.addLayout(row)

        self._accent = QFrame(self)
        self._accent.setFixedWidth(3)
        row.addWidget(self._accent)
        info = QVBoxLayout()
        info.setSpacing(1)
        row.addLayout(info)
        self.title = self._label(13, _STREAK_AMBER, bold=True)
        self.primary = self._label(15, "#f5f6f7", bold=True, scrolling=scrolling)
        self.secondary = self._label(12, "#afbdc7", scrolling=scrolling)
        self.detail = self._label(11, "#d1b481")
        for label in (self.title, self.primary, self.secondary, self.detail):
            info.addWidget(label)

        self.value = self._label(36, _STREAK_AMBER, bold=True)
        self.value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(self.value)

        self.progress = QProgressBar(self)
        self.progress.setAccessibleName(tr("提示剩余时间"))
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        layout.addWidget(self.progress)

    def _label(self, size: int, color: str, *, bold: bool = False, scrolling: bool = False) -> QLabel:
        """建一个带字号/颜色的标签; scrolling=True 用滚动标签, 否则普通 QLabel。"""
        label = ScrollingLabel(self) if scrolling else QLabel(self)
        label.setTextFormat(Qt.PlainText)
        self._style_label(label, size, color, bold=bold)
        return label

    @staticmethod
    def _style_label(label: QLabel, size: int, color: str, *, bold: bool) -> None:
        weight = "bold" if bold else "normal"
        label.setStyleSheet(f"color: {color}; background: transparent; "
                            f"font-size: {size}px; font-weight: {weight};")
        # 先 polish: 保证随后量文本宽度/取 fontMetrics 时用的是最终字体
        label.ensurePolished()

    def set_contents(self, *, title: str, primary: str, cue: str, color: str,
                     secondary: str = "", detail: str = "") -> None:
        """刷新整张卡片; 文本列宽取各行最大值, 数值列按位数自适应字号。"""
        self._accent.setStyleSheet(f"background: {color}; border-radius: 1px;")
        self._style_label(self.title, 13, color, bold=True)
        self.progress.setStyleSheet("QProgressBar { border: none; border-radius: 1px; background: #32414b; }"
                                    f" QProgressBar::chunk {{ background: {color}; border-radius: 1px; }}")
        fields = ((self.title, title), (self.primary, primary), (self.secondary, secondary), (self.detail, detail))
        text_width = min(152, max(label.fontMetrics().horizontalAdvance(text) for label, text in fields))
        for label, text in fields:
            label.setFixedWidth(text_width)
            label.setText(text if isinstance(label, ScrollingLabel)
                          else label.fontMetrics().elidedText(text, Qt.ElideRight, text_width))
            label.setVisible(bool(text))

        # 数值位数越多字号越小: 两位保持 36px, 更长的按比例缩, 不撑破固定列宽
        size = max(18, 36 - 4 * max(0, len(cue) - 2))
        self._style_label(self.value, size, color, bold=True)
        advance = self.value.fontMetrics().horizontalAdvance(cue)
        if advance + 2 > self._VALUE_WIDTH:
            size = max(12, size * (self._VALUE_WIDTH - 2) // advance)
            self._style_label(self.value, size, color, bold=True)
        self.value.setText(cue)
        value_width = min(self._VALUE_WIDTH, self.value.fontMetrics().horizontalAdvance(cue) + 2)
        self.value.setFixedWidth(value_width)
        row_spacing = 7 * 2
        # 手工算宽: 透明置顶窗里布局自动尺寸不可靠, 钉死宽度才能让多张卡片右缘对齐
        self.setFixedWidth(18 + 3 + row_spacing + text_width + value_width)

    def start(self, now: float, seconds: float) -> None:
        self._duration = float(seconds)
        self._expires_at = now + self._duration
        self.progress.setValue(self.progress.maximum())

    def update_progress(self, now: float) -> bool:
        """推进倒计时进度条; 返回 False 表示已到期, 由调用方负责移除卡片。"""
        remaining = self._expires_at - now
        if remaining <= 0:
            return False
        self.progress.setValue(round(self.progress.maximum() * min(1.0, remaining / self._duration)))
        return True


# ---- 区块：悬浮窗主体 ----
class CombatOverlay(QWidget):
    """只读悬浮窗。clock 可注入(测试用假时钟驱动过期)。"""

    def __init__(self, ttl: float = 8.0, max_rows: int = 6, clock=None, parent=None):
        super().__init__(parent,
                         Qt.Tool | Qt.FramelessWindowHint
                         | Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)   # 弹出时不抢焦点(游戏不被切出去)
        self.setObjectName("combatOverlay")
        self.setStyleSheet("QWidget#combatOverlay { background: transparent; }")
        self._ttl = float(ttl)
        self._max_rows = max(1, int(max_rows))
        self._clock = clock or time.monotonic
        self._rows: list[_CombatCard] = []
        self._chat_rows: list[_CombatCard] = []
        self._active_alert: NearbyDeathNotice | RampageNotice | None = None
        self._position: tuple[int, int] | None = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self._alert_card = _CombatCard(self)
        self._alert_card.hide()
        lay.addWidget(self._alert_card, alignment=Qt.AlignRight)
        self._rows_lay = QVBoxLayout()
        self._rows_lay.setContentsMargins(0, 0, 0, 0)
        self._rows_lay.setSpacing(2)
        lay.addLayout(self._rows_lay)
        self._chat_lay = QVBoxLayout()
        self._chat_lay.setSpacing(2)
        lay.addLayout(self._chat_lay)
        lay.addStretch(1)

        self._timer = QTimer(self)
        self._timer.setInterval(500)      # 空闲轮询; 有卡片时 _update_timer() 会临时提速到 100ms
        self._timer.timeout.connect(self.sweep)
        self._timer.start()

    # ------------------------------------------------------------------ 内容
    def add_damage(self, item: FeedItem) -> None:
        """追加一条交战卡片; 超过 max_rows 时从最旧的开始丢。"""
        event = item.event
        if event is None:
            return
        mine = item.category == "self_action"
        # 自己出手时对方是受害方, 挨打时对方是出手方: 卡片主行总是显示"对面"的载具与名字
        name, vehicle = (event.victim, event.victim_vehicle) if mine else (event.actor, event.actor_vehicle)
        card = _CombatCard(self)
        title = tr("你{0}" if mine else "你被{0}", display_verb(event.verb)).capitalize()
        card.set_contents(title=title,
                          primary=vehicle or tr("载具不明"), secondary=name or "",
                          cue="→" if mine else "←", color=_DAMAGE_DEALT_GREEN if mine else _DAMAGE_TAKEN_RED)
        card.summary = item.display
        card.start(self._clock(), self._ttl)
        self._rows_lay.addWidget(card, alignment=Qt.AlignRight)
        card.show()
        self._rows.append(card)
        # 超出上限丢最旧的: 交火密集时小窗不能无限变长挡住游戏画面
        while len(self._rows) > self._max_rows:
            self._drop(self._rows.pop(0))
        self.sweep()
        self._update_timer()
        self._fit_contents()

    def banner(self, notice: NearbyDeathNotice | RampageNotice, seconds: float = 5.0) -> None:
        """顶部告警在 seconds 后自动隐藏。"""
        card = self._alert_card
        # 顶部只有一张告警卡: 新告警直接覆盖旧的, 到期由 sweep() 统一推进
        if isinstance(notice, RampageNotice):
            card.set_contents(title=tr("连杀嘉奖") if notice.award else tr("连续击杀"),
                              primary=notice.actor, secondary=notice.vehicle_label, detail=notice.award,
                              cue=f"×{notice.count}", color=_STREAK_AMBER)
        else:
            card.set_contents(title=tr("附近队友阵亡"), primary=tr("近 {0:.0f} 秒", notice.window),
                              cue=f"×{notice.count}", color=_NEARBY_ORANGE)
        self._active_alert = notice
        card.start(self._clock(), seconds)
        card.show()
        self._update_timer()
        self._fit_contents()

    # ------------------------------------------------------------------ 清理
    def add_translation(self, message, translated: str) -> None:
        """追加聊天翻译卡片(原文 + 译文), 固定 12 秒、最多同屏 3 条。"""
        card = _CombatCard(self, scrolling=False)
        color = "#a9c8ff"
        card._accent.setStyleSheet(f"background: {color}; border-radius: 1px;")
        card._style_label(card.title, 12, color, bold=True)
        title = message.sender + (f" · {message.channel}" if message.channel else "")
        card.title.setText(card.title.fontMetrics().elidedText(title, Qt.ElideRight, 300))
        for label, text in ((card.primary, translated), (card.secondary, message.text)):
            label.setFixedWidth(300)
            label.setWordWrap(True)
            label.setText(text)
        card.detail.hide()
        card.value.hide()
        card.setFixedWidth(335)
        card.progress.setStyleSheet("QProgressBar { border: none; background: #32414b; }"
                                   "QProgressBar::chunk { background: #a9c8ff; }")
        card.summary = f"{title}\n{translated}\n{message.text}"
        card.start(self._clock(), 12.0)
        self._chat_lay.addWidget(card, alignment=Qt.AlignRight)
        self._chat_rows.append(card)
        # 翻译卡占高度大, 同屏最多 3 条, 多的从最旧开始丢
        while len(self._chat_rows) > 3:
            self._drop(self._chat_rows.pop(0))
        card.show()
        self._update_timer()
        self._fit_contents()

    def clear_translations(self) -> None:
        for card in self._chat_rows:
            self._drop(card)
        self._chat_rows.clear()
        self._update_timer()
        self._fit_contents()

    def hide_nearby_alert(self) -> None:
        if isinstance(self._active_alert, NearbyDeathNotice):
            self._hide_alert()
            self._update_timer()
            self._fit_contents()

    def _hide_alert(self) -> None:
        self._active_alert = None
        self._alert_card.hide()

    def clear_rows(self) -> None:
        for card in self._rows:
            self._drop(card)
        self._rows.clear()
        self._update_timer()
        self._fit_contents()

    def clear(self) -> None:
        self._hide_alert()
        self.clear_rows()
        self.clear_translations()

    def sweep(self) -> None:
        """清理过期卡片，并更新仍在显示的进度条。"""
        now = self._clock()
        keep = []
        for card in self._rows:
            if card.update_progress(now):
                keep.append(card)
            else:
                self._drop(card)
        rows_expired = len(keep) != len(self._rows)
        self._rows = keep
        chat_keep = []
        for card in self._chat_rows:
            if card.update_progress(now):
                chat_keep.append(card)
            else:
                self._drop(card)
        rows_expired = rows_expired or len(chat_keep) != len(self._chat_rows)
        self._chat_rows = chat_keep
        # 没告警时 _expires_at 还是上一张卡的旧值, 必须先判断 _active_alert 再推进
        alert_expired = self._active_alert is not None and not self._alert_card.update_progress(now)
        if alert_expired:
            self._hide_alert()
        if rows_expired or alert_expired:
            self._update_timer()
            self._fit_contents()

    def _update_timer(self) -> None:
        """有卡片时提速到 100ms 推进进度条, 空闲时降回 500ms 省 CPU。"""
        interval = 100 if self._rows or self._chat_rows or self._active_alert is not None else 500
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)

    def _drop(self, card: _CombatCard) -> None:
        """移除并异步销毁卡片; 一张卡只挂在一个布局里, 两边都 remove 省得记录来源。"""
        self._rows_lay.removeWidget(card)
        self._chat_lay.removeWidget(card)
        card.hide()
        card.deleteLater()

    # ------------------------------------------------------------------ 测试/探测接口
    def row_count(self) -> int:
        return len(self._rows)

    def texts(self) -> list[str]:
        return [card.summary for card in self._rows]

    def row_style(self, index: int) -> str:
        return self._rows[index].title.styleSheet()

    def banner_text(self) -> str:
        return self._active_alert.message if self._active_alert is not None else ""

    # ------------------------------------------------------------------ 定位
    def place_default(self, x: int = -1, y: int = -1) -> None:
        """贴到主屏幕右缘偏上; config 给了 x/y(≥0)就用配置的。"""
        self._position = (x, y)
        self._fit_contents()

    def _fit_contents(self) -> None:
        """内容变化后重算窗口尺寸并重新锚定; 尚未 place_default() 时只调整尺寸。"""
        self.adjustSize()
        if self._position is None:
            return
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        x, y = self._position
        geo = screen.availableGeometry()
        # x/y 为负表示"没配置": 贴主屏右缘、约 1/4 屏高处, 并保证不超出屏幕底部
        px = x if x >= 0 else geo.right() + 1 - self.width() - 12
        preferred_y = geo.top() + geo.height() // 4
        bottom_y = max(geo.top(), geo.bottom() + 1 - self.height() - 12)
        py = y if y >= 0 else min(preferred_y, bottom_y)
        self.move(px, py)
