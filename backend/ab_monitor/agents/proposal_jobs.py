"""Construct and authorize proposals and own the download job lease lifecycle."""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
import urllib.parse
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..capabilities.agent import AgentRuntime
from ..capabilities.external import EXTERNAL_EXECUTION_COMMIT
from ..jobs import DedupePolicy, JobActor, JobSubmission
from ..jobs.contracts import now_iso
from ..jobs.execution import ExecutionCanceled, ExecutionLost
from ..rules.download_paths import series_save_directory
from ..rules.resources import require_resource_episode, resource_episode
from . import download_target as targets
from .actions import AgentActionContext
from .builtin_tools import _torrent_info_hash, collect_download_issues
from .execution_scope import (
    _SOURCE_CHECK,
    _SOURCE_EXECUTION,
    FetchPage,
    _check_source_execution,
    _source_commit,
    _source_retry_wait,
)
from .limits import AGENT_EXTERNAL_FOLLOW_RETRY_SECONDS, AGENT_PROPOSAL_TTL_SECONDS, PUBLIC_TORRENT_MAX_BYTES
from .presentation import _as_dict, _as_dict_list, _clean_text, _safe_error
from .tool_results import _transient_tool_error

if TYPE_CHECKING:
    from ..services.agent import AgentService

LOG = logging.getLogger("ab_monitor.agent")


# 提案类型 -> 执行该提案所需的业务权限 (VULN-036): 与对应工具的
# required_permission 保持一致, 订阅类走 subscription.create, 换源/重下走
# download.retry。未列出的类型不追加业务权限 (执行层仍会校验)。
PROPOSAL_BUSINESS_PERMISSIONS = {
    "mikan_auto_subscribe": "subscription.create",
    "external_qb_download": "subscription.create",
    "agent_source_discovery": "subscription.create",
    "agent_retry_download": "download.retry",
    "quark_file_operation": "quark.manage",
    "download_delete": "download.replace",
}
def prepare_proposals(service: AgentService, result: dict[str, Any], *, run_id: str, owner_id: str) -> None:
    for item in result.get("items") or []:
        if not isinstance(item, dict):
            continue
        if item.get("downloading") or item.pop("_ambiguous_scope", False):
            # 已在下载队列(标注与 list_active_downloads 同源), 再生成
            # 下载提案只会造成重复任务; 卡片保留但不再给确认按钮。
            continue
        external_sources = [
            source
            for source in item.pop("_external_sources", [])
            if isinstance(source, dict) and source.get("kind") in {"magnet", "torrent"}
        ]
        selected_external = service._select_source(
            external_sources,
            [
                value
                for value in (
                    _clean_text(item.get("title"), 240),
                    _clean_text(item.get("original_title"), 240),
                )
                if value
            ],
        )
        proposal: dict[str, Any] | None = None
        scope = item.pop("_target_scope", {})
        if not item.get("locally_available") and item.get("mikan_id") and not (scope.get("whole") or scope.get("episode")):
            proposal = {
                "type": "mikan_auto_subscribe",
                "mikan_id": int(item["mikan_id"]),
                "label": "下载",
                "source_label": "Mikan · Agent 自动选源",
            }
        elif not item.get("locally_available") and selected_external:
            proposal = {
                "type": "external_qb_download",
                "source": selected_external,
                "label": "下载",
                "source_label": "用户指定页面 · Agent 自动选源",
                "original_title": _clean_text(item.get("original_title"), 240),
                "bangumi_subject_id": item.get("bangumi_subject_id"),
            }
        elif not item.get("locally_available") and item.get("title"):
            proposal = {
                "type": "agent_source_discovery",
                "label": "下载",
                "source_label": "按已配置资源站查找并核验下载源",
                "original_title": _clean_text(item.get("original_title"), 240),
                "bangumi_subject_id": item.get("bangumi_subject_id"),
            }
        if not proposal:
            continue
        proposal_id = secrets.token_urlsafe(24)
        stored = {
            **proposal,
            "id": proposal_id,
            "owner_id": owner_id,
            "run_id": run_id,
            "candidate_key": str(item.get("key") or ""),
            "title": _clean_text(item.get("title"), 240),
            "target_scope": scope,
            "target_season": item.pop("_target_season", None),
            "state": "ready",
            "created_at": time.time(),
        }
        _source_commit(partial(service.runtime.cache.set, "agent_proposal", proposal_id, stored))
        item["action"] = {
            "id": proposal_id,
            "type": proposal["type"],
            "label": proposal["label"],
            "source_label": proposal["source_label"],
            "state": "ready",
        }


