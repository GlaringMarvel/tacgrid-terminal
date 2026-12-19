"""Display language and message formatting for the desktop and phone mirror.

职责: 全局界面语言状态 + 文本本地化。中文是"源语言": 代码里直接写 tr("中文…"),
      英文模式才查 locale_en.MESSAGES; 地图名固定走 locale_maps.MAP_NAMES。
约定: 语言是模块级全局变量, 启动时由偏好 data/ui_state.json 里的值 set_language() 一次;
      运行中切语言要重启 —— 界面文案在控件构造时就已展开。
注意: tr() 只在 en 下查表, 查不到回落中文; 带参数时用 str.format 展开 {0}/{1}。
"""

from .locale_en import MESSAGES
from .locale_maps import MAP_NAMES

DEFAULT_LANGUAGE = "zh-CN"
LANGUAGES = (("zh-CN", "简体中文"), ("en", "English"))
# 全局当前语言: 启动时由 uiprefs 的偏好设置一次, 运行中切换要求重启
_language = DEFAULT_LANGUAGE


def normalize_language(value: str) -> str:
    """把任意输入收敛成受支持的语言码; 未知值回落 zh-CN。"""
    return value if value in ("zh-CN", "en") else DEFAULT_LANGUAGE


def set_language(value: str) -> None:
    """设置全局语言(启动时调用一次); 传入值先规范化。"""
    global _language
    _language = normalize_language(value)


def language() -> str:
    """当前语言码: "zh-CN" 或 "en"。"""
    return _language


def tr(message: str, *values, locale: str | None = None) -> str:
    """翻译一条界面文本。

    语言为 en: 先 MESSAGES.get(中文原文, 中文原文) —— 没收录就静默显示中文, 不报错;
    values 非空时再用 str.format 填充 {0}/{1}。locale 参数可临时覆盖全局语言(测试用)。
    """
    if (locale or _language) == "en":
        message = MESSAGES.get(message, message)
    return message.format(*values) if values else message


def map_name(scene: str) -> str:
    """地图名本地化: 英文模式查对照表; 中文模式或未收录时原样返回。"""
    return MAP_NAMES.get(scene, scene) if _language == "en" else scene


def matches_map(scene: str, query: str) -> bool:
    """地图库搜索: 中文名与英文名任意一侧包含关键字即命中(双方都转小写比较)。"""
    return query in scene.casefold() or query in MAP_NAMES.get(scene, "").casefold()
