"""Intent-routing guards, previous-turn visual context, and answer reconciliation.

Extracted from ``services/agent.py`` to keep response-mode guardrails and
post-filtering answer preservation modular and independently testable.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .run_scope import explicit_local_only_query
from .visual_policy import explicit_visual_query

_EXPLICIT_ACTION_PATTERNS = (
    re.compile(r"(?:刷新|扫描|重扫|更新).{0,6}(?:片库|媒体库|媒体目录|索引)", re.I),
    re.compile(r"(?:帮我|给我|立即|马上|直接|开始|继续|恢复|暂停|取消|删除|移除|重试|重新|置顶).{0,6}(?:下载|任务|追番|订阅|翻译|字幕)", re.I),
    re.compile(r"(?:翻译|生成|补齐|制作).{0,10}字幕", re.I),
    re.compile(r"(?:生成|创建|删除|禁用|启用).{0,6}邀请码", re.I),
)


_EXPLICIT_WEB_SEARCH_PATTERNS = (
    re.compile(r"(?:联网|上网|全网|网上).{0,6}(?:搜|查|找|确认|核实)", re.I),
)


def explicit_web_search_query(query: str) -> bool:
    """Return True when the user explicitly asks to search the web."""
    text = str(query or "").strip()
    if not text:
        return False
    return any(pattern.search(text) for pattern in _EXPLICIT_WEB_SEARCH_PATTERNS)


def explicit_action_query(query: str) -> bool:
    """Return True when the user clearly asks the system to execute an action."""
    text = str(query or "").strip()
    if not text:
        return False
    # Questions asking "how/why/can you" are explanatory, not imperative actions.
    if re.search(r"(?:怎么|如何|为什么|能不能|可以怎样|是否支持|是什么)", text) and not re.search(
        r"(?:帮我|给我|请|立刻|马上)", text
    ):
        return False
    return any(pattern.search(text) for pattern in _EXPLICIT_ACTION_PATTERNS)


def enforce_response_mode_guards(intent: Mapping[str, Any], query: str) -> dict[str, Any]:
    """Ensure explicit visual/action requests never get trapped in tool-less direct mode."""
    result = dict(intent)
    mode = str(result.get("response_mode") or "").strip().lower()
    if explicit_visual_query(query) or explicit_web_search_query(query):
        if mode != "action":
            result["response_mode"] = "lookup"
        result["conversation_only"] = False
        result["needs_clarification"] = False
        result["clarifying_question"] = ""
    elif explicit_action_query(query) and mode in {"chat", "creative", ""}:
        result["response_mode"] = "action"
        result["conversation_only"] = False
        result["needs_clarification"] = False
        result["clarifying_question"] = ""
    return result


def previous_turn_visual_context(previous_run: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Extract compact, verified item facts from the previous completed run for follow-up UI rendering."""
    if not isinstance(previous_run, Mapping):
        return []
    raw_result = previous_run.get("result")
    if not isinstance(raw_result, Mapping):
        return []
    raw_items = raw_result.get("items")
    if not isinstance(raw_items, list):
        return []
    rows: list[dict[str, Any]] = []
    for item in raw_items[:8]:
        if not isinstance(item, Mapping):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        row: dict[str, Any] = {
            "title": title[:120],
            "original_title": str(item.get("original_title") or "")[:120],
            "year": item.get("year"),
            "rating_score": item.get("rating_score"),
            "rating_total": item.get("rating_total"),
            "reason": str(item.get("reason") or "")[:240],
            "cover": str(item.get("cover") or ""),
            "bangumi_subject_id": item.get("bangumi_subject_id"),
            "local_bangumi_id": item.get("local_bangumi_id"),
            "locally_available": bool(item.get("locally_available")),
        }
        rows.append(row)
    return rows


