"""Bounded, opt-in cloud translation of game chat. Chat content stays in memory.

职责: 可选的云端免费翻译(聊天原文只留在内存): 过滤/清洗/排队/后台线程/结果信号。
输入输出: parse_chat() + needs_translation() 决定翻什么; ChatTranslator.submit() 收 ChatMessage,
    translated(generation, 消息, 译文) 与 status_changed 信号把结果送回 UI 线程。
被谁调用: poller 用 parse_chat() 解析聊天; main_window 持有 ChatTranslator 并连两个信号。
注意: 只在用户打开偏好开关后启用; 换局(generation 变化)即作废在途请求; 免费接口会限流/失效。
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
import html
import re
import threading
import time
import unicodedata

import httpx
from PySide6.QtCore import QThread, Signal
from .translation_services import PROVIDERS, PRIORITY, TranslationError, translate_text, translation_response


def clean_chat(text: str) -> str:
    """去 <color=...> 标签、反转义 HTML 实体、删零宽控制符(Cf 类)并去首尾空白, 只留可读正文。"""
    text = html.unescape(re.sub(r"</?color(?:=[^>]*)?>", "", text, flags=re.I))
    return "".join(c for c in text if unicodedata.category(c) != "Cf").strip()


def needs_translation(text: str) -> bool:
    """粗筛"值不值得翻译": 先去掉 [a3] 这类网格标记; 假名/谚文必翻, 纯汉字视为已可读, 其余有字母才翻。"""
    text = re.sub(r"\[[a-z]\d{1,3}\]", "", text, flags=re.I)
    # Han-only and Chinese chat are already readable. Kana/Hangul distinguish
    # Japanese/Korean messages which may also contain Han characters.
    if re.search(r"[\u3040-\u30ff\uac00-\ud7af]", text):
        return True
    if re.search(r"[\u3400-\u9fff\U00020000-\U0003134f]", text):
        return False
    return any(c.isalpha() for c in text)


@dataclass(frozen=True)
class ChatMessage:
    """一条待翻译的聊天记录(已清洗正文; id 是游戏给的, 不会重复)。"""

    id: int
    sender: str
    text: str
    channel: str
    enemy: bool = False


def parse_chat(records) -> list[ChatMessage]:
    """把 poller 抓到的聊天记录转成 ChatMessage; 脏记录(非 dict / id 非 int / 空正文或空发送者)直接跳过。"""
    result = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or type(record.get("id")) is not int:
            continue
        text = clean_chat(str(record.get("msg") or ""))
        sender = clean_chat(str(record.get("sender") or ""))
        if text and sender:
            result.append(ChatMessage(record["id"], sender, text,
                                      clean_chat(str(record.get("mode") or "")), bool(record.get("enemy", False))))
    return result


# 常见缩写/术语的本地解释: 命中就不发 HTTP(省额度, 也更快)
TERMS = {"gg": "打得好／好局", "gl": "祝好运", "hf": "玩得开心", "gl hf": "祝好运，玩得开心",
         "nuke": "核弹", "tws": "边扫描边跟踪（TWS）", "cas": "近距空中支援（CAS）",
         "cap": "战斗空中巡逻（CAP）", "fox 1": "发射半主动雷达制导导弹（Fox 1）",
         "fox 2": "发射红外制导导弹（Fox 2）", "fox 3": "发射主动雷达制导导弹（Fox 3）"}


class ChatTranslator(QThread):
    """后台翻译线程: 串行请求 + 每服务限速 + LRU 缓存; 只通过信号把结果送回 UI 线程。"""

    translated = Signal(int, object, str)
    status_changed = Signal(int, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._condition = threading.Condition()
        self._pending = deque(maxlen=8)
        self._generation = 0
        self._stopping = False
    @property
    def generation(self) -> int:
        with self._condition:
            return self._generation

    def reset(self) -> None:
        """换局/重连: 代数 +1, 在途与排队中的请求全部作废(线程里按 generation 丢弃)。"""
        with self._condition:
            self._generation += 1
            self._pending.clear()
            self._condition.notify_all()

    def submit(self, message: ChatMessage) -> None:
        """入队一条待翻译消息; 不需要翻(已是中文/无字母)的直接丢, 不进队列。"""
        if not needs_translation(message.text):
            return
        with self._condition:
            self._pending.append((self._generation, time.monotonic(), message))
            self._condition.notify_all()

    def stop(self) -> None:
        with self._condition:
            self._stopping = True
            self._pending.clear()
            self._condition.notify_all()

    def run(self) -> None:
        """线程主循环: 队列 → 本地术语 → 缓存 → 按 PRIORITY 试各免费服务; 每条最多有效 20 秒。

        available_after 是服务级退避(限流 300s / 其他错误 30s), next_request 是请求间隔节流。
        """
        cache = OrderedDict()
        generation = -1
        available_after = {provider: 0.0 for provider in PRIORITY}
        next_request = {provider: 0.0 for provider in PRIORITY}
        client = None
        try:
            while True:
                with self._condition:
                    while not self._pending and not self._stopping:
                        self._condition.wait()
                        if generation != self._generation:
                            cache.clear()
                            generation = self._generation
                    if self._stopping:
                        return
                    epoch, created, message = self._pending.popleft()
                if epoch != self.generation or time.monotonic() - created > 20:
                    continue
                if generation != epoch:
                    generation = epoch
                    cache.clear()
                key = message.text
                local = TERMS.get(key.lower().strip(" .!?"))
                translated, selected = (local, "") if local else cache.get(key, (None, ""))
                if not translated:
                    for provider in PRIORITY:
                        now = time.monotonic()
                        if epoch != self.generation or now - created > 20:
                            break
                        if now < available_after[provider]:
                            continue
                        if len(key.encode("utf-8")) > (500 if provider == "mymemory" else 3000):
                            continue
                        with self._condition:
                            self._condition.wait_for(
                                lambda: self._stopping or epoch != self._generation,
                                timeout=max(0.0, next_request[provider] - now))
                            if self._stopping:
                                return
                        if epoch != self.generation or time.monotonic() - created > 20:
                            break
                        self.status_changed.emit(epoch, "正在翻译 · {0}", provider)
                        try:
                            if client is None:
                                client = httpx.Client(timeout=httpx.Timeout(4.0, connect=2.0),
                                                      headers={"User-Agent": "WTMonitorTerminal/9.9.9"})
                            next_request[provider] = time.monotonic() + (2.0 if provider == "deepl" else 1.0)
                            text, detected = translate_text(client, provider, key)
                            if detected.lower().startswith("zh"):
                                # The service identified a Chinese message missed by the local filter.
                                break
                            translated = clean_chat(text)
                            if not translated:
                                raise TranslationError("翻译服务返回空内容")
                            selected = provider
                            for term in ("tws", "cas", "fox 1", "fox 2", "fox 3"):
                                if re.search(r"\b" + re.escape(term) + r"\b", key, re.I):
                                    translated += " · " + TERMS[term]
                            cache[key] = (translated, selected)
                            if len(cache) > 128:
                                cache.popitem(last=False)
                            break
                        except (httpx.HTTPError, ValueError, TypeError, AttributeError, IndexError, KeyError,
                                TranslationError) as error:
                            limited = isinstance(error, TranslationError) or (
                                isinstance(error, httpx.HTTPStatusError) and error.response.status_code in (403, 429))
                            available_after[provider] = time.monotonic() + (300 if limited else 30)
                    if not translated:
                        self.status_changed.emit(epoch, "翻译暂不可用，稍后自动恢复", "")
                        continue
                if epoch == self.generation and time.monotonic() - created <= 20:
                    self.translated.emit(epoch, message, translated)
                    status = "免费翻译已就绪 · {0}" if selected else "本地术语解释已就绪"
                    self.status_changed.emit(epoch, status, selected)
        finally:
            if client is not None:
                client.close()