def prepare_fix_proposals(runtime: AgentRuntime, result: dict[str, Any], *, run_id: str, owner_id: str) -> int:
    """Validate model-suggested download fixes against the live snapshot.

        模型只能引用 list_download_issues 给过的 bangumi_id+episode; 条目必须
        在当前快照里仍然存在, 且处于服务端判定可修复的状态(missing 且
        can_retry_download)。retry 来源字段直接取自快照, 与详情页「刷新下载」
        按钮同源; 模型编造的条目在这里被静默丢弃。
        """
    raw_fixes = _as_dict_list(result.get("fixes"))[:16]
    result["fixes"] = []
    if not raw_fixes:
        return 0
    items = runtime.research.catalog.snapshot().get("items") or []
    issue_keys: set[tuple[int, int | float]] = set()
    status_index: dict[tuple[int, int | float], dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            bangumi_id = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if not bangumi_id:
            continue
        for status in item.get("episode_statuses") or []:
            if not isinstance(status, dict):
                continue
            try:
                key = (bangumi_id, require_resource_episode(status.get("episode")))
            except (TypeError, ValueError):
                continue
            status_index.setdefault(key, status)
    for row in collect_download_issues(items):
        issue_keys.add((int(row.get("bangumi_id") or 0), require_resource_episode(row.get("episode"))))
    prepared = 0
    for fix in raw_fixes:
        try:
            key = (int(fix.get("bangumi_id") or 0), require_resource_episode(fix.get("episode")))
        except (TypeError, ValueError):
            continue
        if key == (0, 0) or key not in issue_keys:
            continue
        status = status_index.get(key) or {}
        if not status.get("can_retry_download"):
            continue
        proposal_id = secrets.token_urlsafe(24)
        stored = {
            "type": "agent_retry_download",
            "id": proposal_id,
            "owner_id": owner_id,
            "run_id": run_id,
            "candidate_key": f"download-fix:{key[0]}:{key[1]}",
            "title": _clean_text(fix.get("title"), 240),
            "bangumi_id": key[0],
            "episode": key[1],
            "retry_torrent_id": status.get("retry_torrent_id"),
            "retry_source_url": status.get("retry_source_url"),
            "retry_source_hash": status.get("retry_source_hash"),
            "label": "修复下载",
            "source_label": "缺集补源 · 与详情页「刷新下载」同一服务端校验",
            "state": "ready",
            "created_at": time.time(),
        }
        _source_commit(partial(runtime.cache.set, "agent_proposal", proposal_id, stored))
        fix["bangumi_id"] = key[0]
        fix["episode"] = key[1]
        fix["title"] = _clean_text(fix.get("title"), 240)
        fix["reason"] = _clean_text(fix.get("reason"), 300)
        fix["action"] = {
            "id": proposal_id,
            "type": "agent_retry_download",
            "label": "修复下载",
            "source_label": stored["source_label"],
            "state": "ready",
        }
        result["fixes"].append(fix)
        prepared += 1
    return prepared


def prepare_resource_proposals(
    service: AgentService,
    result: dict[str, Any],
    *,
    run_id: str,
    owner_id: str,
    allowed_urls: set[str],
) -> int:
    """Validate web-harvested download sources and turn them into proposals.

        只有本轮 web 工具真实返回过的 magnet/torrent 才会成为提案; 确认后走
        既有 external 下载任务(提交 qB + 30 分钟持续追踪, 源失效自动再找)。
        模型编造的 URL 因不在白名单而被静默丢弃; read_web_page 提取的磁力
        只受宽松正则约束(btih 4-64 字符), 这里必须再过 _valid_magnet
        (40 位十六进制/32 位 base32), 否则提案确认后会被执行端静默跳过,
        用户只看到「没有需要新增的资源」的矛盾结论。
        """
    raw = _as_dict_list(result.get("resources"))[:8]
    result["resources"] = []
    prepared = 0
    for row in raw:
        url = str(row.get("url") or "").strip()
        if not url or url not in allowed_urls:
            continue
        lowered = url.lower()
        if lowered.startswith("magnet:?"):
            if not service._valid_magnet(url):
                continue
            kind = "magnet"
        elif ".torrent" in lowered:
            kind = "torrent"
        else:
            continue
        try:
            bangumi_id = int(row.get("bangumi_id") or 0) or None
        except (TypeError, ValueError):
            bangumi_id = None
        try:
            episode = resource_episode(row.get("episode"))
        except (TypeError, ValueError):
            episode = None
        proposal_id = secrets.token_urlsafe(24)
        title = _clean_text(row.get("title"), 240) or "网络找到的资源"
        stored = {
            "type": "external_qb_download",
            "id": proposal_id,
            "owner_id": owner_id,
            "run_id": run_id,
            "candidate_key": f"web-resource:{hashlib.sha256(url.lower().encode()).hexdigest()[:20]}",
            "title": title,
            "original_title": _clean_text(row.get("original_title"), 240),
            "bangumi_subject_id": bangumi_id,
            "source": {"kind": kind, "url": url},
            "label": "下载",
            "source_label": "Agent 网络猎取 · 确认后提交下载",
            "state": "ready",
            "created_at": time.time(),
        }
        _source_commit(partial(service.runtime.cache.set, "agent_proposal", proposal_id, stored))
        result["resources"].append(
            {
                "title": title,
                "url": url,
                "kind": kind,
                "bangumi_id": bangumi_id,
                "episode": episode,
                "reason": _clean_text(row.get("reason"), 300),
                "action": {
                    "id": proposal_id,
                    "type": "external_qb_download",
                    "label": "下载",
                    "source_label": stored["source_label"],
                    "state": "ready",
                },
            }
        )
        prepared += 1
    return prepared


def confirm_action(service: AgentService, user: dict[str, Any], run_id: str, proposal_id: str) -> dict[str, Any]:
    owner_id = str(user.get("id") or "")
    run = service.repository.get_agent_run(run_id, owner_id)
    if not run or run.get("status") != "completed":
        raise ValueError("Agent 推荐已失效，请重新发起找番对话")
    proposal = service.runtime.cache.get(
        "agent_proposal",
        proposal_id,
        AGENT_PROPOSAL_TTL_SECONDS,
    )
    if not isinstance(proposal, dict):
        raise ValueError("追番提案已过期，请让 Agent 重新检索")
    if proposal.get("owner_id") != owner_id or proposal.get("run_id") != run_id:
        raise ValueError("追番提案与当前账户不匹配")
    # 业务权限按提案类型映射 (VULN-036): 与对应工具自身的门禁保持一致。
    required_permission = PROPOSAL_BUSINESS_PERMISSIONS.get(str(proposal.get("type") or ""))
    auth = service.runtime.identity
    if required_permission and auth is not None and not auth.has_permission(user, required_permission):
        raise ValueError("权限不足，请联系管理员升级权限")
    if proposal.get("state") in {"queued", "completed"}:
        return {
            "ok": True,
            "existing": True,
            "action": service._public_proposal(proposal),
            "job": proposal.get("job"),
        }
    lease_key = f"agent-proposal:{proposal_id}"
    lease_owner = f"agent-confirm:{owner_id}:{secrets.token_hex(4)}"
    if not service.repository.acquire_lease(lease_key, lease_owner, 60):
        raise ValueError("该追番操作正在提交，请勿重复点击")
    try:
        current = service.runtime.cache.get(
            "agent_proposal",
            proposal_id,
            AGENT_PROPOSAL_TTL_SECONDS,
        )
        if isinstance(current, dict) and current.get("state") in {"queued", "completed"}:
            return {
                "ok": True,
                "existing": True,
                "action": service._public_proposal(current),
                "job": current.get("job"),
            }
        queued = service.action_registry.confirm(
            AgentActionContext(
                runtime=service.runtime,
                repository=service.repository,
                proposal=proposal,
                user=user,
                queue_external_download=service._enqueue_external_download,
                quark_file_operation=service._execute_quark_file_operation,
                download_delete=service._execute_download_delete,
            )
        )
        immediate = bool(queued.get("immediate"))
        job = queued.get("job") if isinstance(queued, dict) else None
        proposal.update(
            state="completed" if immediate else "queued",
            confirmed_at=time.time(),
            completed_at=time.time() if immediate else proposal.get("completed_at"),
            job=job,
        )
        _source_commit(lambda: service.runtime.cache.set("agent_proposal", proposal_id, proposal))
        if immediate:
            service._report_download_to_thread(
                proposal,
                True,
                str(queued.get("message") or "网盘文件操作已完成"),
            )
        return {"ok": True, "action": service._public_proposal(proposal), **queued}
    finally:
        service.repository.release_lease(lease_key, lease_owner)


def enqueue_external_download(service: AgentService, proposal: dict[str, Any], user: dict[str, Any]) -> dict[str, Any]:
    proposal_id = str(proposal.get("id") or "")
    owner_id = str(user.get("id") or "")
    follow_id = str(proposal.get("follow_id") or "")
    action_key = f"agent-follow:{follow_id}" if follow_id else f"agent-download:{proposal_id}"
    title = f"Agent 下载：{_clean_text(proposal.get('title'), 120)}"
    now = now_iso()

    def same_target(job: Any) -> bool:
        if job.get("type") != "agent_download" or job.get("owner_id") != owner_id:
            return False
        if job.get("action_key") == action_key:
            return True
        return bool(follow_id and str(_as_dict(job.get("payload")).get("follow_id") or "") == follow_id)

    # Periodic source checks update one durable task card. Reusing the
    # terminal row keeps a useful latest status without adding a new
    # completed entry every thirty minutes.
    # run_id 随任务持久化: 任务列表的「AI 过程」追踪视图靠它回溯本轮
    # 检索的思维链与工具事件(提案缓存 7 天过期后它是唯一可靠关联)。
    run_id_persisted = str(proposal.get("run_id") or "")
    reuse_updates: dict[str, Any] = {
        "title": title,
        "percent": 4,
        "message": "已安排检查后续更新与可用资源。",
        "queued_at": now,
        "action_key": action_key,
        "payload": {"proposal_id": proposal_id, "follow_id": follow_id, "run_id": run_id_persisted},
    }
    result = service.jobs.submission.submit(
        JobSubmission(
            job_type="agent_download",
            title=title,
            actor=JobActor(user_id=owner_id, display_name=str(user.get("username") or "")),
            message="已确认资源，正在等待安全提交到 qB。",
            payload={"proposal_id": proposal_id, "follow_id": follow_id, "run_id": run_id_persisted},
            idempotency_key=action_key,
            percent=4,
            extra={"queued_at": now},
        ),
        dedupe=DedupePolicy(
            match=same_target,
            active_statuses=frozenset({"queued", "running", "canceling"}),
            persist_on_existing=False,
            reuse_terminal=True,
            reuse_updates=reuse_updates,
            reuse_reset_fields=(
                "completed_at",
                "error",
                "ai_error_summary",
                "ai_error_used",
                "result",
                "cancel_requested",
                "recovery_count",
            ),
        ),
    )
    public = service.jobs.queries.public_projection(result.job)
    if not result.created:
        return {"ok": True, "background": True, "existing": True, "job": public}
    return {"ok": True, "background": True, "job": public}


def enqueue_due_follows(limit: int = 2) -> int:
    """已停用: 下载只在用户提交时检查一次, 不再做任何后台跟进检查。

        保留方法体以兼容 worker 的调度调用; 历史数据里的 active follow 一律
        不再入队。保留 repository.due 查询仅供需要时的数据巡检。
        """
    return 0


def report_download_to_thread(service: AgentService, proposal: dict[str, Any] | None, ok: bool, text: str) -> None:
    """把下载提交结果写回当前会话(小寻消息), 状态不止躺在任务列表里。"""
    if not isinstance(proposal, dict):
        return
    run_id = str(proposal.get("run_id") or "")
    owner_id = str(proposal.get("owner_id") or "")
    if not run_id or not owner_id:
        return
    try:
        run = service.repository.get_agent_run(run_id)
        thread_id = str(run.get("thread_id") or "") if run else ""
        if not thread_id:
            return
        service.repository.append_agent_message(
            thread_id,
            owner_id,
            "assistant",
            text[:2_000],
            [],
            {"kind": "download_status", "run_id": run_id},
        )
    except Exception as exc:
        LOG.warning("download status report failed run=%s type=%s", run_id, type(exc).__name__)


def run_action_job(service: AgentService, job_id: str, *, fetch: FetchPage) -> None:
    claim = service.jobs.execution.claim(job_id, "agent_download", initial={"percent": 8})
    if not claim.ok:
        return
    assert claim.job is not None
    job_payload = _as_dict(claim.job.get("payload"))
    token = claim.token
    context = service.jobs.execution.execution_context(job_id, token)
    lease_owner = f"agent-action:{job_id}"
    if not service.repository.acquire_lease(f"agent-action:{job_id}", lease_owner, 5 * 60):
        service.jobs.execution.invalidate_execution(job_id, token)
        return
    source_binding = _SOURCE_CHECK.set(context.checkpoint)
    execution_binding = _SOURCE_EXECUTION.set(context)
    commit_binding = EXTERNAL_EXECUTION_COMMIT.set(context.commit)
    proposal: dict[str, Any] | None = None
    follow_id = ""
    try:
        context.checkpoint()
        follow: dict[str, Any] | None = None
        proposal_id = str(job_payload.get("proposal_id") or "")
        follow_id = str(job_payload.get("follow_id") or "")
        proposal = service.runtime.cache.get(
            "agent_proposal",
            proposal_id,
            AGENT_PROPOSAL_TTL_SECONDS,
        )
        follow = service.repository.get_agent_external_follow(follow_id) if follow_id else None
        if not isinstance(proposal, dict) and follow:
            proposal = {
                "id": proposal_id,
                "owner_id": follow.get("owner_id"),
                "type": "agent_source_discovery",
                "title": follow.get("title"),
                "original_title": follow.get("original_title"),
                "bangumi_subject_id": follow.get("bangumi_subject_id"),
                "follow_id": follow_id,
                "state": "queued",
            }
        if not isinstance(proposal, dict) or proposal.get("type") not in {
            "external_qb_download",
            "agent_source_discovery",
        }:
            service.jobs.execution.fail(job_id, token=token, error="Agent 下载提案不存在或已经过期")
            return
        title = _clean_text(proposal.get("title"), 240) or "Agent Download"
        # 防重复: 同一作品在 qB 已有下载任务时, 不再提交新的外部下载,
        # 避免同一番剧多份任务并存。豁免仅限「该 follow 已有提交历史」的
        # 增量补新集(其 submitted_sources 负责同源去重); 首次提交即使经
        # 由 follow 走到这里, 同作品已有任务也一律拒绝。
        follow_has_history = bool(follow and follow.get("submitted_sources"))
        if not follow_id or not follow_has_history:
            duplicate_notice = targets.duplicate_guard(service.runtime, proposal)
            if duplicate_notice:
                service.jobs.execution.fail(job_id, token=token, error=duplicate_notice, message=duplicate_notice)
                return
        # Honor the season the proposal resolved to; mirrors the legacy
        # "Season N" directory convention.
        try:
            season = max(1, min(99, int(proposal.get("target_season") or 1)))
        except (TypeError, ValueError):
            season = 1
        # 同系列同一母文件夹(rules/download_paths): 母名取剥季号/剧场版后
        # 的系列基名, 与订阅落盘同一规则——「天降之物f」提案落
        # 天降之物/Season 2, 剧场版提案落 天降之物/剧场版。
        save_path = series_save_directory(
            service.runtime.downloads.download_root(),
            title,
            season=season,
        )
        service.jobs.execution.progress(job_id, token=token, percent=35, message="正在重新校验来源并提交到 qB...")
        sources = [_as_dict(proposal.get("source"))] if proposal.get("source") else []
        if proposal.get("type") == "agent_source_discovery":
            service.jobs.execution.progress(
                job_id, token=token, percent=18, message="正在按管理员设置的资源站顺序查找合格资源..."
            )
            discovered = service._discover_sources(proposal, job_id, token=token)
            context.checkpoint()
            source_audit = discovered.pop("_audit", [])
            sources = _as_dict_list(discovered.get("sources"))
            proposal["sources"] = sources
            proposal["source_audit"] = source_audit
        if not sources:
            raise ValueError("没有找到这部作品当前可用的下载资源（各资源站均无可用的种子）")
        follow = service.repository.get_agent_external_follow(str(proposal.get("follow_id") or ""))
        submitted_rows = list((follow or {}).get("submitted_sources") or [])
        submitted_keys = {str(row.get("key") if isinstance(row, dict) else row) for row in submitted_rows}
        submitted_now: list[dict[str, Any]] = []
        if proposal.get("target_scope") and proposal["type"] == "agent_source_discovery":
            sources = [src for src in sources if (key := service._source_identity(src)) and key not in submitted_keys]
            if sources:
                context.checkpoint()
                if not service.jobs.execution.enter_uncancelable_phase(
                    job_id, token=token, reason="正在向 qB 提交下载，请等待提交结果。"
                ).ok:
                    context.checkpoint()
                    return
                context.checkpoint()
                for src in targets.trial_card(service, proposal, sources):
                    submitted_now.append({
                        "key": service._source_identity(src), "episode": service._source_episode_key(src),
                        "submitted_at": time.time(),
                    })
            sources = []
        submission_errors: list[str] = []
        context.checkpoint()
        for source in sources:
            context.checkpoint()
            source_key = service._source_identity(source)
            if not source_key or source_key in submitted_keys:
                continue
            try:
                added = False
                for attempt in range(2):
                    context.checkpoint()
                    try:
                        if source.get("kind") == "magnet" and service._valid_magnet(str(source.get("url") or "")):
                            if not service.jobs.execution.enter_uncancelable_phase(
                                job_id, token=token, reason="正在向 qB 提交下载，请等待提交结果。"
                            ).ok:
                                context.checkpoint()
                                return
                            context.checkpoint()
                            add_response = service.runtime.downloads.qb.add_url(str(source["url"]), save_path)
                            if "fail" in str(add_response).lower():
                                info_hash = source_key[5:] if source_key.startswith("btih:") else ""
                                existing = {
                                    str(item.get("hash") or "").lower()
                                    for item in (service.runtime.downloads.qb.torrents() or [])
                                    if isinstance(item, dict)
                                }
                                if info_hash and info_hash in existing:
                                    added = False
                                    break
                                raise ValueError("qB 拒绝该磁力任务（可能参数无效或保存路径不可用）")
                        elif source.get("kind") == "torrent":
                            final_url, _content_type, content = fetch(
                                str(source.get("url") or ""),
                                max_bytes=PUBLIC_TORRENT_MAX_BYTES,
                                accepted_types=("application/x-bittorrent", "application/octet-stream"),
                                proxy=service.runtime.research.public_proxy(),
                            )
                            info_hash = _torrent_info_hash(content, str(source.get("url") or ""), final_url)
                            if not info_hash:
                                raise ValueError("种子文件无效或与登记来源不一致")
                            filename = Path(urllib.parse.urlsplit(final_url).path).name or "agent-source.torrent"
                            context.checkpoint()
                            if not service.jobs.execution.enter_uncancelable_phase(
                                job_id, token=token, reason="正在向 qB 提交下载，请等待提交结果。"
                            ).ok:
                                context.checkpoint()
                                return
                            add_response = service.runtime.downloads.qb.add_torrent_bytes(content, filename, save_path)
                            if "fail" in str(add_response).lower():
                                # qB may return "Fails." for a duplicate.
                                existing = {
                                    str(t.get("hash") or "").lower()
                                    for t in (service.runtime.downloads.qb.torrents() or [])
                                    if isinstance(t, dict)
                                }
                                if info_hash and info_hash in existing:
                                    added = False
                                    break
                                raise ValueError("qB 拒绝该种子（可能已存在相同任务或参数无效）")
                        else:
                            break
                        added = True
                        break
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        # Resource sites rate-limit and drop connections
                        # right after a search burst; one bounded retry
                        # absorbs the transient case before we report.
                        if attempt == 0 and _transient_tool_error(str(exc)):
                            _check_source_execution()
                            _source_retry_wait(2)
                            continue
                        raise
                if not added:
                    continue
            except InterruptedError:
                raise
            except Exception as exc:
                submission_errors.append(f"{type(exc).__name__}: {_clean_text(exc, 180)}")
                continue
            context.checkpoint()
            submitted_keys.add(source_key)
            submitted_now.append(
                {
                    "key": source_key,
                    "episode": service._source_episode_key(source),
                    "submitted_at": time.time(),
                }
            )
            if follow:
                context.commit(
                    lambda: service.repository.update_agent_external_follow(
                        str(follow["id"]),
                        submitted_sources=[*submitted_rows, *submitted_now][-2048:],
                        last_checked_at=time.time(),
                        error="",
                    )
                )
        if (
            submission_errors
            and not submitted_now
            and any(service._source_identity(source) not in submitted_keys for source in sources)
        ):
            # ValueError passes _safe_error unmasked so the job records the
            # real network/validation cause instead of a generic notice.
            raise ValueError("外部资源提交失败：" + "；".join(submission_errors[:3]))

        if follow:
            # 单次检查语义: 记录本次提交结果, 不再安排任何后续检查。
            context.commit(
                lambda: service.repository.update_agent_external_follow(
                    str(follow["id"]),
                    submitted_sources=[*submitted_rows, *submitted_now][-2048:],
                    last_checked_at=time.time(),
                    error="",
                )
            )
        context.checkpoint()
        service.invalidate_download_cache()
        proposal.update(state="completed", completed_at=time.time())
        context.commit(lambda: service.runtime.cache.set("agent_proposal", proposal_id, proposal))
        if submitted_now:
            submit_message = f"已将 {len(submitted_now)} 个新资源安全提交到 qB。"
        elif submission_errors:
            submit_message = "检查完成：找到的来源都无法使用（" + "；".join(submission_errors[:2]) + "）。"
        else:
            submit_message = "检查完成：没有需要新增的资源（作品可能已在下载，或已有相同任务）。"
        context.commit(lambda: service._report_download_to_thread(proposal, True, f"「{title}」{submit_message}"))
        service.jobs.execution.complete(
            job_id,
            token=token,
            message=submit_message,
            result={
                "message": submit_message,
                "submitted_count": len(submitted_now),
                "failed_count": len(submission_errors),
                "source_audit": proposal.get("source_audit") or [],
            },
        )
        # 单次检查语义: 每次执行都是用户提交的任务, 结果一律如实进会话。
    except ExecutionCanceled:
        service.jobs.execution.finish_canceled(job_id, token=token)
    except ExecutionLost:
        return
    except Exception as exc:
        if context.is_set():
            service.jobs.execution.finish_canceled(job_id, token=token)
            return
        message = _safe_error(exc)
        if follow_id:
            context.commit(
                lambda: service.repository.update_agent_external_follow(
                    follow_id,
                    last_checked_at=time.time(),
                    next_check_at=time.time() + AGENT_EXTERNAL_FOLLOW_RETRY_SECONDS,
                    error=message,
                )
            )
        if isinstance(proposal, dict):
            proposal.update(state="failed", error=message, completed_at=time.time())
            context.commit(lambda: service.runtime.cache.set("agent_proposal", proposal_id, proposal))
        # 单次检查语义: 每次执行都是用户提交的任务, 失败一律如实进会话。
        context.commit(
            lambda: service._report_download_to_thread(
                proposal if isinstance(proposal, dict) else None,
                False,
                f"下载提交失败：{message}",
            )
        )
        service.jobs.execution.fail(
            job_id, token=token, error=message, message="外部资源提交失败，请检查任务详情后重试。"
        )
    finally:
        EXTERNAL_EXECUTION_COMMIT.reset(commit_binding)
        _SOURCE_EXECUTION.reset(execution_binding)
        _SOURCE_CHECK.reset(source_binding)
        service.invalidate_download_cache()
        service.repository.release_lease(f"agent-action:{job_id}", lease_owner)
