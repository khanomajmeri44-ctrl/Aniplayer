"""Summaries, size bounds and transient errors for tool results."""

from __future__ import annotations

from typing import Any

from .limits import AGENT_TOOL_RESULT_CHARS
from .middleware import trim_oversized_tool_payload
from .presentation import _clean_text


def _tool_arg_summary(arguments: Any) -> str:
    """当前进展里随工具名展示的主参数(检索词/条目 ID 等), 便于用户看懂在查什么。"""
    if not isinstance(arguments, dict):
        return ""
    for key in ("query", "term", "keyword", "tag", "title", "name", "url", "subject_id", "mikan_id", "episode", "user"):
        value = arguments.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            return _clean_text(value, 48)
    return ""


def _fit_tool_result(result: dict[str, Any], cap: int = AGENT_TOOL_RESULT_CHARS) -> str:
    """Serialize a tool result within the token budget without breaking JSON.

    放送表/标签搜索这类多行结果曾按字符硬截断, 模型拿到的是残缺 JSON。这里
    保留结构: 超限时先裁 results 行数(按序保留前缀行), 仍超限再裁简介文本。
    工具可通过结果里的 _result_budget 申请更大预算(如 list_download_issues
    的全局坏集清单), 上限 24000 字符。
    cover_image(截图找番的封面图)不参与 JSON 截断: 先整体序列化其余字段,
    封面以独立行追加在尾部, 供模型与用户截图比对。
    入参 result 可能是 tool_cache 里会被同轮重复命中的对象: 这里不得原地
    修改(pop cover_image), 否则同一工具同样参数第二次调用(缓存命中)会丢
    封面图与预算字段, 截图找番的二次核对拿不到比对图。
    """
    result = dict(result)
    budget = result.get("_result_budget")
    if isinstance(budget, int) and budget > cap:
        cap = min(budget, 24_000)
    cover_image = ""
    if isinstance(result.get("cover_image"), str) and result["cover_image"].startswith("data:image/"):
        cover_image = result.pop("cover_image")
    fitted = trim_oversized_tool_payload(result, cap)
    return fitted + (f"\nCOVER_IMAGE:{cover_image}" if cover_image else "")


def _transient_tool_error(error: Any) -> bool:
    """工具返回的失败是否是值得一试的瞬时网络类错误。

    工具内部已把异常转成 {"ok": False, "error": "TypeName: message"}; 这里按
    错误文本识别超时/连接/限流/5xx, 确定性失败(参数错误, 未找到, 权限)不重试。
    """
    text = str(error or "").lower()
    return any(
        marker in text
        for marker in (
            "timeout",
            "timed out",
            "connection",
            "connectionerror",
            "connectionreset",
            "temporarily",
            "unavailable",
            "rate limit",
            "429",
            "502",
            "503",
            "504",
            "unexpected_eof",
            "remoteendclosed",
        )
    )
