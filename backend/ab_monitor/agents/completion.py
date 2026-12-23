"""Completion evidence checks for the autonomous agent harness.

The model owns tool selection and wording; this module only prevents a run
from being reported as successful when its answer claims an action that no
successful tool call or persisted background operation can support.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

CompletionReviewer = Callable[[str], Mapping[str, Any]]

_COMPLETION_CLAIM_CUE_RE = re.compile(
    r"(?:已帮|已经|刷好|扫好|扫完|完成|提交|启动|触发|删除|移除|取消|暂停|恢复|重试|"
    r"修改|更改|改好|保存|设置|更新|创建|生成了|禁用|启用|重置|下载|追番|订阅|翻译|"
    r"稍后|之后会|等下|待会|会自动|后台继续|替你|帮你|安排好了|已为你|"
    # 生产 MCP 门禁实测漏项: 「已执行。」「好的,删掉了」等口语化完成声称
    # 曾绕过 cue 命中, 导致自主模式下无证据的完成声称跳过语义复核。
    r"已执行|删掉|搞定|清空|卸载|办妥|处理完|已完成|已安排|已开启|已关闭|已重启|"
    r"\b(?:deleted|removed|canceled|cancelled|updated|saved|submitted|started|triggered|scheduled|executed|will\s+automatically)\b)",
    re.I,
)


def needs_semantic_completion_review(
    *,
    answer: str,
    requires_tools: bool,
    operations: list[dict[str, Any]],
    fail_closed: bool = False,
) -> bool:
    """Return True when the secondary LLM completion judge should inspect this turn.

    Skips the redundant extra LLM round-trip on pure chat, Q&A, explanations,
    or read-only replies that contain zero side-effect/action or future-promise
    cues, while ALWAYS running whenever mutations, action-mode, fail_closed,
    or action/promise wording are present.
    """
    if fail_closed or requires_tools or operations:
        return True
    return bool(_COMPLETION_CLAIM_CUE_RE.search(str(answer or "")))


@dataclass(frozen=True, slots=True)
class CompletionReview:
    verdict: str
    claims_action: bool = False
    promises_future_action: bool = False
    reason: str = ""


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


def completion_review_prompt() -> dict[str, str]:
    return {
        "role": "system",
        "content": (
            "你是 AniPlayer agent 的完成校验器。对照「成功工具」与「操作证据」判断 answer 是否存在虚假声称，"
            "只输出 JSON："
            '{"claims_action":true或false,"promises_future_action":true或false,"reason":"简短理由"}。\n'
            "严格区分以下边界（严禁误判）：\n"
            "1. claims_action=true 仅当 answer 声称【本轮已经执行/触发/完成了副作用写操作】"
            "（如刷新/扫描片库、开始下载、翻译字幕、删除/取消任务、修改设置、创建邀请码），且「操作证据」中无对应记录。\n"
            "2. 以下一律为 claims_action=false：\n"
            "   - 汇报只读查询/检索工具的结果（如核对片库、查看 qB 下载实况、放送表、联网搜索、render_ui 生成可视化卡片）；\n"
            "   - 转述工具观察到的既有状态（如「qB 里第 6 集已下载完成」「片库已有 8 集可播」）；\n"
            "   - 普通解释、番剧推荐、创意交付，或如实说明操作失败/暂未执行。\n"
            "3. promises_future_action=true 仅当 answer 承诺【Agent 自己之后会自动执行未创建的后台任务】"
            "（如「稍后扫描完我会自动帮你翻译并通知你」「等下我会自动帮你重新下载」）。\n"
            "4. 以下一律为 promises_future_action=false：\n"
            "   - 条件式征询（如「想看哪部告诉我再帮你下」「需要的话我可以帮你触发扫描」「你说一声我再动手」）；\n"
            "   - 说明既有订阅或系统的常规工作机制（如「已有订阅在官方恢复放送/出新集后会自动抓取续上」「扫描任务跑完后条目会自动刷新」）。"
        ),
    }


def review_completion(
    *,
    query: str,
    answer: str,
    requires_tools: bool,
    successful_tools: list[str],
    operations: list[dict[str, Any]],
    reviewer: CompletionReviewer | None = None,
    fail_closed: bool = False,
    lenient_no_evidence: bool = False,
) -> CompletionReview:
    """Accept only answers whose action claims have execution evidence.

    lenient_no_evidence: 后台自动化流(backfill 等脚本化收尾)保持既有宽松口径,
    不因「线索+零成功证据+校验器不可用」的新 fail-closed 规则中断批处理。
    """
    evidence_operations = [
        operation for operation in operations
        if str(operation.get("status") or "") in {"submitted", "pending_approval", "succeeded"}
    ]
    if evidence_operations:
        if reviewer is None:
            return CompletionReview("accept", reason="已有成功操作/后台任务证据")
        payload = {
            "用户请求": str(query or "")[:1_000],
            "answer": str(answer or "")[:4_000],
            "成功工具": successful_tools[:32],
            "操作证据": evidence_operations[:16],
            "说明": (
                "本轮已有上述操作证据，请核对 answer 是否声称了证据之外的其他操作，"
                "或承诺了未创建的后续自动任务；仅如实汇报已有操作证据时两项均为 false"
            ),
        }
        try:
            value = reviewer(json.dumps(payload, ensure_ascii=False))
        except Exception:
            return CompletionReview("accept", reason="已有成功操作/后台任务证据（语义校验器不可用）")
        claims_action = _strict_bool(value.get("claims_action"))
        promises_future_action = _strict_bool(value.get("promises_future_action"))
        if claims_action or promises_future_action:
            return CompletionReview(
                "needs_tools",
                claims_action=claims_action,
                promises_future_action=promises_future_action,
                reason=str(value.get("reason") or "回答包含超出操作证据的声明或未创建的后续承诺"),
            )
        return CompletionReview("accept", reason="已有成功操作/后台任务证据")
    if requires_tools and not successful_tools:
        # 有 failed 终态记录时零成功不等于谎报: 模型如实承认失败(claims_action
        # 且 promises_future 均否)是合法回答, 交语义复核放行; 谎报成功的回答
        # 仍被 claims_action 拦截。审查器不可用时维持 needs_tools(fail-closed)。
        failed_operations = [
            operation for operation in operations
            if str(operation.get("status") or "") == "failed"
        ]
        if failed_operations and reviewer is not None:
            payload = {
                "用户请求": str(query or "")[:1_000],
                "answer": str(answer or "")[:4_000],
                "成功工具": [],
                "操作证据": failed_operations[:16],
                "说明": "本轮工具调用存在失败记录，请判断回答是否如实承认失败且未声称完成或承诺后续动作",
            }
            try:
                value = reviewer(json.dumps(payload, ensure_ascii=False))
                claims_action = _strict_bool(value.get("claims_action"))
                promises_future_action = _strict_bool(value.get("promises_future_action"))
            except Exception:
                return CompletionReview("needs_tools", reason="需要工具执行，但本轮没有成功工具调用")
            if not claims_action and not promises_future_action:
                return CompletionReview(
                    "accept",
                    claims_action=claims_action,
                    promises_future_action=promises_future_action,
                    reason="如实汇报失败，无虚构完成或后续承诺",
                )
        return CompletionReview("needs_tools", reason="需要工具执行，但本轮没有成功工具调用")
    # 审查器不可用时的确定性兜底: 回答含完成/承诺线索且本轮零成功工具证据
    # ——宣称完成却没有执行证据, 不可核实即拦(MCP 门禁实测「已执行」在
    # requires_tools=False 的自主模式下绿灯完成); 有成功工具证据时维持
    # 原 fail-open(模型有真实证据支撑其表述, 残余风险与既有口径一致)。
    has_claim_cue = bool(_COMPLETION_CLAIM_CUE_RE.search(str(answer or "")))
    needs_review = needs_semantic_completion_review(
        answer=answer,
        requires_tools=requires_tools,
        operations=operations,
        fail_closed=fail_closed,
    )
    if reviewer is None:
        if has_claim_cue and not successful_tools and not lenient_no_evidence:
            return CompletionReview(
                "needs_tools",
                reason="回答含完成声称但无执行证据，且语义校验器不可用",
            )
        return CompletionReview("accept", reason="未配置语义校验器")
    if not needs_review:
        return CompletionReview("accept", reason="无副作用操作声明（免额外复核）")
    payload = {
        "用户请求": str(query or "")[:1_000],
        "answer": str(answer or "")[:4_000],
        "成功工具": successful_tools[:32],
        "操作证据": evidence_operations[:16],
    }
    try:
        value = reviewer(json.dumps(payload, ensure_ascii=False))
    except Exception:
        if has_claim_cue and not successful_tools and not lenient_no_evidence:
            return CompletionReview(
                "needs_tools",
                reason="回答含完成声称但无执行证据，且语义校验器不可用",
            )
        return CompletionReview("accept", reason="语义校验器不可用")
    claims_action = _strict_bool(value.get("claims_action"))
    promises_future_action = _strict_bool(value.get("promises_future_action"))
    if claims_action or promises_future_action:
        return CompletionReview(
            "needs_tools",
            claims_action=claims_action,
            promises_future_action=promises_future_action,
            reason=str(value.get("reason") or "回答包含无执行证据的操作声明"),
        )
    return CompletionReview("accept", reason=str(value.get("reason") or "无操作声明"))


def completion_correction(review: CompletionReview, *, wording_only: bool = False) -> str:
    reason = review.reason or "回答声称执行或安排了操作，但没有对应工具/任务证据"
    if wording_only:
        return (
            f"完成校验未通过：{reason}。"
            "注意：你刚才的草稿并未发送给用户，用户看不到它。"
            "请仅基于本轮已执行工具获得的真实结果，直接输出完整、独立的最终回复（自然中文/Markdown 或结构化 JSON 均可，不要调用工具），"
            "不要声称执行了未发生的写操作，也不要承诺会自动执行未创建的后台任务；"
            "禁止写「更正一下」「补充说明」等假设用户看过草稿的措辞。"
        )
    return (
        f"完成校验未通过：{reason}。"
        "注意：你刚才的草稿并未发送给用户，用户看不到它。"
        "请立即调用合适工具实际完成，或基于已有工具结果重写完整、独立的最终回复；"
        "不要声称已完成、已触发或已安排未发生的操作，不要承诺未创建的自动后台任务，"
        "也不要写「更正一下」等假设用户看过草稿的措辞。"
    )


def parse_candidate_answer(client: Any, content: str) -> str:
    """Extract the user-visible ``answer`` string from raw JSON or plain text."""
    try:
        parsed = client.parse_json_content(str(content or ""))
        if isinstance(parsed, Mapping):
            return str(parsed.get("answer") or "").strip()
    except Exception:
        pass
    return str(content or "").strip()


def attempt_final_wording_repair(
    *,
    conversation: list[dict[str, Any]],
    draft_content: str,
    review: CompletionReview,
    call_model: Callable[[], dict[str, Any]],
    parse_answer: Callable[[str], str],
    recheck: Callable[..., CompletionReview],
) -> tuple[dict[str, Any] | None, CompletionReview]:
    """Run one tool-less wording-only repair when a budget-exhausted read run fails review."""
    conversation.append({"role": "assistant", "content": draft_content[:2_000]})
    conversation.append({"role": "user", "content": completion_correction(review, wording_only=True)})
    repaired_msg = call_model() or {}
    repaired_text = str(repaired_msg.get("content") or "").strip()
    if not repaired_text:
        return None, review
    repaired_answer = parse_answer(repaired_text)
    verdict = recheck(answer=repaired_answer)
    if verdict.verdict == "accept":
        return repaired_msg, verdict
    return None, verdict