def reconcile_filtered_answer(
    *,
    answer: str,
    raw_items: Sequence[Mapping[str, Any]],
    items: Sequence[Mapping[str, Any]],
    unverified: int,
    stage_drops: Sequence[str],
    has_ui: bool,
) -> str:
    """Preserve the model's natural answer unless items were actually dropped by guardrails.

    Title normalization alone (for instance Bangumi resolving a Japanese title to
    ``name_cn``) must NOT overwrite Xiaoxun's natural answer with robotic boilerplate.
    """
    if len(items) == len(raw_items):
        return answer
    if items:
        kept_keys = {
            (
                int(it["bangumi_subject_id"]) if it.get("bangumi_subject_id") else None,
                str(it.get("title") or "").strip().lower(),
            )
            for it in items
        }
        dropped_titles = [
            str(raw.get("title") or "").strip()
            for raw in raw_items
            if str(raw.get("title") or "").strip()
            and (
                int(raw["bangumi_subject_id"]) if raw.get("bangumi_subject_id") else None,
                str(raw.get("title") or "").strip().lower(),
            ) not in kept_keys
        ]
        mentions_dropped = any(title and title in answer for title in dropped_titles)
        if not mentions_dropped:
            return answer
        if has_ui:
            return "小寻按你的条件核对了一遍，符合要求的作品都整理在下面卡片里啦，点开就能看详情或直接安排下载～"
        return (
            "小寻按你的条件核对筛选了一下，下面这几部最合拍："
            + "\n\n"
            + "\n".join(f"- **{item['title']}**：{item['reason']}" for item in items)
        )
    if raw_items:
        notes: list[str] = []
        if unverified:
            notes.append(f"{unverified} 部未能通过资料核验")
        notes.extend(stage_drops)
        drop_detail = "，".join(notes)
        return (
            f"暂时没有可确认符合条件的作品：模型给出 {len(raw_items)} 个候选"
            + (f"，{drop_detail}。" if drop_detail else "，但都未通过核验。")
            + "可以放宽条件后再试。"
        )
    return "暂时没有可确认符合条件的作品，可以调整条件后再试。"


def build_autonomous_run_intent(
    *,
    query: str,
    local_search: Any = True,
    followup: bool = False,
    scrape_review: bool = False,
) -> tuple[dict[str, Any], str]:
    """Build a lightweight, zero-LLM-call autonomous run intent.

    Replaces the legacy find-anime pre-router and tool-less direct_mode so
    every user turn enters the unified autonomous tool loop directly with
    full planning and cross-tool freedom.
    """
    explicit_local = explicit_local_only_query(query)
    if scrape_review:
        response_mode = "action"
        mode = "scrape_review"
        depth = "quick"
    elif followup:
        response_mode = "lookup"
        mode = "followup"
        depth = "quick"
    else:
        response_mode = "action" if explicit_action_query(query) else "autonomous"
        mode = "autonomous"
        depth = "autonomous"

    intent: dict[str, Any] = {
        "search_terms": [],
        "genres": [],
        "exclude": [],
        "year_from": None,
        "year_to": None,
        "min_rating": None,
        "completed": None,
        "local_only": bool(explicit_local),
        "exclude_local": bool(local_search is False and not explicit_local),
        "conversation_only": False,
        "response_mode": response_mode,
        "status_query": bool(followup and not scrape_review),
        "research_depth": depth,
        "needs_clarification": False,
        "clarifying_question": "",
        "followup": bool(followup),
    }
    return intent, mode


def build_autonomous_history_turns(
    messages: Sequence[Mapping[str, Any]],
    *,
    current_query: str,
    limit: int = 10,
) -> list[dict[str, str]]:
    """Convert persisted thread messages into real multi-turn user/assistant turns."""
    turns: list[dict[str, str]] = []
    cleaned_query = " ".join(str(current_query or "").split()).strip()
    relevant = [
        m for m in messages
        if isinstance(m, Mapping)
        and str(m.get("role") or "") in {"user", "assistant"}
        and not (isinstance(m.get("payload"), Mapping) and (m["payload"].get("hidden") or m["payload"].get("followup")))
    ]
    # Drop the trailing persisted copy of the current user turn (already sent as the active user turn).
    if relevant and str(relevant[-1].get("role") or "") == "user":
        tail_text = " ".join(str(relevant[-1].get("content") or "").split()).strip()
        if tail_text == cleaned_query:
            relevant = relevant[:-1]
    for msg in relevant[-limit:]:
        role = str(msg.get("role") or "")
        text = str(msg.get("content") or "").strip()[:1_200]
        if text:
            turns.append({"role": role, "content": text})
    return turns


