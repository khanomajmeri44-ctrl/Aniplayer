"""Cross-process mid-run user steering and progressive stage milestone helpers.

Keeps mid-run interjection and ChatGPT-style stage reporting modular and out of
the growth-frozen ``services/agent.py`` module:
- ``submit_run_interjection`` stores a user steering turn in ``agent_messages``
  (zero schema migration, safe across ``aniplayer-web`` and ``aniplayer-worker``)
  and records an immediate live log entry on the active run;
- ``RunSteeringInbox`` polls newly arrived interjections inside the autonomous
  tool loop, injects them into the conversation with budget relief, and emits
  visible stage/steering acknowledgements;
- ``build_requirement_stage``, ``extract_round_highlights``, ``build_stage_outcome``,
  and ``format_plan_stage`` produce concise, informative phase outcomes after
  each completed stage before continuing to the next phase.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

ACTIVE_STEER_STATUSES: frozenset[str] = frozenset({"queued", "planning", "researching", "composing"})
MAX_INTERJECTION_CHARS = 4_000

CleanText = Callable[[Any, int], str]


def _default_clean_text(value: Any, limit: int = 240) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def submit_run_interjection(
    repository: Any,
    *,
    run_id: str,
    owner_id: str,
    content: str,
    clean_text: CleanText = _default_clean_text,
) -> dict[str, Any]:
    """Attach a user steering message to an active agent run (web -> worker via SQLite)."""
    run = repository.get_agent_run(run_id, owner_id)
    if not run:
        return {"ok": False, "status_code": 404, "error": "Agent 任务不存在"}
    if str(run.get("status") or "") not in ACTIVE_STEER_STATUSES:
        return {
            "ok": False,
            "status_code": 409,
            "error": "当前任务已结束，请直接发送新消息",
            "run": run,
        }
    if len(content.strip()) > MAX_INTERJECTION_CHARS:
        return {"ok": False, "status_code": 400, "error": f"插话最多 {MAX_INTERJECTION_CHARS} 字，请分段发送"}
    text = clean_text(content, MAX_INTERJECTION_CHARS)
    if not text:
        return {"ok": False, "status_code": 400, "error": "插话内容不能为空"}
    thread_id = str(run.get("thread_id") or "")
    if not thread_id:
        return {"ok": False, "status_code": 400, "error": "任务缺少所属会话"}
    try:
        message = repository.append_agent_message(
            thread_id,
            owner_id,
            "user",
            text,
            payload={"interject_run_id": run_id, "steering": True},
        )
    except ValueError as exc:
        return {"ok": False, "status_code": 409, "error": str(exc)}
    # The worker owns result. Return an acknowledgement without writing a stale snapshot.
    current_result = run.get("result") if isinstance(run.get("result"), dict) else {}
    updated_result = dict(current_result)
    existing_log = [
        dict(entry)
        for entry in (updated_result.get("log") or [])
        if isinstance(entry, dict)
    ]
    existing_log.append({
        "at": time.time(),
        "kind": "steering",
        "text": f"收到插话，准备调整方向：{text[:120]}",
    })
    updated_result["log"] = existing_log[-120:]
    updated_run = {**run, "result": updated_result}
    return {"ok": True, "message": message, "run": updated_run}


@dataclass(slots=True)
class RunSteeringInbox:
    """SQLite-backed steering inbox polled by the autonomous agent loop."""

    repository: Any
    thread_id: str
    owner_id: str
    run_id: str
    consumed_ids: set[str] = field(default_factory=set)
    received: list[dict[str, Any]] = field(default_factory=list)

    def drain(self) -> list[dict[str, Any]]:
        if not (self.repository and self.thread_id and self.owner_id and self.run_id):
            return []
        list_fn = getattr(self.repository, "list_agent_messages", None)
        if not callable(list_fn):
            return []
        try:
            messages = list_fn(self.thread_id, self.owner_id, limit=40)
        except Exception:
            return []
        fresh: list[dict[str, Any]] = []
        for msg in messages or []:
            if not isinstance(msg, Mapping):
                continue
            if str(msg.get("role") or "") != "user":
                continue
            payload = msg.get("payload")
            if not isinstance(payload, Mapping):
                continue
            if str(payload.get("interject_run_id") or "") != self.run_id:
                continue
            msg_id = str(msg.get("id") or "")
            if not msg_id or msg_id in self.consumed_ids:
                continue
            text = _default_clean_text(msg.get("content"), MAX_INTERJECTION_CHARS)
            if not text:
                self.consumed_ids.add(msg_id)
                continue
            self.consumed_ids.add(msg_id)
            record = {"id": msg_id, "text": text, "at": float(msg.get("created_at") or time.time())}
            self.received.append(record)
            fresh.append(record)
        return fresh

    def apply_to_conversation(
        self,
        conversation: list[dict[str, Any]],
        *,
        round_no: int = 0,
        budget: Any = None,
        on_event: Callable[[str, str], None] | None = None,
        emit_stage: Callable[[str, int], None] | None = None,
    ) -> int:
        fresh = self.drain()
        if not fresh:
            return 0
        for item in fresh:
            text = item["text"]
            conversation.append({
                "role": "user",
                "content": (
                    f"【用户执行中插话调整方向】{text}\n"
                    "请立即优先遵循用户刚补充的新方向，调整后续检索、筛选、试种或回答策略；"
                    "如果仍需继续调用工具，先用 1 句自然中文简明回应你的调整方向，再继续执行。"
                ),
            })
            if on_event:
                on_event("steering", f"已按插话调整方向：{text[:120]}")
            if emit_stage:
                emit_stage(f"收到你的插话，已调整方向：{text[:120]}", round_no)
        if budget is not None:
            budget.no_progress = 0
            if getattr(budget, "can_extend", None) and budget.can_extend():
                budget.extend()
        return len(fresh)


def build_requirement_stage(intent: Mapping[str, Any], *, clean_text: CleanText = _default_clean_text) -> str:
    """Build the initial requirement confirmation line for multi-step runs."""
    bits: list[str] = []
    if str(intent.get("response_mode") or "") == "action":
        bits.append("执行请求的操作并以工具结果为准")
    elif intent.get("status_query"):
        bits.append("查询实时任务状态")
    else:
        terms = [clean_text(item, 60) for item in intent.get("search_terms") or [] if clean_text(item, 60)]
        if terms:
            bits.append("检索「" + "、".join(terms[:3]) + "」")
        if intent.get("local_only"):
            bits.append("只看本地片库")
        elif intent.get("exclude_local"):
            bits.append("排除片库已有")
        minimum = intent.get("min_rating")
        if minimum:
            bits.append(f"评分不低于 {minimum}")
    return "已确认需求：" + "；".join(bits) + "。" if bits else ""


def extract_round_highlights(
    specs: Sequence[Mapping[str, Any]],
    executed: Sequence[Mapping[str, Any]],
    *,
    clean_text: CleanText = _default_clean_text,
) -> list[str]:
    """Extract up to 3 concrete findings from a completed tool round for stage reporting."""
    titles: list[str] = []
    seen_titles: set[str] = set()
    notes: list[str] = []

    def add_title(raw: Any) -> None:
        text = clean_text(raw, 40)
        if text and text not in seen_titles and len(titles) < 3:
            seen_titles.add(text)
            titles.append(f"《{text}》")

    for spec, result in zip(specs, executed, strict=False):
        if not isinstance(result, Mapping):
            continue
        name = str(spec.get("name") or "")
        if name == "load_skill" and result.get("ok"):
            skill_title = clean_text(result.get("title"), 36)
            if skill_title:
                notes.append(f"已加载技能「{skill_title}」")
            continue
        if name == "render_ui" and result.get("ok"):
            ui_title = clean_text(result.get("title"), 40)
            notes.append(f"已生成可视化卡片「{ui_title or '交互面板'}」")
            continue
        subject = result.get("subject")
        if isinstance(subject, Mapping):
            add_title(subject.get("name_cn") or subject.get("name") or subject.get("title"))
        for list_key in ("results", "items", "candidates", "works", "entries"):
            rows = result.get(list_key)
            if not isinstance(rows, list):
                continue
            for row in rows[:4]:
                if isinstance(row, Mapping):
                    add_title(row.get("name_cn") or row.get("title") or row.get("name"))
        msg = clean_text(result.get("message"), 60)
        if msg and name in {"download_best_release", "quark_fetch_download", "subscribe_anime"}:
            notes.append(msg)

    highlights: list[str] = []
    if titles:
        highlights.append("已查到 " + "、".join(titles))
    for note in notes:
        if note not in highlights and len(highlights) < 3:
            highlights.append(note)
    return highlights[:3]


_FENCE_STRIP_RE = re.compile(r"```[\s\S]*?```")


def extract_interim_stage_text(model_text: Any, limit: int = 320) -> str:
    """Extract clean natural-language interim stage prose from a tool-calling turn.

    Ignores fenced code blocks, raw JSON envelopes, and tiny filler fragments so
    only human-readable phase summaries are promoted into persistent stage logs.
    """
    cleaned = " ".join(_FENCE_STRIP_RE.sub("", str(model_text or "")).split()).strip()
    if len(cleaned) < 4 or cleaned.lstrip().startswith(("{", "[")):
        return ""
    return cleaned[:limit]


def build_stage_outcome(
    *,
    labels: Sequence[str],
    new_items: int = 0,
    errors: int = 0,
    model_text: str = "",
    highlights: Sequence[str] = (),
    continuing: bool = True,
) -> str:
    """Format one visible, ChatGPT-style stage milestone before continuing to the next phase."""
    cleaned_model = extract_interim_stage_text(model_text)
    if cleaned_model:
        return cleaned_model
    tools = "、".join(dict.fromkeys(str(label) for label in labels if str(label)))
    if not tools:
        return ""
    clean_highlights = [h for h in highlights if h]
    if clean_highlights:
        summary = f"已完成{tools}：{'；'.join(clean_highlights)}"
    elif new_items > 0:
        summary = f"已完成{tools}，本阶段新增 {new_items} 条资料"
    else:
        summary = f"已完成{tools}核对"
    if errors > 0:
        summary += f"（{errors} 项返回异常）"
    return summary + ("，继续推进下一步。" if continuing else "，正在整理最终回答。")


def format_plan_stage(
    raw_plan: Any,
    last_signature: tuple[tuple[str, str], ...] | None,
) -> tuple[tuple[tuple[str, str], ...] | None, list[dict[str, Any]] | None, str]:
    """Convert an ``update_plan`` payload into UI steps + a readable stage summary if changed."""
    plan_steps: list[Any] = raw_plan if isinstance(raw_plan, list) else []
    signature = tuple(
        (str(step.get("step") or ""), str(step.get("status") or ""))
        for step in plan_steps
        if isinstance(step, dict) and step.get("step")
    )
    if not signature or signature == last_signature:
        return last_signature, None, ""
    model_steps = [
        {
            "id": f"plan-{index + 1}",
            "title": text,
            "detail": "",
            "status": "completed" if status == "completed" else "running" if status == "in_progress" else "pending",
        }
        for index, (text, status) in enumerate(signature)
    ]
    markers = {"completed": "✓", "in_progress": "…", "pending": "○"}
    plan_text = "执行计划：" + "；".join(f"{markers.get(status, '○')}{text}" for text, status in signature)
    return signature, model_steps, plan_text
