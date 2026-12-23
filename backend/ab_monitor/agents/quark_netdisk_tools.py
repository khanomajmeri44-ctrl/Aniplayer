"""Single model-visible entry point for read-only Quark drive browsing.

The three underlying tools remain registered as internal tools because the
deterministic netdisk backfill planner calls them by name; the model sees one
``quark_netdisk`` action tool and chooses search/list/browse dynamically.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..services.quark import QuarkCliError
from ..services.quark_file_selection import file_selectors
from ..services.quark_webdav_conditions import exact_netdisk_path
from .contracts import AgentTool, AgentToolContext, AgentToolSpec

CleanText = Callable[[Any, int], str]


@dataclass(slots=True)
class QuarkNetdiskTool:
    search_tool: AgentTool
    list_tool: AgentTool
    browse_tool: AgentTool
    spec = AgentToolSpec(
        name="quark_netdisk",
        description=(
            "搜索/浏览我的夸克网盘（只读，不转存不下载）。action=search 按作品名找目录并返回 path；"
            "action=list 列出某个目录下的视频文件（文件名/大小/是否合集附件），取回或取消单集前用它确认准确文件名；"
            "action=browse 浏览目录里的文件夹与文件，用于核对路径、规划取回/删除/移动。"
            "先 search 定位 path，再按需要 list 或 browse。videos/total 含附件，main_candidates 是排除明确附件后的候选文件数，不能当作已确认的正片集数。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["search", "list", "browse"],
                    "description": "search=按名称找目录；list=列出目录内视频；browse=浏览原始目录项",
                },
                "query": {"type": "string", "description": "action=search 时的作品名或目录名关键词"},
                "folder": {"type": "string", "description": "action=list/browse 时的网盘路径（来自 search 的 path）"},
                "limit": {"type": "integer", "description": "action=browse 时最多返回条数（默认 200，最大 500）"},
            },
            "required": ["action"],
        },
        required_permission="monitor.view",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        action = str(arguments.get("action") or "").strip().lower()
        if action == "search":
            return self.search_tool.execute({"query": arguments.get("query")}, context)
        if action == "list":
            return self.list_tool.execute({"folder": arguments.get("folder")}, context)
        if action == "browse":
            folder = arguments.get("folder")
            payload: dict[str, Any] = {"folder": "/" if folder is None or folder == "" else folder}
            if arguments.get("limit") is not None:
                payload["limit"] = arguments.get("limit")
            return self.browse_tool.execute(payload, context)
        return {"ok": False, "error": "action 只能是 search、list 或 browse"}


class QuarkNetdiskBrowseTool:
    """Read-only browse of the bound Quark drive (folders + files)."""

    spec = AgentToolSpec(
        name="quark_netdisk_browse",
        description="浏览我的夸克网盘目录（内部工具，由 quark_netdisk 的 browse 动作调用）。",
        parameters={
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "网盘目录路径，默认 /"},
                "limit": {"type": "integer", "description": "最多返回条数（默认 200，最大 500）"},
            },
        },
        required_permission="monitor.view",
        model_visible=False,
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        quark = getattr(service, "quark", None)
        if quark is None or not quark.settings().enabled:
            return {"ok": False, "error": "夸克网盘功能未启用"}
        folder = arguments.get("folder")
        if folder is None or folder == "":
            folder = "/"
        if not exact_netdisk_path(folder, allow_root=True):
            return {"ok": False, "error": "网盘目录路径无效"}
        try:
            limit = max(1, min(int(arguments.get("limit") or 200), 500))
        except (TypeError, ValueError):
            limit = 200
        try:
            result = quark.list_netdisk_entries(folder, limit=limit)
        except Exception as exc:
            detail = str(exc) if isinstance(exc, (QuarkCliError, ValueError)) else type(exc).__name__
            return {"ok": False, "error": f"网盘目录读取失败: {detail}"}
        return {"ok": True, **result, "_result_budget": 14_000}


@dataclass(slots=True)
class QuarkNetdiskFetchTool:
    """Fetch videos from a drive folder into the server download dir (job)."""

    clean_text: CleanText
    spec = AgentToolSpec(
        name="quark_netdisk_fetch",
        description="从我的夸克网盘把某个目录下的视频取回到服务器下载目录（后台执行，SVIP 直链无 50MB 限制）。先用 quark_netdisk(action=search) 定位目录；需要精确挑选集数/正片时用 quark_netdisk(action=list) 看清单后传 files。title 建议直接用网盘目录名（保证与同名种子任务的文件路径对齐便于校验做种）。main_only 排除明确的 NCOP/NCED、菜单、PV、CM 和语音样本，未核对清单前不得承诺数量或字幕；没有明确要求就整包取回。",
        parameters={
            "type": "object",
            "properties": {
                "folder": {"type": "string", "description": "quark_netdisk 的 search 动作返回的 path"},
                "title": {"type": "string", "description": "保存目录名（建议用网盘目录原名）"},
                "main_only": {"type": "boolean", "description": "只取正片视频，跳过 NCOP/NCED 等合集附件（默认 false 整包）"},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "只取回清单内的文件。使用 quark_netdisk 的 list 动作返回的 remote_path，或目录内唯一的 filename；单集补全只指定一个文件。",
                },
            },
            "required": ["folder", "title"],
        },
        required_permission="download.retry",
        risk="medium",
        effect="submit",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        folder = arguments.get("folder")
        title = self.clean_text(arguments.get("title"), 240) or "netdisk"
        main_only = bool(arguments.get("main_only"))
        try:
            files = file_selectors(arguments.get("files")) if "files" in arguments else None
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not exact_netdisk_path(folder):
            return {"ok": False, "error": "folder 必须是 quark_netdisk(action=search) 返回的完整网盘路径"}
        quark = getattr(service, "quark", None)
        if quark is None or not quark.settings().enabled:
            return {"ok": False, "error": "夸克网盘功能未启用"}
        try:
            run = service.repository.get_agent_run(context.run_id) if context.run_id else None
        except Exception:
            run = None
        thread_id = str((run or {}).get("thread_id") or "")
        agent_followup = (
            {
                "owner_id": str(context.user_id or ""),
                "thread_id": thread_id,
                "run_id": str(context.run_id or ""),
            }
            if thread_id and context.user_id
            else None
        )
        try:
            job = quark.submit_netdisk_fetch_job(
                owner={"id": str(context.user_id or "")},
                folder=folder,
                title=title,
                main_only=main_only,
                files=files,
                **({"agent_followup": agent_followup} if agent_followup else {}),
            )
        except Exception as exc:
            detail = str(exc) if isinstance(exc, (QuarkCliError, ValueError)) else type(exc).__name__
            return {"ok": False, "error": f"取回任务创建失败: {detail}"}
        return {
            "ok": True,
            "job_id": job.get("id"),
            "title": title,
            "message": f"网盘取回已开始：{title}（任务 {str(job.get('id'))[:10]}…），完成后将自动安排媒体库扫描，等待回调核实入库。文件数和字幕尚未确认。",
        }


class QuarkNetdiskListTool:
    """List video files under one drive folder so the Agent can pick files."""

    spec = AgentToolSpec(
        name="quark_netdisk_list",
        description="列出我的夸克网盘某个目录下的视频文件清单（内部工具，由 quark_netdisk 的 list 动作调用）。",
        parameters={
            "type": "object",
            "properties": {"folder": {"type": "string", "description": "quark_netdisk 的 search 动作返回的 path"}},
            "required": ["folder"],
        },
        required_permission="monitor.view",
        model_visible=False,
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        folder = arguments.get("folder")
        if not exact_netdisk_path(folder):
            return {"ok": False, "error": "folder 必须是 quark_netdisk(action=search) 返回的网盘路径"}
        quark = getattr(service, "quark", None)
        if quark is None or not quark.settings().enabled:
            return {"ok": False, "error": "夸克网盘功能未启用"}
        try:
            rows = quark.list_netdisk_videos(folder)
        except Exception as exc:
            detail = str(exc) if isinstance(exc, (QuarkCliError, ValueError)) else type(exc).__name__
            return {"ok": False, "error": f"网盘清单读取失败: {detail}"}
        return {
            "ok": True, "total": len(rows), "main_candidates": sum(not row.get("is_attachment") for row in rows),
            "results": rows[:200], "_result_budget": 12_000,
        }


@dataclass(slots=True)
class QuarkNetdiskFetchCancelTool:
    """Cancel a running netdisk fetch wholly or per-file (owner-scoped).

    「取消全部」写 mode=all, 运行循环感知后走既有取消语义(任务=已取消);
    「取消部分文件」写 mode=files——未开始的跳过, 下载中的在块边界中止并
    删除半截文件, 其余文件继续。只能取消自己的任务。
    """

    clean_text: CleanText
    spec = AgentToolSpec(
        name="quark_netdisk_fetch_cancel",
        description="取消正在进行的夸克网盘取回任务：不带 files 取消整个任务；带 files 只取消清单内文件（可精确到单集/单个文件，其余继续下载）。先用 quark_netdisk_fetch_status 拿到准确 filename。用户说「别下第X集/取消XX文件/把取回停了」时使用。",
        parameters={
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "要取消的取回任务 id；不传则取消你最近一个进行中的网盘取回"},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "只取消这些文件（完整 remote_path 或准确 filename）；不传=取消整个任务",
                },
            },
        },
        required_permission="download.retry",
        risk="medium",
        effect="mutate",
    )

    def execute(self, arguments: Mapping[str, Any], context: AgentToolContext) -> dict[str, Any]:
        service = getattr(context, "service", None)
        if service is None:
            return {"ok": False, "error": "服务不可用"}
        quark = getattr(service, "quark", None)
        if quark is None or not quark.settings().enabled:
            return {"ok": False, "error": "夸克网盘功能未启用"}
        user_id = str(context.user_id or "")
        is_admin = bool(context.is_admin)
        try:
            files = file_selectors(arguments.get("files")) if "files" in arguments else None
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        job_id = self.clean_text(arguments.get("job_id"), 80)
        try:
            target = quark.locate_running_netdisk_fetch(job_id=job_id, owner_id=user_id, is_admin=is_admin)
        except Exception as exc:
            detail = str(exc) if isinstance(exc, (QuarkCliError, ValueError)) else type(exc).__name__
            return {"ok": False, "error": f"取回任务查询失败: {detail}"}
        if not target:
            return {"ok": False, "error": "没有找到进行中的网盘取回任务"}
        target_id, target_title, owner_id = target
        if not is_admin and owner_id != user_id:
            return {"ok": False, "error": "只能取消自己的网盘取回任务"}
        mode = "files" if files else "all"
        quark.write_cancel_request(target_id, mode=mode, files=files)
        if files:
            return {
                "ok": True,
                "job_id": target_id,
                "mode": "files",
                "message": f"已请求取消 {len(files)} 个文件（{target_title}）：未开始的将跳过，正在下载的会中止并清理半截文件，其余继续。",
            }
        return {"ok": True, "job_id": target_id, "mode": "all", "message": f"已请求取消整个网盘取回任务（{target_title}），稍候任务状态会变为已取消。"}
