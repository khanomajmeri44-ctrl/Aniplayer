"""Autonomous tool loop, evidence, steering and completion checks."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from typing import TYPE_CHECKING, Any

from ..mcp.manager import BoundMcpTool
from ..services.scrape_review_dispatch import SCRAPE_REVIEW_TOOLS, ScrapeReviewRun, record_scrape_tool_result
from . import download_target as targets
from .admission import AGENT_IMAGE_MAX
from .completion import attempt_final_wording_repair, completion_correction, parse_candidate_answer, review_completion
from .contracts import AgentToolRegistry
from .errors import AGENT_AI_INVALID_RESPONSE, AGENT_AI_UNAVAILABLE, AGENT_COMPLETION_UNVERIFIED, AgentAIError
from .execution_scope import _check_source_execution, _source_retry_wait
from .harness import (
    FINAL_ANSWER_GRACE_SECONDS,
    HARD_MAX_ROUNDS,
    HARD_MAX_WALL_SECONDS,
    ToolCircuitBreaker,
    ToolLoopBudget,
    dedupe_tool_specs,
    is_mutating_tool_call,
    parse_tool_arguments,
    partition_execution_batches,
    research_budget,
    validate_tool_arguments,
)
from .intent_policy import build_autonomous_history_turns, parse_autonomous_final_output, reconcile_filtered_answer
from .limits import AGENT_MAX_TOOL_CALLS_PER_ROUND, AGENT_RECOMMENDATION_LIMIT
from .middleware import compact_conversation as _compact_conversation_impl
from .middleware import patch_dangling_tool_calls
from .presentation import _as_dict, _as_dict_list, _clean_text, _redact_trace_text, _safe_error
from .prompts import AGENT_EMPTY_ANSWER_REPAIR_PROMPT, AGENT_FINAL_JSON_INSTRUCTION, build_autonomous_system_prompt
from .recommendations import RecommendationEvidence, positive_id, rating_number
from .release_evidence import SourceLedger, _harvest_web_urls
from .run_scope import bind_backfill_fetch, scope_denial
from .steering import (
    RunSteeringInbox,
    build_requirement_stage,
    build_stage_outcome,
    extract_interim_stage_text,
    extract_round_highlights,
    format_plan_stage,
)
from .tool_labels import AGENT_TOOL_LABELS
from .tool_results import _fit_tool_result, _tool_arg_summary, _transient_tool_error
from .usage import active_usage_tracker, commit_round_usage
from .visual_policy import (
    format_render_ui_tool_reply,
    normalize_render_ui_arguments,
    synthesize_fallback_ui_documents,
    upsert_ui_document,
    visual_nudge_message,
)
from .work_identity import _SEED_RELATION_MARKERS, _normalized, _year_in_bounds

if TYPE_CHECKING:
    from ..services.agent import AgentService

LOG = logging.getLogger("ab_monitor.agent")


def agentic_research(
    service: AgentService,
    intent: dict[str, Any],
    query: str,
    messages: list[dict[str, Any]],
    *,
    seeds: list[str] | None = None,
    taste: dict[str, Any] | None = None,
    user_id: str = '',
    web_seen: set[str] | None = None,
    progress: Callable[[str, str], None] | None = None,
    on_event: Callable[[str, str], None] | None = None,
    stream_sink: Callable[[str], None] | None = None,
    tool_delta_sink: Callable[[str, str], None] | None = None,
    images: list[str] | None = None,
    cancel_requested: Callable[[], bool] | None = None,
    principal: dict[str, Any] | None = None,
    run_id: str = '',
    thread_id: str = '',
    backfill: bool = False,
    backfill_detail: dict[str, Any] | None = None,
    followup_context: dict[str, Any] | None = None,
    scrape_review: ScrapeReviewRun | None = None,
    ledger: dict[str, Any] | None = None,
    checkpoint: Callable[[], None] | None = None,
    previous_items: list[dict[str, Any]] | None = None,
    pending_memories: dict[str, Any] | None = None,
    pool_factory: Callable[..., ThreadPoolExecutor],
) -> dict[str, Any]:
    """Autonomous multi-step tool loop: the model decides what to search,
        sees results, searches again, and finally answers. Any failure raises
        an AgentAIError; run_job returns its user-facing code, never falls back
        to the deterministic recommendation pipeline."""
    client = service.runtime.research.model()
    if not client.available():
        raise AgentAIError(AGENT_AI_UNAVAILABLE)
    seed_titles = [str(item) for item in (seeds or []) if str(item).strip()]
    taste_profile = taste if isinstance(taste, dict) else {}
    seen: dict[str, set[int]] = {"bangumi": set(), "mikan": set(), "local": set()}
    tool_calls: dict[str, int] = defaultdict(int)
    tool_metrics: dict[str, dict[str, Any]] = {}
    evidence = RecommendationEvidence()
    tool_cache: dict[str, dict[str, Any]] = {}
    approvals: list[dict[str, Any]] = []
    operations: list[dict[str, Any]] = []
    successful_tool_names: set[str] = set()
    successful_execution_keys: set[str] = set()
    executed_keys: set[str] = set()
    failure_cache: dict[str, dict[str, Any]] = {}
    ui_documents: list[dict[str, Any]] = list(ledger.get("ui") or [])[:8] if ledger is not None else []
    completion_corrections = 0
    visual_nudges = 0
    counts_lock = threading.Lock()
    # 网络猎取的 URL 白名单: 只有工具实际返回过的链接才能成为下载提案,
    # 模型编造的 magnet/页面在这里被拒绝。集合由调用方传入以便提案校验。
    if web_seen is None:
        web_seen = set()
    # 权限即能力: 模型只看到当前账户有权限调用的工具, 注册表 execute 里
    # 还有硬门禁兜底。principal=None 的系统循环不受限。
    if principal is None:
        allowed_tools = service._agent_tool_definitions()
    else:
        allowed_tools = service.tool_registry.definitions_for(
            principal.get("permissions"),
            bool(principal.get("is_admin")),
        )
    if scrape_review is not None:
        allowed_tools = [tool for tool in allowed_tools if tool["function"]["name"] in SCRAPE_REVIEW_TOOLS]
    bound_mcp_tools: dict[str, BoundMcpTool] = {}
    if scrape_review is None and not intent.get("local_only"):
        if service.runtime.identity is not None and principal is None:
            # 有账户体系却缺失执行主体时 fail-closed: 不注入任何 MCP 工具。
            LOG.warning("agent mcp injection skipped without principal user=%s run=%s", user_id, run_id)
        else:
            bound_mcp_tools = service.mcp.discover_agent_tools()
            if principal is not None:
                # MCP 工具是注册表之外的第二工具来源, 必须与注册表同级过滤:
                # 未授予 agent.mcp 的账户既看不到也调不到(派发点还有二次硬门禁)。
                bound_mcp_tools = {
                    name: tool
                    for name, tool in bound_mcp_tools.items()
                    if AgentToolRegistry._allowed(
                        tool.spec, principal.get("permissions"), bool(principal.get("is_admin"))
                    )
                }
            if bound_mcp_tools:
                allowed_tools = [
                    *allowed_tools,
                    *(tool.spec.as_function_tool() for tool in bound_mcp_tools.values()),
                ]
    allowed_names = {tool["function"]["name"] for tool in allowed_tools}
    tool_schemas = {
        tool["function"]["name"]: _as_dict(tool["function"].get("parameters"))
        for tool in allowed_tools
    }
    detail = _as_dict(backfill_detail)
    scope = {
        "local_only": bool(intent.get("local_only")),
        "followup": bool(followup_context),
        "backfill": bool(backfill),
        "backfill_episode": detail.get("episode"),
        "backfill_episode_label": detail.get("episode_label"),
        "backfill_title": detail.get("title"),
        "backfill_bangumi_id": detail.get("bangumi_id") or detail.get("id"),
    }
    constraints = {
        "min_rating": intent.get("min_rating"),
        "exclude_local": bool(intent.get("exclude_local")),
        "local_only": bool(intent.get("local_only")),
        "exclude_titles": [_clean_text(item, 60) for item in intent.get("exclude") or []],
        "genres": intent.get("genres") or [],
        "year_from": intent.get("year_from"),
        "year_to": intent.get("year_to"),
        "completed": intent.get("completed"),
    }
    tool_constraints: list[str] = []
    if intent.get("local_only"):
        tool_constraints.append("只查本地片库，不要调用公网搜索、资源站或网盘工具")
    if backfill:
        tool_constraints.append("这是单集缺集补全：只处理指定集，不要用 download_best_release 下载整部/整季包")
    if tool_constraints:
        constraints["工具约束"] = "；".join(tool_constraints)
    from ..agents.prompts import build_scrape_review_system_prompt

    current_thread_id = str(thread_id or "").strip() or next(
        (str(m.get("thread_id") or "") for m in messages if isinstance(m, dict) and m.get("thread_id")),
        "",
    )
    memory = "" if scrape_review is not None else service._combined_memory_block(
        user_id=user_id, query=query, thread_id=current_thread_id,
    )
    system = (
        build_scrape_review_system_prompt(is_admin=bool(principal is not None and principal.get("is_admin")))
        if scrape_review is not None
        else build_autonomous_system_prompt(
            is_admin=bool(principal is not None and principal.get("is_admin")),
            has_images=bool(images),
        )
    )
    conversation: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        *build_autonomous_history_turns(messages, current_query=query, limit=10),
    ]
    active_constraints = {
        k: v for k, v in constraints.items()
        if v not in (None, False, [], "")
    }
    context_block: dict[str, Any] = {"用户请求": _clean_text(query, 1_600)}
    if memory:
        context_block["记忆参考"] = memory
    if active_constraints:
        context_block["运行约束"] = active_constraints
    if seed_titles:
        context_block["口味种子"] = seed_titles
    if scrape_review is None and taste_profile:
        context_block["用户片库"] = taste_profile
    if previous_items:
        context_block["上一轮已核验候选"] = previous_items[:8]
    if images:
        context_block["附带图片"] = f"用户本轮附带 {len(images)} 张截图，请结合画面内容理解需求。"
    if followup_context:
        context_block["后台任务"] = followup_context
    user_payload = (
        _clean_text(query, 1_600)
        if len(context_block) == 1
        else json.dumps(context_block, ensure_ascii=False)
    )
    if images:
        # 多模态轮次: 文本 + 图片(content 数组), 图片上限与提交侧一致。
        user_turn: dict[str, Any] = {
            "role": "user",
            "content": [
                {"type": "text", "text": user_payload},
                *[{"type": "image_url", "image_url": {"url": url}} for url in images[:AGENT_IMAGE_MAX]],
            ],
        }
    else:
        user_turn = {"role": "user", "content": user_payload}
    conversation.append(user_turn)
    stages: list[dict[str, Any]] = []
    last_plan_signature: tuple[tuple[str, str], ...] | None = None
    model_plan_steps: list[dict[str, Any]] = []

    def emit_stage(text: str, round_no: int) -> None:
        text = _redact_trace_text(text, 320)
        if not text or (stages and stages[-1]["text"] == text):
            return
        stages.append({"round": round_no, "text": text})
        if ledger is not None:
            ledger["stages"] = stages
        if on_event:
            on_event("stage", f"阶段 {len(stages)} · {text}")
        if checkpoint is not None:
            checkpoint()

    requirement_stage = build_requirement_stage(intent, clean_text=_clean_text)
    requirements_emitted = False
    steering_inbox = RunSteeringInbox(
        repository=service.repository, thread_id=current_thread_id, owner_id=user_id, run_id=run_id,
    )
    message: dict[str, Any] = {}
    force_final = False
    stop_reason = "answered"
    model_calls = 0
    deduped_calls = 0
    pending_tool_replies: list[tuple[str, dict[str, str]]] = []
    max_rounds, max_wall_seconds = research_budget(intent)
    quick = str(intent.get("research_depth") or "") == "quick"
    budget = ToolLoopBudget(
        max_rounds=max_rounds,
        max_wall_seconds=max_wall_seconds,
        hard_max_rounds=max_rounds if quick else HARD_MAX_ROUNDS,
        hard_max_wall_seconds=max_wall_seconds if quick else HARD_MAX_WALL_SECONDS,
    )
    circuit_breaker = ToolCircuitBreaker()
    exhausted: set[str] = set()
    trial_pending = threading.Event()
    harness_stats: dict[str, Any] = {
        "patched_tool_calls": 0,
        "compacted_chars": 0,
        "model_retries": 0,
    }

    def on_model_retry(reason: str, attempt_no: int, delay: float) -> None:
        harness_stats["model_retries"] += 1
        if ledger is not None and ledger.get("ui_stream"):
            ledger["ui_stream"] = {}
        if on_event:
            if reason == "context_overflow_compact":
                on_event("info", "上下文接近窗口上限，已自动压缩历史后重试…")
            else:
                on_event("info", f"模型请求短暂异常（第 {attempt_no} 次），{delay:.1f}s 后重试…")

    def sync_ledger(*, stop_reason: str | None = None, completion: dict[str, Any] | None = None) -> None:
        if ledger is None:
            return
        ledger.update({
            "version": 2,
            "run_id": run_id,
            "response_mode": str(intent.get("response_mode") or ""),
            "model_calls": model_calls,
            "tool_calls": dict(tool_calls),
            "successful_tools": sorted(successful_tool_names),
            "operations": operations,
            "stages": stages,
            "stop_reason": stop_reason or "",
            "harness": {
                **harness_stats,
                "circuit_open_tools": circuit_breaker.open_tools(),
            },
        })
        if completion:
            ledger["completion"] = completion
        if checkpoint is not None:
            checkpoint()

    def answer_deadline() -> float:
        # 最终修复共享一次固定宽限, 不再每次 repair 向后滑动 45 秒。
        return budget.deadline + FINAL_ANSWER_GRACE_SECONDS

    for round_index in range(budget.hard_max_rounds + 1):
        usage_tracker = active_usage_tracker()
        if cancel_requested and cancel_requested():
            raise InterruptedError("agent research canceled")
        if steering_inbox.apply_to_conversation(
            conversation, round_no=round_index, budget=budget, on_event=on_event, emit_stage=emit_stage,
        ):
            force_final = False
        budget_final, budget_reason = budget.final_round(round_index)
        if budget_final and budget_reason in {"rounds", "wall_clock"} and budget.can_extend():
            budget.extend()
            budget_final, budget_reason = budget.final_round(round_index)
            if not budget_final and on_event:
                on_event("info", "任务仍在推进，继续执行剩余步骤…")
        final_round = force_final or budget_final
        if budget_final:
            stop_reason = budget_reason
            if on_event:
                label = {
                    "rounds": "轮次预算用尽",
                    "wall_clock": "时间预算用尽",
                }.get(budget_reason, "检索预算用尽")
                on_event("info", f"{label}，正在整理最终答案…")
            LOG.info("agent loop finalizing reason=%s round=%s", budget_reason, round_index + 1)
        if final_round:
            final_prompt = (
                "检索预算已用尽或重复检索未带来新资料。请基于已获得的信息立即输出最终 JSON，不要再调用工具。"
                + AGENT_FINAL_JSON_INSTRUCTION
                if scrape_review is not None
                else "本轮工具预算已用尽或重复检索未带来新资料。请基于已获得的信息立即直接回复用户（自然中文/Markdown 或结构化 JSON 均可），不要再调用工具。"
            )
            conversation.append({"role": "user", "content": final_prompt})
        harness_stats["patched_tool_calls"] += patch_dangling_tool_calls(conversation)
        harness_stats["compacted_chars"] += _compact_conversation_impl(conversation)
        for tool_name, reply in pending_tool_replies:
            record_scrape_tool_result(tool_name, reply["content"], seen, scrape_review)
        pending_tool_replies.clear()
        if stream_sink is not None:
            # 新一轮开始先清空上一轮的流式残留, 避免思考期间显示旧答案。
            stream_sink("")
        if on_event:
            # 长思考可能持续数十秒: 轮次开始先发事件, 面板立刻动起来。
            on_event("info", f"第 {round_index + 1} 轮 · 正在结合已有资料思考下一步…")
        if usage_tracker is not None:
            usage_tracker.begin_round(round_index + 1)
        message = (
            service._agent_llm_call(
                conversation,
                None if final_round else allowed_tools,
                stream_sink=stream_sink,
                tool_delta_sink=tool_delta_sink,
                # 最后一轮必须给正文一次机会; 普通轮严格受墙钟截止约束。
                deadline=answer_deadline() if final_round else budget.deadline,
                on_retry=on_model_retry,
            )
            or {}
        )
        model_calls += 1
        commit_round_usage(
            usage_tracker,
            round_index + 1,
            message.get("_usage"),
            ledger=ledger,
            on_event=on_event,
        )
        calls = [
            call
            for call in _as_dict_list(message.get("tool_calls"))
            if isinstance((call or {}).get("function") or {}, dict)
        ]
        if final_round:
            # 预算耗尽后工具已关闭; 模型仍返回调用时绝不执行(副作用不可回滚),
            # 只接受它同时给出的正文, 否则按最终回答缺失处理。
            calls = []
        if calls:
            if not requirements_emitted:
                emit_stage(requirement_stage or "已确认需求，开始检索与核验。", 0)
                requirements_emitted = True
            interim_stage = extract_interim_stage_text(message.get("content"))
            if interim_stage:
                # 工具轮次流出的阶段汇报立刻晋升为持久化阶段结论, 防止下一轮清空 stream_answer 时闪消失。
                emit_stage(interim_stage, round_index)
            if stream_sink is not None:
                stream_sink("")
        if not calls:
            if not final_round and steering_inbox.apply_to_conversation(
                conversation, round_no=round_index, budget=budget, on_event=on_event, emit_stage=emit_stage,
            ):
                force_final = False
                continue
            candidate_answer = ""
            candidate_value: dict[str, Any] = {}
            try:
                candidate_value = client.parse_json_content(str(message.get("content") or ""))
                candidate_answer = str(candidate_value.get("answer") or "").strip()
            except Exception:
                candidate_answer = str(message.get("content") or "").strip()
            nudge_text = visual_nudge_message(
                final_round=final_round, visual_nudges=visual_nudges, scrape_review=scrape_review,
                backfill=backfill, allowed_names=allowed_names, circuit_open=circuit_breaker.is_open("render_ui"),
                query=query, response_mode=str(intent.get("response_mode") or ""),
                candidate_value=candidate_value, ui_count=len(ui_documents),
                successful_tools=successful_tool_names, has_images=bool(images),
            )
            if nudge_text:
                conversation.append({"role": "assistant", "content": str(message.get("content") or "")[:2_000]})
                conversation.append({"role": "user", "content": nudge_text})
                visual_nudges += 1
                force_final = False
                if on_event:
                    on_event("info", "正在生成交互式可视化卡片…")
                continue
            review = review_completion(
                query=query,
                answer=candidate_answer,
                requires_tools=not backfill and (
                    str(intent.get("response_mode") or "") in {"lookup", "action"}
                    or bool(intent.get("status_query"))
                ),
                successful_tools=sorted(successful_tool_names),
                operations=operations,
                reviewer=service._completion_reviewer,
                lenient_no_evidence=bool(backfill),
            )
            if review.verdict == "accept" and "不可用" in review.reason:
                LOG.warning("agent completion reviewer unavailable; structural evidence check only run=%s", run_id)
            if review.verdict == "needs_tools":
                if not final_round and completion_corrections < 1:
                    conversation.append({"role": "assistant", "content": str(message.get("content") or "")[:2_000]})
                    conversation.append({"role": "user", "content": completion_correction(review)})
                    completion_corrections += 1
                    force_final = False
                    if on_event:
                        on_event("info", "完成校验未通过，继续调用工具核实…")
                    continue
                if final_round and successful_tool_names and completion_corrections < 1:
                    completion_corrections += 1
                    requires_tools_flag = not backfill and (
                        str(intent.get("response_mode") or "") in {"lookup", "action"}
                        or bool(intent.get("status_query"))
                    )
                    repaired_msg, recheck = attempt_final_wording_repair(
                        conversation=conversation,
                        draft_content=str(message.get("content") or ""),
                        review=review,
                        call_model=lambda: service._agent_llm_call(
                            conversation, None, stream_sink=stream_sink, deadline=answer_deadline(),
                            on_retry=on_model_retry,
                        ) or {},
                        parse_answer=lambda txt: parse_candidate_answer(client, txt),
                        recheck=partial(
                            review_completion,
                            query=query,
                            requires_tools=requires_tools_flag,
                            successful_tools=sorted(successful_tool_names),
                            operations=operations,
                            reviewer=service._completion_reviewer,
                        ),
                    )
                    if repaired_msg is not None:
                        message = repaired_msg
                        sync_ledger(completion={"verdict": "accept", "reason": recheck.reason})
                        break
                raise AgentAIError(AGENT_COMPLETION_UNVERIFIED, detail=review.reason)
            sync_ledger(completion={"verdict": "accept", "reason": review.reason})
            break
        # 思维链留痕: 本轮模型的思考摘要(reasoning_content)与工作文本
        # 落进活动日志(kind=think)。聊天面板与消息载荷会过滤 think,
        # 任务列表的「AI 过程」追踪视图是显式查看入口, 保留完整过程。
        if on_event:
            reasoning_text = str(message.get("reasoning_content") or "").strip()
            interim_text = _clean_text(message.get("content"), 200)
            think_text = _clean_text(
                " ".join(part for part in (reasoning_text[:500], interim_text) if part),
                640,
            )
            if think_text:
                on_event("think", f"第 {round_index + 1} 轮 · {think_text}")
        assistant_turn = {
            "role": "assistant",
            "content": _clean_text(message.get("content"), 400) or "",
            # DeepSeek rejects conversations where an assistant tool_calls
            # message is not followed by one tool message per call, so the
            # message may only carry the calls we are going to answer.
            "tool_calls": calls[:AGENT_MAX_TOOL_CALLS_PER_ROUND],
        }
        # Thinking models require their reasoning to be passed back on
        # the next request (DeepSeek: "The reasoning_content in the
        # thinking mode must be passed back to the API").
        reasoning = str(message.get("reasoning_content") or "").strip()
        if reasoning:
            assistant_turn["reasoning_content"] = reasoning[:6_000]
        conversation.append(assistant_turn)
        calls_before = len(executed_keys)
        specs: list[dict[str, Any]] = []
        for call in calls[:AGENT_MAX_TOOL_CALLS_PER_ROUND]:
            function = (call or {}).get("function") or {}
            name = str(function.get("name") or "")
            arguments, arguments_error = parse_tool_arguments(function.get("arguments"))
            arguments = arguments or {}
            cache_key = name + ":" + json.dumps(arguments, ensure_ascii=False, sort_keys=True)
            bound_mcp = bound_mcp_tools.get(name)
            tool_label = bound_mcp.label if bound_mcp is not None else AGENT_TOOL_LABELS.get(name, "核验检索请求")
            specs.append(
                {
                    "call_id": str(call.get("id") or ""),
                    "name": name,
                    "arguments": arguments,
                    "arguments_error": arguments_error,
                    "cache_key": cache_key,
                    "label": tool_label,
                }
            )
        if cancel_requested and cancel_requested():
            raise InterruptedError("agent research canceled")
        # 同一轮出现完全相同的调用时只执行一次: 模型偶发重复提交下载/取回
        # 请求会触发重复副作用, 缓存同一轮内尚未写入, 必须在这里去重。
        execution_specs, deduped = dedupe_tool_specs(specs)
        deduped_calls += deduped
        for spec in execution_specs:
            if on_event:
                arg = _tool_arg_summary(spec["arguments"])
                on_event("tool", f"第 {round_index + 1} 轮 · {spec['label']}{('：' + arg) if arg else '…'}")
        progress_before = (
            len(seen["bangumi"]) + len(seen["mikan"]) + len(seen["local"]) + len(web_seen)
        )

        def _run_spec(spec: dict[str, Any]) -> dict[str, Any]:
            started_at = time.monotonic()
            succeeded = False
            try:
                result = _run_spec_inner(spec)
                succeeded = result.get("ok") is not False
                return result
            except InterruptedError:
                raise
            except Exception as exc:
                return {"ok": False, "error": _safe_error(exc)}
            finally:
                with counts_lock:
                    metric = tool_metrics.setdefault(
                        str(spec.get("name") or ""),
                        {"calls": 0, "ok": 0, "errors": 0, "ms": 0.0},
                    )
                    metric["calls"] += 1
                    metric["ok" if succeeded else "errors"] += 1
                    metric["ms"] = round(metric["ms"] + (time.monotonic() - started_at) * 1000, 1)

        def _run_spec_inner(spec: dict[str, Any]) -> dict[str, Any]:
            if cancel_requested and cancel_requested():
                raise InterruptedError("agent research canceled")
            _check_source_execution()
            name = spec["name"]
            if name == "download_best_release" and trial_pending.is_set():
                return {"ok": False, "pending": True, "error": "本轮有待核实的 qB 任务，已停止继续试种，请先核对下载队列"}
            if spec.get("arguments_error"):
                # 参数解析失败时绝不能按 {} 执行工具; 把错误交还给模型
                # 让它修正参数, 避免误触发下载/删除等副作用。
                return {"ok": False, "error": spec["arguments_error"], "correction_hint": True}
            if name not in allowed_names:
                return {"ok": False, "error": "本轮检索范围不允许此工具", "correction_hint": True}
            raw_args = normalize_render_ui_arguments(spec["arguments"]) if name == "render_ui" else spec["arguments"]
            arguments, validation_error = validate_tool_arguments(tool_schemas.get(name) or {}, raw_args)
            if validation_error:
                # 必填/类型/枚举校验失败时直接回传模型修正, 避免进入副作用链。
                return {"ok": False, "error": validation_error, "correction_hint": True}
            scope_error = scope_denial(name, arguments, scope)
            if scope_error:
                return {"ok": False, "error": scope_error, "correction_hint": True}
            if spec["cache_key"] in tool_cache:
                return tool_cache[spec["cache_key"]]
            if spec["cache_key"] in failure_cache:
                return failure_cache[spec["cache_key"]]
            with counts_lock:
                breaker_open = circuit_breaker.is_open(name)
            if breaker_open:
                return {
                    "ok": False,
                    "error": f"工具 {name} 本轮已连续失败 {circuit_breaker.threshold} 次，暂不可用；请改用其他工具或基于已有证据作答",
                    "circuit_open": True,
                }
            if backfill and name == "quark_netdisk_fetch":
                try:
                    arguments = bind_backfill_fetch(arguments, scope, service.quark.list_netdisk_videos)
                except InterruptedError:
                    raise
                except Exception as exc:
                    return {"ok": False, "error": _safe_error(exc), "correction_hint": True}
            bound_mcp = bound_mcp_tools.get(name)
            tool_spec = bound_mcp.spec if bound_mcp is not None else service.tool_registry.spec(name)
            operation_record: dict[str, Any] | None = None
            if is_mutating_tool_call(tool_spec, arguments):
                assert tool_spec is not None
                operation_record = {
                    "tool": name,
                    "effect": tool_spec.effect,
                    "status": "started",
                    "call_id": spec.get("call_id") or "",
                    "arguments_sha256": hashlib.sha256(spec["cache_key"].encode("utf-8")).hexdigest()[:16],
                    "job_id": None,
                    "message": "",
                    "title": str(arguments.get("title") or arguments.get("name") or spec["label"]),
                }
                with counts_lock:
                    operations.append(operation_record)
                try:
                    sync_ledger()
                except Exception:
                    # checkpoint 瞬时失败只告警: 内存记录继续走状态机, run
                    # 收尾的 sync_ledger 会补写终态; 若收尾也失败, 恢复层
                    # 的 AGENT_INTERRUPTED 兜底(不盲目重放副作用)。
                    LOG.warning("agent operation ledger checkpoint failed tool=%s", name, exc_info=True)
            try:
                if bound_mcp is not None:
                    mcp_spec = bound_mcp.spec
                    # 派发点二次硬门禁(纵深防御): 无执行主体或未授予 agent.mcp
                    # 均 fail-closed 拦截, 与 _agent_exec_tool 对齐。
                    if service.runtime.identity is not None and principal is None:
                        LOG.warning("agent mcp tool denied without principal user=%s tool=%s", user_id, name)
                        result = {
                            "ok": False,
                            "error": "无法确立执行账户，已拒绝执行 MCP 工具",
                            "permission_required": mcp_spec.required_permission,
                        }
                    elif principal is not None and not AgentToolRegistry._allowed(
                        mcp_spec, principal.get("permissions"), bool(principal.get("is_admin"))
                    ):
                        result = {
                            "ok": False,
                            "error": f"权限不足：此操作需要 {mcp_spec.required_permission} 权限",
                            "permission_required": mcp_spec.required_permission,
                        }
                    elif principal is not None and service.runtime.identity is not None and mcp_spec.effect != "read":
                        # mutate 类 MCP 没有审批提案流, 与高危内置工具同样先过
                        # 自动风险审查(fail-closed), 不允许零审查直接产生副作用。
                        review = service._risk_review_tool_call(name, arguments, query)
                        if review["verdict"] != "allow":
                            LOG.warning(
                                "agent risk review blocked user=%s mcp_tool=%s verdict=%s reason=%s",
                                user_id,
                                name,
                                review["verdict"],
                                review["reason"],
                            )
                            result = {
                                "ok": False,
                                "error": f"自动审查拦截：{review['reason']}",
                                "risk_review": review,
                            }
                        else:
                            result = service.mcp.execute_bound_tool(bound_mcp, arguments)
                    else:
                        result = service.mcp.execute_bound_tool(bound_mcp, arguments)
                else:
                    result = service._agent_exec_tool(
                        name,
                        arguments,
                        seen,
                        user_id=user_id,
                        principal=principal,
                        query=query,
                        run_id=run_id,
                        thread_id=current_thread_id,
                        approvals=approvals,
                        seen_urls=web_seen,
                        **({"scrape_review": scrape_review} if scrape_review is not None else {}),
                    )
            except InterruptedError:
                raise
            except Exception as exc:
                result = {"ok": False, "error": _safe_error(exc)}
            with counts_lock:
                tool_calls[name] += 1
                executed_keys.add(spec["cache_key"])
            if cancel_requested and cancel_requested():
                raise InterruptedError("agent research canceled")
            _check_source_execution()
            retry_safe = tool_spec is not None and tool_spec.effect == "read"
            if not result.get("ok") and retry_safe and _transient_tool_error(result.get("error")):
                # 瞬时网络类失败仅对纯只读工具(effect == "read")重试一次;
                # 任何写/提交/审批工具绝不自动重试, 避免重复副作用。
                _source_retry_wait(1.5)
                if cancel_requested and cancel_requested():
                    raise InterruptedError("agent research canceled")
                _check_source_execution()
                if bound_mcp is not None:
                    result = service.mcp.execute_bound_tool(bound_mcp, arguments)
                else:
                    result = service._agent_exec_tool(
                        name,
                        arguments,
                        seen,
                        user_id=user_id,
                        principal=principal,
                        query=query,
                        run_id=run_id,
                        thread_id=current_thread_id,
                        approvals=approvals,
                        seen_urls=web_seen,
                        **({"scrape_review": scrape_review} if scrape_review is not None else {}),
                    )
                with counts_lock:
                    tool_calls[name] += 1
                    executed_keys.add(spec["cache_key"])
            if name == "download_best_release" and result.get("pending"):
                trial_pending.set()
            evidence.record(name, result)
            if name == "render_ui":
                with counts_lock:
                    ui_doc = result.get("ui")
                    if result.get("ok") and isinstance(ui_doc, dict):
                        ui_documents[:] = upsert_ui_document(ui_documents, ui_doc, max_docs=8)
                        if ledger is not None:
                            ledger["ui"] = list(ui_documents)
                    if ledger is not None:
                        ledger["ui_stream"] = {}
                sync_ledger()
            if (name in {"search_web", "read_web_page", "search_resources"} or bound_mcp is not None) and result.get("ok"):
                # 网络猎取白名单: 只有工具真实返回过的 URL 才允许成为提案。
                web_seen.update(_harvest_web_urls(result))
            if result.get("ok"):
                with counts_lock:
                    circuit_breaker.record_success(name)
                    successful_tool_names.add(name)
                    successful_execution_keys.add(spec["cache_key"])
                    if operation_record is not None:
                        operation_record.update({
                            "status": "pending_approval" if result.get("pending_approval") else "submitted",
                            "job_id": result.get("job_id"),
                            "message": str(result.get("message") or ""),
                            "title": str(result.get("title") or operation_record.get("title") or spec["label"]),
                        })
                tool_cache[spec["cache_key"]] = result
            else:
                if operation_record is not None:
                    operation_record.update({"status": "failed", "message": str(result.get("error") or "工具执行失败")})
                with counts_lock:
                    if name == "download_best_release" and (hashes := targets.trial_progress(result) - exhausted):
                        exhausted.update(hashes)
                    else:
                        circuit_breaker.record_failure(name, is_validation_error=bool(result.get("correction_hint")))
                    failure_cache[spec["cache_key"]] = result
            if operation_record is not None:
                try:
                    sync_ledger()
                except Exception:
                    LOG.warning("agent operation ledger persist failed tool=%s", name, exc_info=True)
            return result

        # 读写并发屏障: 连续的只读调用并行执行(降低多路搜索延迟),
        # 任何带副作用的调用按原始顺序串行执行, 防止并发写竞态。
        def _tool_effect(tool_name: str) -> str:
            bound_mcp = bound_mcp_tools.get(tool_name)
            if bound_mcp is not None:
                return bound_mcp.spec.effect
            spec_obj = service.tool_registry.spec(tool_name)
            return spec_obj.effect if spec_obj is not None else "mutate"

        executed: list[dict[str, Any]] = []
        for is_parallel, batch in partition_execution_batches(execution_specs, _tool_effect):
            if is_parallel:
                with pool_factory(max_workers=min(4, len(batch))) as pool:
                    futures = [pool.submit(copy_context().run, _run_spec, spec) for spec in batch]
                    executed.extend(future.result() for future in futures)
            else:
                for spec in batch:
                    executed.append(_run_spec(spec))
        if cancel_requested and cancel_requested():
            raise InterruptedError("agent research canceled")
        results_by_key = {
            spec["cache_key"]: result
            for spec, result in zip(execution_specs, executed, strict=True)
        }
        outcomes = [results_by_key[spec["cache_key"]] for spec in specs]
        for spec, result in zip(specs, outcomes, strict=True):
            if spec["name"] == "update_plan" and result.get("ok"):
                last_plan_signature, new_steps, plan_text = format_plan_stage(result.get("plan"), last_plan_signature)
                if new_steps is not None:
                    model_plan_steps = new_steps
                if plan_text:
                    emit_stage(plan_text, round_index)
            # 每个 tool_call 都必须有对应的 tool 消息(DeepSeek 协议要求),
            # 即使调用被去重也要回填同一结果。render_ui 返回精简确认,
            # 避免大 JSON 触发 _fit_tool_result 截断提示导致模型重复渲染卡片。
            reply_payload = (
                format_render_ui_tool_reply(result, ui_count=len(ui_documents))
                if spec["name"] == "render_ui"
                else result
            )
            reply = {
                "role": "tool",
                "tool_call_id": spec["call_id"],
                "content": _fit_tool_result(reply_payload),
            }
            conversation.append(reply)
            pending_tool_replies.append((spec["name"], reply))
        if progress:
            for spec in execution_specs:
                result = results_by_key[spec["cache_key"]]
                ok_flag = "已返回" if result.get("ok") is not False else "返回异常"
                progress("cloud", f"第 {round_index + 1} 轮 · {spec['label']}{ok_flag}，正在整理已获得的资料。")
        evidence_count = (
            len(seen["bangumi"]) + len(seen["mikan"]) + len(seen["local"]) + len(web_seen)
        )
        # 只有成功且未重复的执行才推动进度; 失败缓存不再反复燃烧轮次。
        progress_count = evidence_count + len(successful_execution_keys)
        stage_text = build_stage_outcome(
            labels=[spec["label"] for spec in execution_specs],
            new_items=max(0, evidence_count - progress_before),
            errors=sum(1 for result in executed if result.get("ok") is False),
            highlights=extract_round_highlights(execution_specs, executed, clean_text=_clean_text),
            continuing=True,
        )
        if stage_text:
            emit_stage(stage_text, round_index)
        if steering_inbox.apply_to_conversation(
            conversation, round_no=round_index, budget=budget, on_event=on_event, emit_stage=emit_stage,
        ):
            force_final = False
        stalled = budget.observe(progress_count + len(exhausted))
        if stalled and on_event:
            on_event("info", "连续检索没有带来新资料，正在收尾…")
        calls_after = len(executed_keys)
        correction_hint = any(bool(result.get("correction_hint")) for result in executed)
        if stalled:
            stop_reason = "no_progress"
        elif calls_after == calls_before:
            stop_reason = "correcting" if correction_hint else "cached"
        # 参数/范围校验失败没有真正执行工具, 但必须给模型下一轮修正
        # 机会; 只有连续无进展或重复缓存命中才立即收尾。
        force_final = (calls_after == calls_before and not correction_hint) or stalled
        sync_ledger(stop_reason=stop_reason)
    sync_ledger(stop_reason=stop_reason)
    LOG.info(
        "agent loop finished reason=%s rounds=%s model_calls=%s wall=%.1fs",
        stop_reason,
        budget.rounds,
        model_calls,
        time.monotonic() - budget.started_at,
    )
    content = str(message.get("content") or "").strip()[:12_000]
    if not content:
        # 思考型模型偶发把预算全花在推理上; 空正文先走一次契约修复,
        # 不直接把整轮判死(生产 glm-5.3-flash 实测)。
        conversation.append({"role": "assistant", "content": "（上一轮没有返回正文）"})
        conversation.append({"role": "user", "content": AGENT_EMPTY_ANSWER_REPAIR_PROMPT})
        repair_message = service._agent_llm_call(
            conversation, None, stream_sink=stream_sink,
            deadline=answer_deadline(),
        ) or {}
        content = str(repair_message.get("content") or "").strip()[:12_000]
        if content:
            LOG.info("agent empty final answer repaired")
    if not content:
        raise AgentAIError(AGENT_AI_INVALID_RESPONSE, detail="agent final answer is empty")
    value, attempted_json = parse_autonomous_final_output(client, content)
    if value is None:
        # 仅当模型尝试输出 JSON 但格式损坏时修复一次; 自然语言回复已直接被接受.
        conversation.append({"role": "assistant", "content": content[:2_000]})
        conversation.append(
            {
                "role": "user",
                "content": "你上一条 JSON 输出格式有误。请立即只输出修正后的纯 JSON（保持原结论）。"
                + AGENT_FINAL_JSON_INSTRUCTION,
            }
        )
        repair_message = service._agent_llm_call(
            conversation, None, stream_sink=stream_sink,
            deadline=answer_deadline(),
        ) or {}
        repair_content = str(repair_message.get("content") or "").strip()
        try:
            if not repair_content:
                raise ValueError("empty repair content")
            value = client.parse_json_content(repair_content)
            content = repair_content
        except Exception as exc:
            LOG.warning("agent final json unparseable after repair type=%s", type(exc).__name__)
            raise AgentAIError(AGENT_AI_INVALID_RESPONSE, detail="final json unparseable after repair") from exc
    raw_items = _as_dict_list(value.get("items"))[:AGENT_RECOMMENDATION_LIMIT]
    if (
        attempted_json
        and not raw_items
        and not ui_documents
        and re.search(r"(?:^|\n)\s*(?:\d+\.|-)\s*\*?", str(value.get("answer") or ""))
    ):
        # 契约重试: 模型显式输出 JSON 且把推荐写进了回答文本却让 items 留空(生产实测出现过),
        # 推荐因此没有可确认卡片。追问一次按契约输出; 证据核验仍然兜底。
        conversation.append({"role": "assistant", "content": content[:2_000]})
        conversation.append(
            {
                "role": "user",
                "content": "你在回答里列出了具体作品，但 items 是空的。请立即只输出 JSON（不要 markdown）：answer 保持不变，"
                "items 按契约列出你提到的每部作品；bangumi_subject_id/mikan_id 必须来自之前的工具结果，禁止编造；"
                "确实没有可推荐的才保持空数组。",
            }
        )
        retry_message = service._agent_llm_call(
            conversation, None, stream_sink=stream_sink,
            deadline=answer_deadline(),
        ) or {}
        retry_content = str(retry_message.get("content") or "").strip()
        if retry_content:
            retry_value = client.parse_json_content(retry_content)
            if _as_dict_list(retry_value.get("items")):
                value = retry_value
                raw_items = _as_dict_list(value.get("items"))[:AGENT_RECOMMENDATION_LIMIT]
    if isinstance(web_seen, SourceLedger):
        web_seen.subjects.update(seen["bangumi"])
    answer = str(value.get("answer") or "").strip()[:4_000]
    if not answer and not raw_items and not ui_documents:
        # 空回答且无结构化/可视化交付: 含调过 load_skill 等只读工具但未填 answer 的场景,
        # 给一次直接作答修复, 避免误报 AGENT_AI_INVALID_RESPONSE。
        conversation.append({"role": "assistant", "content": content[:2_000]})
        conversation.append(
            {
                "role": "user",
                "content": "你上一条回复的 answer 为空且没有 items。请直接满足用户的请求："
                "把完整回复写进 answer 字段（创意/主题类请求就在 answer 里交付），"
                "只输出修正后的 JSON，不要任何其他文字。",
            }
        )
        try:
            retry_message = service._agent_llm_call(
                conversation, None, stream_sink=stream_sink,
                deadline=answer_deadline(),
            ) or {}
            retry_content = str(retry_message.get("content") or "").strip()
            if retry_content:
                retry_value = client.parse_json_content(retry_content)
                answer = str(retry_value.get("answer") or "").strip()[:4_000]
                retry_items = _as_dict_list(retry_value.get("items"))[:AGENT_RECOMMENDATION_LIMIT]
                if answer:
                    value = retry_value
                    raw_items = retry_items
        except Exception as exc:
            LOG.info("agent empty-answer repair failed type=%s", type(exc).__name__)
    if not answer:
        raise AgentAIError(AGENT_AI_INVALID_RESPONSE, detail="agent answer is empty")
    items: list[dict[str, Any]] = []
    unverified = 0
    for raw in raw_items:
        item = evidence.resolve(raw)
        if item and not any(existing["key"] == item["key"] for existing in items):
            item["cover"] = service._cached_cover(item.get("cover"))
            targets.bind_card(item, query)
            items.append(item)
        elif not item:
            # 模型给了条目但 id 未能通过证据核验(编造或来源未关联)。
            unverified += 1
    # Match local availability from the current snapshot, not the model's flag.
    # 快照命中只证明「已订阅」; 可播放要按快照 playable 集与媒体库文件判定。
    # 先建索引并批量取文件, 避免 候选数 x 片库条目 x 每项一次 SQL 的 N+1。
    local_rows = service.runtime.research.catalog.snapshot().get("items") or []
    local_by_subject: dict[int, dict[str, Any]] = {}
    local_by_id: dict[int, dict[str, Any]] = {}
    for local in local_rows:
        if not isinstance(local, dict):
            continue
        local_id = positive_id(local.get("id"))
        subject_id = positive_id(_as_dict(_as_dict(local.get("bangumi_tv")).get("subject")).get("id"))
        if local_id:
            local_by_id[local_id] = local
        if subject_id:
            local_by_subject[subject_id] = local
    matched_local: list[tuple[dict[str, Any], dict[str, Any], int]] = []
    for item in items:
        subject_id = positive_id(item.get("bangumi_subject_id"))
        local_id = positive_id(item.get("local_bangumi_id"))
        local = local_by_subject.get(subject_id) if subject_id else None
        if local is None and local_id:
            local = local_by_id.get(local_id)
        if local is None:
            continue
        local_id = positive_id(local.get("id"))
        if local_id:
            matched_local.append((item, local, local_id))
    media_index = service._media_items_by_subject()
    media_rows = [
        row
        for subject_id in {
            positive_id(_as_dict(_as_dict(local.get("bangumi_tv")).get("subject")).get("id"))
            for _item, local, _local_id in matched_local
        }
        if subject_id
        for row in media_index.get(subject_id) or []
    ]
    files_by_item = service._files_for_media_items(media_rows) if media_rows else {}
    for item, local, local_id in matched_local:
        subject = _as_dict(_as_dict(local.get("bangumi_tv")).get("subject"))
        item["local_bangumi_id"] = local_id
        playable, play_note = service._local_playability(
            local,
            positive_id(subject.get("id")),
            media_index,
            files_by_item=files_by_item,
        )
        item["locally_available"] = playable > 0
        item["local_note"] = play_note
        item["sources"] = list(dict.fromkeys([*item["sources"], "local"]))
        item["_official_completed"] = local.get("official_completed")
    # 逐阶段记录筛除数量, 空结果时如实说明发生了什么, 而不是笼统的"没有"。
    stage_drops: list[str] = []

    def _filter_stage(stage: str, keep: Callable[[dict[str, Any]], bool]) -> None:
        nonlocal items
        dropped = sum(1 for item in items if not keep(item))
        if dropped:
            stage_drops.append(f"{stage}筛除 {dropped} 部")
        items = [item for item in items if keep(item)]

    # 新颖性护栏: 相似/口味型请求不得把种子本身、其同系列变体或片库已有作品再推一遍。
    # 前缀匹配(种子 >=2 字符)拦截《日常 ETV版》《日常 OAD》这类同系列变体;
    # 种子 subject id 拦截证据链中与种子同条目的返回项。
    if seed_titles:
        seed_prefixes = [prefix for prefix in (_normalized(seed) for seed in seed_titles) if prefix]
        seed_subject_ids = service._seed_subject_ids(evidence, seed_titles)
        _filter_stage(
            "种子/片库已有作品",
            lambda item: (
                not (
                    (item.get("bangumi_subject_id") and int(item["bangumi_subject_id"]) in seed_subject_ids)
                    or any(_normalized(item.get("title")).startswith(prefix) for prefix in seed_prefixes)
                )
            ),
        )
        if _SEED_RELATION_MARKERS.search(query) and not intent.get("local_only"):
            _filter_stage("片库已有作品", lambda item: not item.get("locally_available"))
    if intent.get("local_only"):
        _filter_stage("仅保留本地片库", lambda item: bool(item.get("locally_available")))
    for field, lower in (("year_from", True), ("year_to", False)):
        bound = intent.get(field)
        if not bound:
            continue
        bound_value = int(bound)

        def _year_ok(item: dict[str, Any], _bound: int = bound_value, _lower: bool = lower) -> bool:
            # 年份未知(证据已核验身份但缺年份数据)的候选不因年份区间被筛掉
            # ——「帮我下载」这类追问的意图可能从上下文带出年份条件, 硬筛会把
            # 讨论中的作品误杀; 区间只淘汰年份已知且越界的候选。与回退管线
            # 「无年份即保留」的既有语义一致。
            return _year_in_bounds(item.get("year"), _bound, lower=_lower)

        _filter_stage("年份区间", _year_ok)
    # Completion cannot be inferred from a release year alone. Requests with
    # this constraint use the established metadata pipeline instead.
    # Safety net: sticky constraints still apply to model-chosen items.
    min_rating = intent.get("min_rating")
    if isinstance(min_rating, (int, float)) and float(min_rating) > 0:
        _filter_stage(
            "评分下限",
            lambda item: (
                rating_number(item.get("rating_score")) is not None
                and float(item["rating_score"]) >= float(min_rating) - 0.05
            ),
        )
    if intent.get("exclude_local"):
        _filter_stage("本地已有排除", lambda item: not item.get("locally_available"))
    excluded = [_normalized(item) for item in intent.get("exclude") or [] if _normalized(item)]
    if excluded:
        _filter_stage(
            "排除清单",
            lambda item: (
                not any(
                    value in _normalized(item.get("title"))
                    or (len(value) >= 6 and _normalized(item.get("title")).startswith(value))
                    for value in excluded
                )
            ),
        )
    raw_fixes = _as_dict_list(value.get("fixes"))[:8]
    raw_resources = _as_dict_list(value.get("resources"))[:8]
    if not ui_documents and scrape_review is None and not backfill and (items or raw_fixes or raw_resources):
        ui_documents = synthesize_fallback_ui_documents(
            items=items, fixes=raw_fixes, resources=raw_resources, query=query,
        )
        if ledger is not None and ui_documents:
            ledger["ui"] = list(ui_documents)
    answer = reconcile_filtered_answer(
        answer=answer,
        raw_items=raw_items,
        items=items,
        unverified=unverified,
        stage_drops=stage_drops,
        has_ui=bool(ui_documents),
    )
    for item in items:
        item.pop("_official_completed", None)
    if ledger is not None:
        ledger["ui_stream"] = {}
    if scrape_review is None and not backfill and answer and (value.get("memory") or value.get("user_memory")):
        if cancel_requested and cancel_requested():
            raise InterruptedError("agent canceled before memory save")
        service._accept_notes(value, pending_memories, user_id=user_id, thread_id=current_thread_id)
    return {
        "query": query,
        "intent": intent,
        "items": items,
        "fixes": raw_fixes,
        "resources": raw_resources,
        "approvals": approvals[:8],
        "operations": operations[:8],
        "ui": list(ui_documents)[:8],
        "execution": dict(ledger) if ledger is not None else {},
        "jobs": [{"job_id": str(operation.get("job_id") or ""), "title": str(operation.get("title") or "")}
                 for operation in operations if operation.get("job_id")][:8],
        "series_request": False,
        "steps": model_plan_steps,
        "stages": stages,
        "retrieval_stats": {
            "query_terms": len(intent.get("search_terms") or []),
            "cloud_candidates": len(seen["bangumi"]) + len(seen["mikan"]),
            "local_matches": len(seen["local"]),
            "recommended": len(items),
            "tool_calls": dict(tool_calls),
            "tool_metrics": {name: dict(metric) for name, metric in tool_metrics.items()},
            "autonomous": True,
            "rounds": budget.rounds,
            "model_calls": model_calls,
            "deduped_tool_calls": deduped_calls,
            "stop_reason": stop_reason,
            "wall_seconds": round(time.monotonic() - budget.started_at, 2),
        },
        "generated_at": time.time(),
        # 兜底文案必须与实际发生的事一致: 零检索的空回答不该谎称「没找到作品」。
        "answer": answer,
    }
