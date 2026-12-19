"""Free translation providers. Web endpoints may be rate limited or changed.

职责: 四个免费网页/API 翻译服务的请求封装与响应解析(都免 Key, 都有限流)。
输入输出: translate_text(client, provider, text) -> (译文, 检测语言); 失败统一抛 TranslationError。
被谁调用: chat_translation.ChatTranslator.run() 按 PRIORITY 依次尝试, 失败后退避。
注意: 第三方网页端点随时可能改协议或封禁; 这里不吞异常, 由调用方统一兜底/限速。
"""
from __future__ import annotations

import httpx

PROVIDERS = {
    "mymemory": ("MyMemory", "免费 API，免 Key，有每日额度限制。"),
    "google": ("Google（网页）", "网页免费入口，免 Key，可能限流或失效。"),
    "yandex": ("Yandex（网页）", "网页免费入口，免 Key，可能限流或失效。"),
    "deepl": ("DeepL（网页）", "网页免费入口，免 Key，可能限流或失效。"),
}


# 依次尝试的顺序: 前一个服务失败/限流才轮到下一个(chat_translation 按此循环)
PRIORITY = ("mymemory", "yandex", "deepl", "google")


class TranslationError(Exception):
    """翻译失败(空内容/额度用完/限流): 调用方据此换下一个服务或退避, 不弹错误框。"""
    pass


def checked_text(text, detected="") -> tuple[str, str]:
    """统一出口: 译文必须是非空字符串, 否则转成 TranslationError(调用方据此换下一个服务)。"""
    if not isinstance(text, str) or not text.strip():
        raise TranslationError("翻译服务返回空内容")
    return text, str(detected or "")


def translation_response(data: dict) -> tuple[str, str]:
    """MyMemory 的响应形状: 先看额度/状态码, 再取 responseData.translatedText 与检测语言。"""
    if data.get("quotaFinished") or str(data.get("responseStatus")) == "429":
        raise TranslationError("免费额度已用完，稍后再试")
    if str(data.get("responseStatus")) != "200":
        raise TranslationError("免费翻译服务暂不可用")
    response = data.get("responseData") or {}
    return checked_text(response.get("translatedText"), response.get("detectedLanguage"))


def translate_text(client: httpx.Client, provider: str, text: str) -> tuple[str, str]:
    """按 provider 发请求并解析各自响应形状; 429 单独抛"受限"提示, 其余 HTTP 错误照常抛。"""
    if provider == "mymemory":
        response = client.get("https://api.mymemory.translated.net/get",
                              params={"q": text, "langpair": "autodetect|zh-CN"})
    elif provider == "google":
        response = client.get("https://translate.googleapis.com/translate_a/t",
                              params={"client": "dict-chrome-ex", "sl": "auto", "tl": "zh-CN", "q": text})
    elif provider == "yandex":
        response = client.post("https://api.browser.yandex.com/instaserp/translate",
                               data={"text": text, "brandID": "int", "statLang": "zh", "targetLang": "auto",
                                     "locale": "zh", "clid": "2270494", "disable": "serp", "use_llm_srv": "0"})
    elif provider == "deepl":
        response = client.post("https://oneshot-free.www.deepl.com/v1/translate",
                               json={"text": [text], "target_lang": "zh-Hans"})
    else:
        raise TranslationError("免费翻译服务暂不可用")
    if response.status_code == 429:
        raise TranslationError("免费翻译请求受限，稍后再试")
    response.raise_for_status()
    data = response.json()
    if provider == "mymemory":
        return translation_response(data)
    if provider == "google":
        return checked_text(data[0][0], data[0][1])
    if provider == "yandex":
        return checked_text(data[0]["text"], data[0].get("from"))
    translated = data["translations"][0]
    return checked_text(translated["text"], translated.get("detected_source_language"))
