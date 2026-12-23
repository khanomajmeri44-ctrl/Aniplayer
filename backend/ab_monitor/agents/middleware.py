"""Conversation pre-model middleware for the agentic harness.

Inspired by:
- Eino ADK ``middlewares/patchtoolcalls`` (dangling tool-call repair)
- Eino ADK ``middlewares/reduction`` & OpenAI Agents SDK ``ToolOutputTrimmer``
  (full-weight context accounting, stale reasoning pruning, structured preview archiving)
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

ARCHIVED_TOOL_PREFIX = "[已归档]"
DEFAULT_COMPACT_EXCLUDE_TOOLS = frozenset({"update_plan"})
LARGE_ARGUMENTS_THRESHOLD = 4_000


def _ensure_tool_call_id(call: dict[str, Any], fallback_id: str) -> str:
    call_id = str(call.get("id") or "").strip()
    if not call_id:
        call_id = fallback_id
        call["id"] = call_id
    return call_id


def patch_dangling_tool_calls(conversation: list[dict[str, Any]]) -> int:
    """Repair wire protocol invariants in-place before every model call.

    Guarantees (required by DeepSeek / OpenAI-compatible chat APIs):
    1. Every assistant ``tool_calls`` entry has a non-empty ``id``.
    2. Every assistant ``tool_calls`` entry is followed by a matching ``role="tool"``
       reply before the next non-tool turn; missing replies are patched with a
       sanitized interrupted-call JSON placeholder.
    3. Orphan ``role="tool"`` messages whose ``tool_call_id`` does not belong to an
       active preceding assistant ``tool_calls`` batch are removed.

    Returns the number of repairs performed (patched replies + removed orphans).
    """
    if not conversation:
        return 0

    repaired: list[dict[str, Any]] = []
    repairs = 0
    idx = 0
    total = len(conversation)
    synthetic_counter = 0

    while idx < total:
        msg = conversation[idx]
        role = str(msg.get("role") or "")
        if role == "assistant" and isinstance(msg.get("tool_calls"), list) and msg["tool_calls"]:
            calls = [call for call in msg["tool_calls"] if isinstance(call, dict)]
            if not calls:
                cleaned = dict(msg)
                cleaned.pop("tool_calls", None)
                repaired.append(cleaned)
                repairs += 1
                idx += 1
                continue

            expected_order: list[tuple[str, str]] = []
            seen_ids: set[str] = set()
            for pos, call in enumerate(calls):
                synthetic_counter += 1
                cid = _ensure_tool_call_id(call, f"patched_call_{idx}_{pos}_{synthetic_counter}")
                if cid in seen_ids:
                    cid = f"{cid}_{synthetic_counter}"
                    call["id"] = cid
                    repairs += 1
                seen_ids.add(cid)
                raw_fn = call.get("function")
                fn = raw_fn if isinstance(raw_fn, dict) else {}
                expected_order.append((cid, str(fn.get("name") or "")))

            repaired.append(msg)
            idx += 1

            # Collect immediately following tool messages for this assistant turn.
            replies_by_id: dict[str, dict[str, Any]] = {}
            while idx < total and str(conversation[idx].get("role") or "") == "tool":
                tool_msg = conversation[idx]
                reply_id = str(tool_msg.get("tool_call_id") or "").strip()
                if reply_id in seen_ids and reply_id not in replies_by_id:
                    replies_by_id[reply_id] = tool_msg
                else:
                    # Orphan or duplicate tool reply.
                    repairs += 1
                idx += 1

            for cid, tool_name in expected_order:
                existing = replies_by_id.get(cid)
                if existing is not None:
                    repaired.append(existing)
                else:
                    repaired.append(
                        {
                            "role": "tool",
                            "tool_call_id": cid,
                            "content": json.dumps(
                                {
                                    "ok": False,
                                    "tool": tool_name,
                                    "patched": True,
                                    "error": "该工具调用在先前步骤被中断或未返回结果，请勿假设其已成功。",
                                },
                                ensure_ascii=False,
                            ),
                        }
                    )
                    repairs += 1
            continue

        if role == "tool":
            # Orphan tool message with no preceding assistant tool_calls turn.
            repairs += 1
            idx += 1
            continue

        repaired.append(msg)
        idx += 1

    if repairs:
        conversation[:] = repaired
    return repairs


def _message_char_weight(message: dict[str, Any]) -> int:
    weight = len(str(message.get("content") or ""))
    reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str):
        weight += len(reasoning)
    tool_calls = message.get("tool_calls")
    if isinstance(tool_calls, list):
        for call in tool_calls:
            if not isinstance(call, dict):
                continue
            fn = call.get("function")
            if isinstance(fn, dict):
                weight += len(str(fn.get("name") or "")) + len(str(fn.get("arguments") or ""))
    return weight


def estimate_conversation_chars(conversation: list[dict[str, Any]]) -> int:
    """Count total character weight including content, reasoning_content, and tool_call arguments."""
    return sum(_message_char_weight(message) for message in conversation)


def _build_call_id_to_tool_name(conversation: list[dict[str, Any]]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for message in conversation:
        if message.get("role") != "assistant":
            continue
        calls = message.get("tool_calls")
        if not isinstance(calls, list):
            continue
        for call in calls:
            if not isinstance(call, dict):
                continue
            cid = str(call.get("id") or "").strip()
            raw_fn = call.get("function")
            fn = raw_fn if isinstance(raw_fn, dict) else {}
            name = str(fn.get("name") or "").strip()
            if cid and name:
                mapping[cid] = name
    return mapping


def _structured_tool_preview(content: str, tool_name: str) -> str:
    """Produce a compact archived summary that preserves key JSON status fields."""
    summary_parts: list[str] = []
    try:
        parsed = json.loads(content)
    except (TypeError, ValueError):
        parsed = None

    if isinstance(parsed, dict):
        meta: dict[str, Any] = {}
        if tool_name:
            meta["tool"] = tool_name
        for key in ("ok", "total", "count", "job_id", "title", "status", "pending_approval"):
            if key in parsed and parsed[key] not in (None, ""):
                meta[key] = parsed[key]
        if parsed.get("error"):
            meta["error"] = str(parsed["error"])[:120]
        if parsed.get("message"):
            meta["message"] = str(parsed["message"])[:120]
        for list_key in ("items", "results", "images", "jobs", "files", "reviews"):
            val = parsed.get(list_key)
            if isinstance(val, list):
                meta[f"{list_key}_count"] = len(val)
        if meta:
            summary_parts.append(json.dumps(meta, ensure_ascii=False, separators=(",", ":")))

    snippet = summary_parts[0] if summary_parts else content[:160]
    return f"{ARCHIVED_TOOL_PREFIX} 该工具结果已在早前轮次给出；如需其中条目请勿重复引用。{snippet[:220]}"


def compact_conversation(
    conversation: list[dict[str, Any]],
    *,
    budget_chars: int = 60_000,
    keep_recent: int = 6,
    exclude_tools: Iterable[str] = DEFAULT_COMPACT_EXCLUDE_TOOLS,
    aggressive: bool = False,
) -> int:
    """Reduce conversation size in-place when weight exceeds budget_chars.

    Three-stage reduction:
    1. Prune stale ``reasoning_content`` from older assistant turns (keeps the
       most recent assistant turn intact for thinking-model continuity).
    2. Archive older tool outputs (retaining the latest ``keep_recent`` tool
       messages and skipping ``exclude_tools``) with a structured JSON preview.
    3. In ``aggressive`` mode (context-overflow recovery), also shrink bulky
       historical ``tool_calls`` arguments (e.g. large ``render_ui`` payloads)
       so the retry fits comfortably inside the model window.
    """
    total = estimate_conversation_chars(conversation)
    if total <= budget_chars and not aggressive:
        return 0

    saved = 0
    excluded = frozenset(exclude_tools)
    call_to_tool = _build_call_id_to_tool_name(conversation)

    # Phase 1: Prune stale reasoning_content from older assistant turns.
    assistant_with_reasoning = [
        idx
        for idx, msg in enumerate(conversation)
        if msg.get("role") == "assistant" and isinstance(msg.get("reasoning_content"), str) and msg["reasoning_content"]
    ]
    keep_reasoning_tail = 0 if aggressive else 1
    prune_reasoning = assistant_with_reasoning[:-keep_reasoning_tail] if keep_reasoning_tail else assistant_with_reasoning
    for idx in prune_reasoning:
        old = str(conversation[idx].pop("reasoning_content", ""))
        saved += len(old)

    if not aggressive and total - saved <= budget_chars:
        return saved

    # Phase 2: Archive older tool results with structured previews.
    tool_indexes = [idx for idx, msg in enumerate(conversation) if msg.get("role") == "tool"]
    if len(tool_indexes) > keep_recent:
        doomed = tool_indexes[:-keep_recent] if keep_recent > 0 else tool_indexes
        for idx in doomed:
            msg = conversation[idx]
            content = str(msg.get("content") or "")
            if content.startswith(ARCHIVED_TOOL_PREFIX):
                continue
            cid = str(msg.get("tool_call_id") or "")
            tool_name = call_to_tool.get(cid, "")
            if tool_name and tool_name in excluded and not aggressive:
                continue
            compact = _structured_tool_preview(content, tool_name)
            if len(compact) < len(content):
                saved += len(content) - len(compact)
                msg["content"] = compact

    # Phase 3: In aggressive overflow mode (or if still way over budget), shrink
    # bulky historical tool_calls arguments from earlier turns.
    if aggressive or (total - saved > budget_chars):
        assistant_call_turns = [
            idx
            for idx, msg in enumerate(conversation)
            if msg.get("role") == "assistant" and isinstance(msg.get("tool_calls"), list) and msg["tool_calls"]
        ]
        older_turns = assistant_call_turns[:-1] if len(assistant_call_turns) > 1 else []
        for idx in older_turns:
            for call in conversation[idx]["tool_calls"]:
                if not isinstance(call, dict):
                    continue
                fn = call.get("function")
                if not isinstance(fn, dict):
                    continue
                raw_args = str(fn.get("arguments") or "")
                if len(raw_args) > LARGE_ARGUMENTS_THRESHOLD:
                    stub = json.dumps({"_archived": True, "bytes": len(raw_args)}, ensure_ascii=False)
                    saved += len(raw_args) - len(stub)
                    fn["arguments"] = stub

    return saved


def _shrink_value(value: Any, max_str: int, max_list: int, depth: int = 0) -> Any:
    """Recursively shrink long strings and lists without mutating the original payload."""
    if isinstance(value, str):
        if len(value) <= max_str:
            return value
        keep = max(32, max_str - 1)
        return value[:keep] + "…"
    if depth >= 5:
        return value
    if isinstance(value, list):
        return [_shrink_value(item, max_str, max_list, depth + 1) for item in value[:max_list]]
    if isinstance(value, dict):
        return {k: _shrink_value(v, max_str, max_list, depth + 1) for k, v in value.items()}
    return value


def trim_oversized_tool_payload(result: dict[str, Any], cap: int) -> str:
    """Serialize a tool result within ``cap`` chars while preserving maximum useful content.

    1. Never mutates ``result`` (callers may share cached dicts across turns).
    2. For list-shaped payloads (``results``/``files``/``items``/``episodes``/``entries``/``data``),
       binary-searches the maximum prefix that fits as valid JSON with ``truncated=True``.
    3. For rich text/object payloads (e.g. ``read_web_page``, ``get_bangumi_subject``, MCP tools),
       progressively trims long string/list fields so the model still receives real content
       instead of an empty "result too large" stub.
    """
    payload = {key: value for key, value in result.items() if key != "_result_budget"}
    text = json.dumps(payload, ensure_ascii=False)
    if len(text) <= cap:
        return text

    for row_key in ("results", "files", "items", "episodes", "entries", "matches", "data"):
        rows = payload.get(row_key)
        if not (isinstance(rows, list) and rows):
            continue
        total_key = f"total_{row_key}" if row_key in {"results", "files"} else ""
        returned_key = f"returned_{row_key}" if row_key in {"results", "files"} else ""
        total_count = len(rows)
        if total_key:
            try:
                declared_total = int(payload.get(total_key) or 0)
            except (TypeError, ValueError):
                declared_total = 0
            total_count = max(declared_total, len(rows))
        low, high = 0, len(rows)
        best: dict[str, Any] | None = None
        while low <= high:
            mid = (low + high) // 2
            candidate = {**payload, row_key: rows[:mid], "truncated": True}
            if total_key:
                candidate[total_key] = total_count
            if returned_key and returned_key in payload:
                candidate[returned_key] = mid
            if len(json.dumps(candidate, ensure_ascii=False)) <= cap:
                best = candidate
                low = mid + 1
            else:
                high = mid - 1
        if best is not None and best.get(row_key):
            return json.dumps(best, ensure_ascii=False)

    # Progressively shrink long strings/nested lists (e.g. webpage body, MCP JSON)
    # so rich non-list outputs retain as much real information as fits in ``cap``.
    for max_str, max_list in (
        (max(1_000, cap // 2), 40),
        (max(600, cap // 4), 20),
        (max(300, cap // 8), 10),
        (160, 5),
        (80, 3),
    ):
        shrunk = _shrink_value(payload, max_str=max_str, max_list=max_list)
        if isinstance(shrunk, dict):
            shrunk["truncated"] = True
            candidate_text = json.dumps(shrunk, ensure_ascii=False)
            if len(candidate_text) <= cap:
                return candidate_text

    return json.dumps(
        {"ok": bool(payload.get("ok")), "truncated": True, "note": "结果过大已裁剪，可缩小范围或分段查询"},
        ensure_ascii=False,
    )[:cap]
