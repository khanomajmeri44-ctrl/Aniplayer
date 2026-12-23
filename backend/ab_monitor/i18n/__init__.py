"""请求级界面语言上下文与消息目录查询(B1 全栈四语 i18n)。

三层分离约定:
- 语言中立业务状态(任务状态枚举、目录码、API code)永不本地化;
- 系统文案在查看/请求边界渲染:请求路径消息由 ``t()`` 按当前 locale 输出,
  任务载荷存「键+参数」由各端查看时渲染(``jobs.*`` 键);
- 发送时固定语言(AI 回复、邮件)不经过本模块的请求上下文。

入口接线:
- 主 app:``main.py`` request_envelope 中间件解析 ``X-UI-Locale`` /
  ``ui_locale`` 查询参数(SSE/EventSource 用)/ ``Accept-Language`` 写入
  ``LOCALE`` ContextVar。每个请求入口必设(默认 zh-Hans),无需 reset。
- 兼容 app:``/api/*`` 经 HTTP 转发到独立 CompatibilityServer,外层
  ContextVar 不随行——compatibility_handler 在各 do_* 入口自行解析设置。
- 无头请求(测试/旧客户端)回退 zh-Hans,既有断言零改动。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

LOCALES = ("zh-Hans", "zh-Hant", "ja", "en")
DEFAULT_LOCALE = "zh-Hans"

LOCALE: ContextVar[str] = ContextVar("ui_locale", default=DEFAULT_LOCALE)


def normalize_locale(value: str | None) -> str | None:
    """仅接受 4 个精确值(X-UI-Locale 头契约;其他来源走标签归并)。"""
    if value is None:
        return None
    text = value.strip()
    return text if text in LOCALES else None


def locale_from_language_tag(tag: str) -> str | None:
    """单个语言标记归并:zh 地区变体折叠,无匹配返回 None(与前端同规则)。"""
    lower = tag.lower().strip()
    if not lower:
        return None
    if lower.startswith("zh"):
        return "zh-Hant" if any(part in lower for part in ("tw", "hk", "mo", "hant")) else "zh-Hans"
    if lower.startswith("ja"):
        return "ja"
    if lower.startswith("en"):
        return "en"
    return None


def parse_accept_language(header: str | None) -> list[tuple[float, str]]:
    """RFC 9110 §12.5.4:按 q 值降序返回候选标记(q=0 剔除,非法项跳过)。"""
    if not header:
        return []
    candidates: list[tuple[float, str]] = []
    for part in header.split(","):
        piece = part.strip()
        if not piece:
            continue
        segments = piece.split(";", 1)
        tag = segments[0].strip()
        if not tag or tag == "*":
            continue
        quality = 1.0
        if len(segments) > 1:
            for param in segments[1].split(";"):
                key, _, raw = param.strip().partition("=")
                if key.strip().lower() == "q":
                    try:
                        quality = float(raw.strip())
                    except ValueError:
                        quality = 1.0
                    break
        if quality <= 0:
            continue
        candidates.append((quality, tag))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates


def locale_from_accept_language(header: str | None) -> str | None:
    for _quality, tag in parse_accept_language(header):
        mapped = locale_from_language_tag(tag)
        if mapped:
            return mapped
    return None


def resolve_locale(
    *,
    x_ui_locale: str | None = None,
    ui_locale: str | None = None,
    accept_language: str | None = None,
) -> str:
    """语言协商:X-UI-Locale(精确值)> ui_locale 参数 > Accept-Language > 默认。"""
    return (
        normalize_locale(x_ui_locale)
        or normalize_locale(ui_locale)
        or locale_from_accept_language(accept_language)
        or DEFAULT_LOCALE
    )


def current_locale() -> str:
    return LOCALE.get()


@contextmanager
def with_locale(locale: str) -> Iterator[str]:
    """临时切换渲染语言(B5 任务执行/邮件发送等发送时固定语言场景)。"""
    token = LOCALE.set(normalize_locale(locale) or DEFAULT_LOCALE)
    try:
        yield LOCALE.get()
    finally:
        LOCALE.reset(token)


def t(key: str, locale: str | None = None, **params: object) -> str:
    """按当前(或指定)locale 渲染消息;缺键回退源目录,再缺回退键名。"""
    from .catalog import MESSAGES

    target = normalize_locale(locale) or current_locale()
    bundle = MESSAGES.get(target) or {}
    template = bundle.get(key)
    if template is None:
        template = MESSAGES[DEFAULT_LOCALE].get(key)
    if template is None:
        return key if not params else f"{key}:{params}"
    if not params:
        return str(template)
    text = str(template)
    for name, value in params.items():
        text = text.replace("{" + name + "}", str(value))
    return text
