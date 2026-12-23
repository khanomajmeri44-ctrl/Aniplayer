"""Resolve conversation context, retrieval constraints and clarification."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from ..capabilities.agent import AgentRuntime
from .execution_scope import _check_source_execution, _source_commit, _source_retry_wait
from .intent_policy import enforce_response_mode_guards
from .limits import AGENT_INTENT_TTL_SECONDS
from .model_calls import AI_RETRY_DELAYS_SECONDS
from .model_calls import chat_json_call as _chat_json_call
from .model_calls import retryable_ai_error as _retryable_ai_error
from .presentation import _as_dict, _clean_text, _public_ai_warning, _safe_error, _urls_from_text
from .prompts import AGENT_INTENT_SYSTEM_PROMPT
from .recommendations import rating_number
from .work_identity import (
    _NOT_IN_LIBRARY_PATTERN,
    NOT_IN_LIBRARY_TOKENS,
    _explicit_work_constraint,
    _parse_min_rating,
    _search_terms,
)

LOG = logging.getLogger("ab_monitor.agent")


def _strict_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1", "yes", "on"}:
            return True
        if text in {"false", "0", "no", "off", ""}:
            return False
    return False


def optional_min_rating(value: Any) -> float | None:
    parsed = _parse_min_rating(_clean_text(value, 2_000))
    if parsed is None:
        return None
    try:
        return max(4.0, min(9.5, float(parsed)))
    except (TypeError, ValueError):
        return None


def context_reset(query: str) -> bool:
    return bool(re.search(r"换个话题|重新开始|不考虑之前|忘掉(?:之前|前面)|清空(?:之前|前面)条件", query))


def conversation_preferences(intent: dict[str, Any], fallback: dict[str, Any], query: str) -> dict[str, Any]:
    """Only enforce schema consistency; semantic constraints stay model-owned.

        The model sees the full conversation and previous intent, so its
        min_rating/local_only/exclude_local/completed decisions must not be
        overwritten by server keyword rules. ``fallback`` remains for callers
        that intentionally use the no-model path.
        """

    del fallback
    result = dict(intent)
    mode = str(result.get("response_mode") or "").strip().lower()
    if mode not in {"chat", "creative", "lookup", "action"}:
        mode = "lookup" if _strict_bool(result.get("status_query")) or not _strict_bool(result.get("conversation_only")) else "chat"
    if _strict_bool(result.get("status_query")):
        mode = "lookup"
    result["response_mode"] = mode
    result["conversation_only"] = mode in {"chat", "creative"}
    result["status_query"] = _strict_bool(result.get("status_query"))
    result = enforce_response_mode_guards(result, query)
    if result["status_query"] or result["conversation_only"]:
        result["needs_clarification"] = False
        result["clarifying_question"] = ""
    return result


def intent(
    runtime: AgentRuntime,
    query: str,
    *,
    messages: list[dict[str, Any]] | None = None,
    previous_intent: dict[str, Any] | None = None,
    allow_model: bool = True,
    previous_titles: list[str] | None = None,
) -> tuple[dict[str, Any], str, str]:
    _check_source_execution()
    messages = messages or []
    previous_intent = _as_dict(previous_intent)
    previous_titles = [
        _clean_text(item, 60) for item in previous_titles or [] if _clean_text(item, 60)
    ][:12]
    if context_reset(query):
        messages = []
        previous_intent = {}
    prior_user_text = " ".join(
        _clean_text(message.get("content"), 600)
        for message in messages[-10:]
        if message.get("role") == "user" and _clean_text(message.get("content"), 600) != query
    )
    combined_query = _clean_text(f"{prior_user_text} {query}", 2_400)
    explicit_title, _explicit_season = _explicit_work_constraint(query)
    prior_terms = [
        _clean_text(item, 80) for item in previous_intent.get("search_terms") or [] if _clean_text(item, 80)
    ]
    current_terms = (
        list(dict.fromkeys([explicit_title, *_search_terms(query)])) if explicit_title else _search_terms(query)
    )
    follow_up = bool(previous_intent) and bool(
        re.search(r"(?:^|[，,。；;\s])(再|更|还是|但|不要|改成|也要|继续)|一点|这些|那些|前面", query)
    )
    term_order = [*prior_terms, *current_terms] if follow_up else [*current_terms, *prior_terms]
    merged_terms = list(dict.fromkeys([*term_order, *_search_terms(combined_query)]))[:4]
    explicit_excludes = [
        _clean_text(item, 60)
        for item in re.findall(r"(?:不要|排除|避开)\s*([^，,。；;]{1,60})", query)
        if _clean_text(item, 60)
    ]
    deterministic_conversation = conversation_only_query(query)
    fallback = {
        "search_terms": merged_terms,
        "genres": [_clean_text(item, 40) for item in previous_intent.get("genres") or []][:12],
        "exclude": list(
            dict.fromkeys(
                [
                    *[_clean_text(item, 60) for item in previous_intent.get("exclude") or []],
                    *explicit_excludes,
                ]
            )
        )[:12],
        "year_from": optional_year(previous_intent.get("year_from")),
        "year_to": optional_year(previous_intent.get("year_to")),
        "min_rating": optional_min_rating(query)
        or (
            rating_number(previous_intent.get("min_rating"))
            if "min_rating" in previous_intent
            else optional_min_rating(prior_user_text)
        ),
        "completed": previous_intent.get("completed")
        if isinstance(previous_intent.get("completed"), bool)
        else None,
        "local_only": bool(previous_intent.get("local_only")),
        "exclude_local": bool(previous_intent.get("exclude_local")),
        "conversation_only": deterministic_conversation,
        "response_mode": "chat" if deterministic_conversation else "lookup",
        "status_query": False,
        "research_depth": "deep",
    }
    if "只看本地" in query or "本地片库" in query:
        fallback["local_only"] = True
        fallback["exclude_local"] = False
    elif any(token in query for token in NOT_IN_LIBRARY_TOKENS) or _NOT_IN_LIBRARY_PATTERN.search(query):
        fallback["local_only"] = False
        fallback["exclude_local"] = True
    elif any(token in query for token in ("云端", "全网", "网上", "不要只看本地")):
        fallback["local_only"] = False
    clarification_required = (
        False if deterministic_conversation else needs_clarification(query, fallback, previous_intent)
    )
    fallback["needs_clarification"] = clarification_required
    fallback["clarifying_question"] = clarifying_question(query) if clarification_required else ""
    if not allow_model:
        # 明确动作/点名作品/普通对话: 确定性条件已足够, 省掉一次意图模型往返。
        intent = conversation_preferences(fallback, fallback, query)
        if not runtime.research.model().available():
            return intent, "retrieval_only", "AI 模型未配置，本次请求未执行。"
        return intent, "fast_plan", ""
    client = runtime.research.model()
    if not client.available():
        return (
            conversation_preferences(fallback, fallback, query),
            "retrieval_only",
            "AI 模型未配置，本次请求未执行。",
        )
    context_payload = {
        "schema_version": 8,
        "query": query,
        "previous_intent": previous_intent,
        "previous_result_titles": previous_titles,
        "messages": [
            {
                "role": str(message.get("role") or ""),
                "content": _clean_text(message.get("content"), 800),
            }
            for message in messages[-10:]
            if message.get("role") in {"user", "assistant"}
        ],
    }
    key = hashlib.sha256(
        json.dumps(context_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    cached = runtime.cache.get("agent_intent", key, AGENT_INTENT_TTL_SECONDS)
    if isinstance(cached, dict):
        cached = dict(cached)
        if explicit_title:
            cached["search_terms"] = list(
                dict.fromkeys(
                    [explicit_title, *[_clean_text(item, 80) for item in cached.get("search_terms") or []]]
                )
            )[:4]
        cached["conversation_only"] = _strict_bool(cached.get("conversation_only"))
        cached["status_query"] = _strict_bool(cached.get("status_query"))
        if "needs_clarification" not in cached:
            cached["needs_clarification"] = needs_clarification(query, cached, previous_intent)
        if cached["conversation_only"]:
            cached["needs_clarification"] = False
            cached["clarifying_question"] = ""
        if cached.get("needs_clarification") and not cached.get("clarifying_question"):
            cached["clarifying_question"] = clarifying_question(query)
        return conversation_preferences(cached, fallback, query), "json_plan", ""
    prompt = {"role": "system", "content": AGENT_INTENT_SYSTEM_PROMPT}
    try:
        model_messages: list[dict[str, str]] = [prompt]
        for message in messages[-8:]:
            role = str(message.get("role") or "")
            content = _clean_text(message.get("content"), 1_000)
            if role in {"user", "assistant"} and content and not (role == "user" and content == query):
                model_messages.append({"role": role, "content": content})
        if previous_intent:
            model_messages.append(
                {
                    "role": "system",
                    "content": "上一轮生效条件：" + json.dumps(previous_intent, ensure_ascii=False),
                }
            )
        if previous_titles:
            model_messages.append(
                {
                    "role": "system",
                    "content": "上一轮推荐结果标题：" + json.dumps(previous_titles, ensure_ascii=False),
                }
            )
        model_messages.append({"role": "user", "content": query})
        for attempt in range(len(AI_RETRY_DELAYS_SECONDS) + 1):
            _check_source_execution()
            try:
                value = _chat_json_call(client, model_messages, max_tokens=600, enable_thinking=True, timeout=45)
                _check_source_execution()
                break
            except InterruptedError:
                raise
            except Exception as exc:
                _check_source_execution()
                if attempt >= len(AI_RETRY_DELAYS_SECONDS) or not _retryable_ai_error(exc):
                    raise
                _source_retry_wait(AI_RETRY_DELAYS_SECONDS[attempt])
        terms = [_clean_text(item, 80) for item in value.get("search_terms") or [] if _clean_text(item, 80)][:4]
        if explicit_title:
            terms = list(dict.fromkeys([explicit_title, *terms]))[:4]
        intent = {
            "search_terms": terms or fallback["search_terms"],
            "genres": [_clean_text(item, 40) for item in value.get("genres") or []][:12],
            "exclude": [_clean_text(item, 60) for item in value.get("exclude") or []][:12],
            "year_from": optional_year(value.get("year_from")),
            "year_to": optional_year(value.get("year_to")),
            "min_rating": rating_number(value.get("min_rating")),
            "completed": value.get("completed") if isinstance(value.get("completed"), bool) else None,
            "local_only": _strict_bool(value.get("local_only")),
            "exclude_local": _strict_bool(value.get("exclude_local")),
            "response_mode": str(value.get("response_mode") or "").strip().lower(),
            "conversation_only": _strict_bool(value.get("conversation_only")),
            "status_query": _strict_bool(value.get("status_query")),
            "research_depth": research_depth(value.get("research_depth")),
            "needs_clarification": _strict_bool(value.get("needs_clarification")),
            "clarifying_question": _clean_text(value.get("clarifying_question"), 500),
        }
        if intent["conversation_only"]:
            intent["needs_clarification"] = False
            intent["clarifying_question"] = ""
        elif intent["needs_clarification"] and not intent["clarifying_question"]:
            intent["clarifying_question"] = clarifying_question(query)
        intent = conversation_preferences(intent, fallback, query)
        _check_source_execution()
        _source_commit(lambda: runtime.cache.set("agent_intent", key, intent))
        return intent, "json_plan", ""
    except InterruptedError:
        raise
    except Exception as exc:
        _check_source_execution()
        LOG.warning(
            "agent intent model fallback: %s: %s category=%s",
            type(exc).__name__,
            _safe_error(exc),
            _public_ai_warning(exc),
        )
        return conversation_preferences(fallback, fallback, query), "retrieval_only", _public_ai_warning(exc)


def optional_year(value: Any) -> int | None:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year if 1900 <= year <= 2200 else None


def research_depth(value: Any) -> str:
    depth = str(value or "").strip().lower()
    return depth if depth in {"quick", "standard", "deep"} else "deep"


def conversation_only_query(query: str) -> bool:
    compact = re.sub(r"[\s，,。！!？?；;]+", "", query).lower()
    if not compact:
        return False
    if re.search(r"(?:这|那|前面|上面).{0,8}(?:部|个).{0,8}(?:哪个好|区别|比较|为什么|适合谁)", compact):
        return True
    if re.search(r"(?:为什么|怎么会|依据是什么).{0,12}(?:推荐|选)", compact):
        return True
    discovery_markers = (
        "推荐",
        "想看",
        "找番",
        "找一部",
        "来点",
        "有没有",
        "片荒",
        "追番",
        "下载",
        "资源",
        "磁力",
        "种子",
        "字幕组",
        "mikan",
        "bangumi",
        "acg.rip",
        "dmhy",
    )
    if any(marker in compact for marker in discovery_markers):
        return False
    return bool(
        re.fullmatch(
            r"(?:你好|您好|嗨|哈喽|hello|hi|谢谢|感谢|辛苦了|知道了|明白了|好的|好|可以|行|再见|拜拜)+", compact
        )
        or re.search(r"(?:你是谁|你能做什么|怎么使用你|如何使用你|有什么功能|能聊聊吗)", compact)
    )


def needs_clarification(query: str, intent: dict[str, Any], previous_intent: dict[str, Any]) -> bool:
    if _urls_from_text(query) or re.search(r"[《「『\"]|第\s*\d+\s*季", query):
        return False
    if re.search(r"(?:19|20)\d{2}|近\s*[一二三四五六七八九十\d]+\s*年|完结|放送中|连载|评分|\d+\s*集", query):
        return False
    detail_markers = ("轻松", "治愈", "压抑", "搞笑", "严肃", "甜", "虐", "校园", "职场", "不要", "类似", "本地")
    if len([marker for marker in detail_markers if marker in query]) >= 2:
        return False
    compact = re.sub(r"[\s，,。！!？?]+", "", query)
    for phrase in ("推荐", "想看", "找一部", "给我", "来点", "动画", "动漫", "番剧"):
        compact = compact.replace(phrase, "")
    broad_genres = ("恋爱", "异世界", "悬疑", "日常", "战斗", "热血", "科幻", "奇幻", "冒险", "喜剧", "治愈")
    broad_only = any(genre in query for genre in broad_genres) and len(compact) <= 8
    inherited_detail = bool(previous_intent) and any(
        previous_intent.get(key) not in (None, False, "", [])
        for key in ("year_from", "year_to", "completed", "exclude")
    )
    return bool(broad_only and not inherited_detail)


def clarifying_question(query: str) -> str:
    if "恋爱" in query:
        return "真拿你没办法，帮你收窄一下：轻松甜的、现实细腻的，还是带些虐心情节的恋爱番？对年代或是否完结有要求也可以一起告诉我。"
    if "异世界" in query:
        return "好嘞，异世界的话：你偏好轻松冒险、认真成长，还是战斗爽番？要不要只看已完结的作品？"
    return "呐，范围有点宽。你更在意氛围、年代、篇幅还是是否完结？说其中一两项，小寻只挑 2–4 部具体作品给你。"
