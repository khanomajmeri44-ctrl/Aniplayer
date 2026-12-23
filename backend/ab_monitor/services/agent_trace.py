"""Agent 任务追踪视图: 任务列表点开 Agent 下载/找番任务时还原思维链与检索过程。

数据链路: 任务行(payload.run_id) → agent run(result.log/steps/intent/retrieval_stats)
→ 提案缓存(source_audit)。普通聊天面板会过滤 think 类事件, 本视图是用户对自己
run 的显式查看入口, 因此保留全部事件并按追踪文本口径脱敏。
"""

from __future__ import annotations

from typing import Any

from ..jobs.contracts import now_iso

_TRACE_LOG_LIMIT = 240


def resolve_trace_run_id(job: Any, cache: Any) -> str:
    """从任务 payload 解析关联的 agent run id。

    agent_search 直接携带 run_id; agent_download 由确认期写入 run_id, 对
    早期任务(无该字段)回退经提案缓存查 run_id——提案过期 7 天后回退失效,
    此时如实返回空串, 视图只展示任务自身信息。
    """
    payload = job.get("payload") if isinstance(job.get("payload"), dict) else {}
    run_id = str(payload.get("run_id") or "")
    if run_id:
        return run_id
    proposal_id = str(payload.get("proposal_id") or "")
    if not proposal_id or cache is None:
        return ""
    try:
        proposal = cache.get("agent_proposal", proposal_id, 7 * 24 * 60 * 60)
    except Exception:
        return ""
    if isinstance(proposal, dict):
        return str(proposal.get("run_id") or "")
    return ""


def _public_log(result: dict[str, Any], redact: Any) -> list[dict[str, str]]:
    """完整活动日志(含 think 思维链事件), 逐条按追踪口径脱敏截断。"""
    entries: list[dict[str, str]] = []
    for entry in result.get("log") or []:
        if not isinstance(entry, dict):
            continue
        entries.append(
            {
                "kind": str(entry.get("kind") or "info")[:20],
                "text": str(redact(entry.get("text"), 400) or ""),
            }
        )
    return entries[-_TRACE_LOG_LIMIT:]


def build_agent_job_trace(
    job: dict[str, Any],
    *,
    repository: Any,
    cache: Any,
    viewer_id: str,
    viewer_is_admin: bool,
    redact: Any,
) -> dict[str, Any]:
    """组装一个 agent 类任务的追踪视图(任务自身 + 关联 run 全过程)。

    ``redact`` 是宿主提供的追踪文本脱敏函数(服务端本地路径/内网地址/密钥)。
    访问控制: 任务属主本人或管理员; 越权抛 ValueError 由路由转 404,
    不泄露任务是否存在的信息。
    """
    owner_id = str(job.get("owner_id") or "")
    if not viewer_is_admin and owner_id != str(viewer_id or ""):
        raise ValueError("任务不存在或无权查看")
    job_view = {
        "id": str(job.get("id") or ""),
        "type": str(job.get("type") or ""),
        "status": str(job.get("status") or ""),
        "title": str(redact(job.get("title"), 200) or ""),
        "message": str(redact(job.get("message"), 400) or ""),
        "error": str(redact(job.get("error"), 600) or ""),
        "percent": max(0, min(100, int(job.get("percent") or 0))),
        "created_at": job.get("created_at"),
        "completed_at": job.get("completed_at"),
    }
    run_id = resolve_trace_run_id(job, cache)
    run_view: dict[str, Any] | None = None
    if run_id and repository is not None:
        run = repository.get_agent_run(run_id)
        # payload 由服务端写入, 这里仍复核属主: 防御早期数据或缓存提案
        # 把 run 指到别人名下的历史脏数据。
        if isinstance(run, dict) and (viewer_is_admin or str(run.get("owner_id") or "") == owner_id):
            raw_result = run.get("result")
            result = raw_result if isinstance(raw_result, dict) else {}
            raw_stats = result.get("retrieval_stats")
            stats = raw_stats if isinstance(raw_stats, dict) else {}
            raw_tool_calls = stats.get("tool_calls")
            tool_calls = raw_tool_calls if isinstance(raw_tool_calls, dict) else {}
            run_view = {
                "run_id": str(run.get("id") or run_id),
                "thread_id": str(run.get("thread_id") or ""),
                "status": str(run.get("status") or ""),
                "mode": str(run.get("mode") or ""),
                "query": str(redact(run.get("query"), 800) or ""),
                "answer": str(redact(result.get("answer"), 4_000) or ""),
                "stream_answer": str(redact(result.get("stream_answer"), 4_000) or ""),
                "error": str(redact(run.get("error"), 600) or ""),
                "intent": result.get("intent") if isinstance(result.get("intent"), dict) else {},                "retrieval_stats": {
                    "query_terms": stats.get("query_terms"),
                    "cloud_candidates": stats.get("cloud_candidates"),
                    "local_matches": stats.get("local_matches"),
                    "recommended": stats.get("recommended"),
                    "tool_calls": {str(key): value for key, value in tool_calls.items()},
                },
                "steps": [
                    {
                        "id": str(step.get("id") or ""),
                        "title": str(redact(step.get("title"), 120) or ""),
                        "detail": str(redact(step.get("detail"), 400) or ""),
                        "status": str(step.get("status") or ""),
                    }
                    for step in result.get("steps") or []
                    if isinstance(step, dict)
                ][:12],
                "log": _public_log(result, redact),
                "generated_at": result.get("generated_at"),
            }
    proposal_view: dict[str, Any] | None = None
    raw_payload = job.get("payload")
    payload = raw_payload if isinstance(raw_payload, dict) else {}
    proposal_id = str(payload.get("proposal_id") or "")
    if proposal_id and cache is not None:
        try:
            proposal = cache.get("agent_proposal", proposal_id, 7 * 24 * 60 * 60)
        except Exception:
            proposal = None
        if isinstance(proposal, dict):
            proposal_view = {
                "title": str(redact(proposal.get("title"), 240) or ""),
                "state": str(proposal.get("state") or ""),
                "source_audit": [
                    {
                        "source": str(row.get("source") or ""),
                        "status": str(row.get("status") or ""),
                        "candidates": row.get("candidates"),
                        "detail": str(redact(row.get("detail"), 300) or ""),
                    }
                    for row in proposal.get("source_audit") or []
                    if isinstance(row, dict)
                ][:12],
            }
    return {
        "job": job_view,
        "run": run_view,
        "proposal": proposal_view,
        "generated_at": now_iso(),
    }