_AGENT_ENVELOPE_KEYS: frozenset[str] = frozenset(
    {"answer", "items", "fixes", "resources", "memory", "user_memory"}
)


def _is_agent_envelope_dict(parsed: Mapping[str, Any]) -> bool:
    """Return True only when a parsed JSON object uses Agent protocol envelope keys.

    Prevents user-facing domain JSON objects (such as custom theme specs
    ``{"name": ..., "primary": "#..."}``, config snippets, or API examples)
    from being mistaken for an empty ``{"answer": ...}`` protocol envelope.
    """
    return any(key in parsed for key in _AGENT_ENVELOPE_KEYS)


def _starts_with_non_envelope_json(text: str) -> bool:
    """Return True when ``text`` begins with a complete, valid non-envelope JSON object (optionally followed by prose)."""
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return False
    try:
        parsed, _end = json.JSONDecoder().raw_decode(stripped)
    except ValueError:
        return False
    return isinstance(parsed, dict) and not _is_agent_envelope_dict(parsed)


def looks_like_json_envelope(content: str) -> bool:
    """Return True when the entire raw model output appears to be a single JSON envelope (possibly fenced)."""
    text = str(content or "").strip()
    if not text:
        return False
    if text.startswith("{"):
        return not _starts_with_non_envelope_json(text)
    if text.startswith("```"):
        lines = text.splitlines()
        first = lines[0].strip().lower()
        if first not in {"```", "```json"} or len(lines) < 2:
            return False
        # Fenced JSON followed by prose (e.g. ```json {...} ``` + 字体/启动图 lines) is Markdown, not an envelope.
        closing_idx = next((idx for idx in range(1, len(lines)) if lines[idx].strip() == "```"), -1)
        if closing_idx != -1 and "\n".join(lines[closing_idx + 1:]).strip():
            return False
        body = "\n".join(lines[1:closing_idx] if closing_idx != -1 else lines[1:]).lstrip()
        return body.startswith("{") and not _starts_with_non_envelope_json(body)
    return False


def parse_autonomous_final_output(client: Any, content: str) -> tuple[dict[str, Any] | None, bool]:
    """Parse final model output, accepting structured JSON envelopes, domain JSON payloads, and Markdown prose.

    Returns ``(parsed_dict, attempted_json)``.
    - Valid Agent envelope JSON dict -> ``(parsed, True)``.
    - Valid non-envelope user-facing JSON (e.g. theme spec, config snippet, JSON + prose) -> ``({"answer": text, "items": []}, False)``.
    - Broken/truncated Agent envelope attempt -> ``(None, True)`` so caller can run one repair turn.
    - Clean natural prose/Markdown -> ``({"answer": text, "items": []}, False)`` directly.
    """
    text = str(content or "").strip()
    if not text:
        return None, False
    attempted_json = looks_like_json_envelope(text)
    if attempted_json:
        try:
            parsed = client.parse_json_content(text)
            if isinstance(parsed, dict):
                if _is_agent_envelope_dict(parsed):
                    return parsed, True
                return {"answer": text, "items": []}, False
        except Exception:
            return None, True
        return None, True
    return {"answer": text, "items": []}, False


def visible_stage_note(*, model_text: str, continuing: bool) -> str:
    """Return a user-visible stage conclusion only when the model wrote a real mid-loop note.

    Skips mechanical per-tool boilerplate recaps (which belong in the expandable
    retrieval log, not the summary timeline) and skips final-turn JSON text.
    """
    if not continuing:
        return ""
    text = " ".join(str(model_text or "").split()).strip()
    if not text or text.lstrip().startswith(("{", "[", "```")):
        return ""
    return text[:240]
