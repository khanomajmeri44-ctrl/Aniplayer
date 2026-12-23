"""Cloud drive execution, approval and cancellation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.agents.builtin_tools import QuarkFetchDownloadTool
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
)
from ab_monitor.services.quark import QuarkCliService
from agent_test_support import FakeCache, FakeLegacy, FakeMonitor, ModelMonitor, _tool_registry, runtime_with_jobs
from job_domain_test_support import legacy_job_update

import ab_bangumi_monitor as legacy_core


def test_quark_netdisk_search_and_fetch_tools() -> None:
    """网盘定位(只读)与取回(入队+路径校验)。"""
    from ab_monitor.agents.builtin_tools import QuarkNetdiskFetchTool, QuarkNetdiskSearchTool

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    submitted: list[dict[str, Any]] = []

    class FakeQuark:
        @staticmethod
        def settings():
            return SimpleNamespace(enabled=True)

        @staticmethod
        def find_netdisk_dirs(query: str) -> list[dict[str, Any]]:
            assert "伪恋" in query
            return [{"folder": "[VCB-Studio] Nisekoi II [Ma10p_1080p]", "parent": "/来自：BT磁力链下载",
                     "path": "/来自：BT磁力链下载/[VCB-Studio] Nisekoi II [Ma10p_1080p]",
                     "videos": 12, "size_gb": 10.5}]

        @staticmethod
        def submit_netdisk_fetch_job(owner: dict[str, Any], folder: str, title: str, main_only: bool = False, files: list[str] | None = None) -> dict[str, Any]:
            submitted.append({"owner": owner, "folder": folder, "title": title})
            return {"id": "netdisk-job-1"}

    service = SimpleNamespace(quark=FakeQuark())
    ctx = AgentToolContext(runtime=SimpleNamespace(), seen={"bangumi": set(), "mikan": set(), "local": set()},
                           user_id="owner-1", service=service)
    search = QuarkNetdiskSearchTool(clean).execute({"query": "伪恋"}, ctx)
    assert search["ok"] is True and search["total"] == 1
    assert search["results"][0]["videos"] == 12

    fetch = QuarkNetdiskFetchTool(clean).execute(
        {"folder": search["results"][0]["path"], "title": "[VCB-Studio] Nisekoi II [Ma10p_1080p]"}, ctx)
    assert fetch["ok"] is True
    assert submitted[0]["title"] == "[VCB-Studio] Nisekoi II [Ma10p_1080p]"
    bad = QuarkNetdiskFetchTool(clean).execute({"folder": "伪恋", "title": "x"}, ctx)
    assert bad["ok"] is False and "网盘路径" in bad["error"]
    empty = QuarkNetdiskFetchTool(clean).execute(
        {"folder": search["results"][0]["path"], "title": "x", "files": []}, ctx
    )
    assert empty["ok"] is False and "不能为空" in empty["error"]


def test_quark_fetch_tool_validates_and_enqueues(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    submitted: list[dict[str, Any]] = []

    def fake_submit(owner: dict[str, Any], url: str, title: str) -> dict[str, Any]:
        submitted.append({"owner": owner, "url": url, "title": title})
        return {"ok": True, "job": {"id": "job123", "status": "queued"}}

    service.submit_quark_fetch = fake_submit  # type: ignore[method-assign]
    tool = QuarkFetchDownloadTool(lambda value, limit=500: str(value or "")[:limit])
    context = AgentToolContext(runtime=runtime, seen={}, user_id="owner", service=service)

    bad = tool.execute({"url": "https://example.com/x", "title": "伪恋"}, context)
    assert bad["ok"] is False
    good = tool.execute({"url": "https://pan.quark.cn/s/abc123", "title": "伪恋"}, context)
    assert good["ok"] is True
    assert good["job_id"] == "job123"
    assert submitted[0]["url"] == "https://pan.quark.cn/s/abc123"
    assert submitted[0]["owner"] == {"id": "owner"}


def test_quark_fetch_job_runner_orchestrates_save_and_download(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    monitor.app_settings = SimpleNamespace(private_payload=lambda: {"services": {"quark_enabled": True}})
    service = QuarkCliService(runtime)
    download_base = tmp_path / "dl"
    monitor.default_downloader_path = lambda: str(download_base)

    calls: list[list[str]] = []

    def fake_run_cli(args: list[str], **_kwargs: Any) -> list[dict[str, Any]]:
        calls.append(args)
        if args[0] == "saveas":
            return [{"type": "result", "code": 0, "data": {}}]
        if args[0] == "get-share-saved-dir":
            return [{"type": "result", "code": 0, "data": {"pdir_fid": "dir1", "pdir_name": "分享"}}]
        if args[0] == "browse" and "dir1" in args:
            return [{"type": "result", "code": 0, "data": {"file_list": [
                {"fid": "dirS1", "filename": "S01", "size": 0, "format_type": "", "file_type": "0", "category": "0"},
                {"fid": "f2", "filename": "cover.jpg", "size": 75461, "format_type": "image/jpeg", "category": "3"},
            ]}}]
        if args[0] == "browse" and "dirS1" in args:
            return [{"type": "result", "code": 0, "data": {"file_list": [
                {"fid": "f1", "filename": "S01E01.mkv", "size": 1534234623, "format_type": "video/x-matroska", "category": "1"},
            ]}}]
        return []

    service._run_cli = fake_run_cli  # type: ignore[method-assign]
    job = service.submit_fetch_job(
        owner={"id": "owner"},
        url="https://pan.quark.cn/s/abc123",
        title="伪恋 第一季",
    )
    service.run_fetch_job(job["id"])
    finished = monitor.jobs[job["id"]]
    assert finished["status"] == "succeeded"
    assert finished["result"]["files_downloaded"] == 0
    assert finished["result"]["files_total"] == 1
    assert finished["result"]["large_files_in_drive"] == 1
    assert finished["result"]["output_dir"] == str(download_base / "伪恋 第一季")
    # saved-dir reuse (no duplicate saveas) -> recursive browse; the 1.5GB
    # episode exceeds the 50MB open-API limit so no download call is made
    assert calls[0][0] == "get-share-saved-dir"
    assert calls[1][0] == "browse"
    assert calls[2][0] == "browse"
    assert not any(args[0] == "download" for args in calls)
    assert finished["result"]["large_files_in_drive"] == 1


def test_quark_fetch_job_failure_records_cli_message(tmp_path: Path) -> None:
    from ab_monitor.services.quark import QuarkCliError

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    monitor.app_settings = SimpleNamespace(private_payload=lambda: {"services": {"quark_enabled": True}})
    service = QuarkCliService(runtime)
    download_base = tmp_path / "dl"
    monitor.default_downloader_path = lambda: str(download_base)

    def fake_run_cli(args: list[str], **_kwargs: Any) -> list[dict[str, Any]]:
        raise QuarkCliError("该链接分享者已被封禁，无法访问该链接。")

    service._run_cli = fake_run_cli  # type: ignore[method-assign]
    job = service.submit_fetch_job(owner={"id": "owner"}, url="https://pan.quark.cn/s/dead", title="伪恋")
    service.run_fetch_job(job["id"])
    finished = monitor.jobs[job["id"]]
    assert finished["status"] == "failed"
    assert "分享者已被封禁" in str(finished.get("error"))


def test_quark_fetch_submission_dedupes_same_owner_and_url(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    monitor.app_settings = SimpleNamespace(private_payload=lambda: {"services": {"quark_enabled": True}})
    service = QuarkCliService(runtime)

    url = "https://pan.quark.cn/s/abc123"
    first = service.submit_fetch_job(owner={"id": "owner"}, url=url, title="伪恋")
    second = service.submit_fetch_job(owner={"id": "owner"}, url=url, title="伪恋")
    # A duplicate submit must reuse the queued job: two concurrent pipelines
    # would saveas the share twice and race writing the same output files.
    assert second["id"] == first["id"]
    assert second["action_key"] == first["action_key"]
    assert monitor.jobs[first["id"]]["status"] == "queued"

    assert service.submit_fetch_job(owner={"id": "someone-else"}, url=url, title="伪恋")["id"] != first["id"]
    assert service.submit_fetch_job(owner={"id": "owner"}, url="https://pan.quark.cn/s/other", title="伪恋")["id"] != first["id"]

    legacy_job_update(monitor.background_jobs, first["id"], {"status": "failed"})
    assert service.submit_fetch_job(owner={"id": "owner"}, url=url, title="伪恋")["id"] != first["id"]


def test_quark_fetch_uses_webdav_for_large_files(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    monitor.app_settings = SimpleNamespace(private_payload=lambda: {"services": {
        "quark_enabled": True,
        "quark_webdav_base": "http://127.0.0.1:5244/dav",
        "quark_webdav_user": "admin",
        "quark_webdav_password": "pass",
    }})
    service = QuarkCliService(runtime)
    monitor.default_downloader_path = lambda: str(tmp_path / "dl")

    def fake_run_cli(args: list[str], **_kwargs: Any) -> list[dict[str, Any]]:
        if args[0] == "get-share-saved-dir":
            return [{"type": "result", "code": 0, "data": {"pdir_fid": "fid1", "pdir_name": "（2015）没有黄段子的无聊世界"}}]
        return []

    service._run_cli = fake_run_cli  # type: ignore[method-assign]
    def fake_webdav_list(remote_dir: str) -> list[dict[str, Any]]:
        if remote_dir == "/":
            return [{"filename": "（2015）没有黄段子的无聊世界", "size": 0, "format_type": "", "webdav": True, "is_dir": True}]
        return [
            {"filename": "必看.png", "size": 113395, "format_type": "image/png"},
            {"filename": "S01E01.mkv", "size": 900 * 1024 * 1024, "format_type": "video/x-matroska"},
        ]

    monkeypatch.setattr(service, "_webdav_list_dir", fake_webdav_list)
    downloaded: list[str] = []

    def fake_webdav_download(remote_path: str, output_dir: str, **_kwargs: Any) -> str:
        downloaded.append(remote_path)
        target = Path(output_dir) / "S01E01.mkv"
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as fh:
            fh.truncate(900 * 1024 * 1024)  # sparse: 大小校验通过, 不实际占盘
        # 与生产 _webdav_download 相同语义: 发布收据绑定已发布文件的身份
        from ab_monitor.persistence.files import atomic_write_json
        from ab_monitor.services.fetch_relocations import fetch_identity

        transfer = service._webdav_transfer(remote_path, output_dir, 900 * 1024 * 1024)
        atomic_write_json(transfer.receipt, {"identity": fetch_identity(target.lstat())}, mode=0o600)
        return str(target)

    monkeypatch.setattr(service, "_webdav_download", fake_webdav_download)

    job = service.submit_fetch_job(owner={"id": "owner"}, url="https://pan.quark.cn/s/c98f142596d8", title="没有黄段子的无聊世界")
    service.run_fetch_job(job["id"])
    finished = monitor.jobs[job["id"]]
    assert finished["status"] == "succeeded"
    assert finished["result"]["files_downloaded"] == 1
    assert downloaded == ["/（2015）没有黄段子的无聊世界/S01E01.mkv"]
    assert finished["result"]["webdav_files"] == [str(tmp_path / "dl" / "没有黄段子的无聊世界" / "S01E01.mkv")]


class _FakeQuarkFileService:
    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.moved: list[tuple[str, str, bool]] = []
        self.created: list[str] = []
        self.file_etags: dict[str, str | None] = {
            "/anime/E01.mkv": '"source-v1"',
            "/anime/E02.mkv": '"target-v1"',
        }

    webdav_base = "http://testserver/dav/library"
    webdav_user = "library-user"

    def settings(self) -> SimpleNamespace:
        return SimpleNamespace(enabled=True, webdav_base=self.webdav_base, webdav_user=self.webdav_user)

    @staticmethod
    def _webdav_ready() -> bool:
        return True

    @staticmethod
    def _valid_netdisk_path(path: str, *, allow_root: bool = False) -> bool:
        value = str(path or "").strip()
        if value == "/":
            return allow_root
        return value.startswith("/") and ".." not in value.split("/")

    @staticmethod
    def active_netdisk_fetches(**_: Any) -> list[dict[str, Any]]:
        return []

    def file_operation_mount(self) -> str:
        return f"{self.webdav_base}:{self.webdav_user}"

    def file_operation_resource(self, path: str, *, expected_mount: str) -> str | None:
        self._check_mount(expected_mount)
        return self.file_etags.get(path)

    def _check_mount(self, expected_mount: str | None) -> None:
        if expected_mount != self.file_operation_mount():
            raise ValueError("夸克 WebDAV 挂载或账号已变化，请重新发起")

    def delete_netdisk_path(
        self, path: str, *, expected_mount: str | None = None, expected_source_etag: str | None = None,
    ) -> dict[str, Any]:
        self._check_mount(expected_mount)
        if expected_source_etag != self.file_etags.get(path):
            raise ValueError("网盘源文件已变化")
        self.deleted.append(path)
        return {"ok": True, "path": path, "message": f"已删除 {path}"}

    def move_netdisk_path(
        self, source: str, destination: str, *, overwrite: bool = False, expected_mount: str | None = None,
        expected_source_etag: str | None = None, expected_destination_etag: str | None = None,
    ) -> dict[str, Any]:
        self._check_mount(expected_mount)
        if expected_source_etag != self.file_etags.get(source):
            raise ValueError("网盘源文件已变化")
        if overwrite and expected_destination_etag != self.file_etags.get(destination):
            raise ValueError("网盘目标文件已变化")
        self.moved.append((source, destination, overwrite))
        return {"ok": True, "source": source, "destination": destination, "message": "已移动"}

    def create_netdisk_folder(self, path: str, *, expected_mount: str | None = None) -> dict[str, Any]:
        self._check_mount(expected_mount)
        self.created.append(path)
        return {"ok": True, "path": path, "message": "已创建"}


def _quark_file_runtime(tmp_path: Path, mode: str) -> tuple[AgentService, Any, str]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(
        repository=repository,
        monitor=FakeMonitor(),
        legacy=FakeLegacy(),
        cache=FakeCache(),
    )
    runtime.configuration = SimpleNamespace(
        private_payload=lambda: {"ai": {"agent_file_approval_mode": mode}}
    )
    service = AgentService(runtime)  # type: ignore[arg-type]
    service.quark = _FakeQuarkFileService()  # type: ignore[assignment]
    thread = repository.create_agent_thread("owner", "file-ops")
    run, _ = repository.create_agent_run(thread["id"], "owner", "管理网盘", "file-ops-run")
    repository.update_agent_run(run["id"], status="completed")
    return service, service.quark, run["id"]


def _approval_context(service: AgentService, run_id: str) -> AgentToolContext:
    return AgentToolContext(
        runtime=service.runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner",
        service=service,
        permissions=frozenset({"quark.manage"}),
        run_id=run_id,
        query="把 /anime/E01.mkv 从网盘删除",
        approvals=[],
    )


def test_quark_file_action_manual_creates_approval_without_deleting(tmp_path: Path) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    context = _approval_context(service, run_id)
    result = service.request_quark_file_action(
        context, "delete", {"source": "/anime/E01.mkv", "reason": "发布组错误"}
    )
    assert result["pending_approval"] is True
    assert quark.deleted == []
    assert len(context.approvals or []) == 1
    action = context.approvals[0]["action"]
    assert action["type"] == "quark_file_operation"
    stored = service.runtime.cache.get("agent_proposal", action["id"], 60)
    assert stored["source"] == "/anime/E01.mkv"
    payload = AgentService._message_payload({"approvals": context.approvals}, run_id)
    assert payload["approvals"][0]["title"].startswith("删除 /anime/E01.mkv")
    assert payload["approvals"][0]["action"]["type"] == "quark_file_operation"


def test_quark_file_action_ai_allow_executes_and_deny_falls_back_to_manual(tmp_path: Path) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "ai")
    service.quark_file_approvals.review = lambda *_args, **_kwargs: {  # type: ignore[method-assign]
        "verdict": "allow",
        "reason": "用户明确点名删除该文件",
    }
    context = _approval_context(service, run_id)
    allowed = service.request_quark_file_action(context, "delete", {"source": "/anime/E01.mkv"})
    assert allowed["approved"] == "ai"
    assert quark.deleted == ["/anime/E01.mkv"]
    assert context.approvals == []

    service2, quark2, run_id2 = _quark_file_runtime(tmp_path / "deny", "ai")
    service2.quark_file_approvals.review = lambda *_args, **_kwargs: {  # type: ignore[method-assign]
        "verdict": "deny",
        "reason": "用户没有明确要求删除",
    }
    context2 = _approval_context(service2, run_id2)
    denied = service2.request_quark_file_action(context2, "delete", {"source": "/anime/E02.mkv"})
    assert denied["pending_approval"] is True
    assert quark2.deleted == []
    assert context2.approvals and "审批 AI 未放行" in context2.approvals[0]["approval_reason"]


def test_quark_file_approval_reviewer_fails_closed(tmp_path: Path) -> None:
    service, _quark, run_id = _quark_file_runtime(tmp_path, "ai")

    class BrokenAI:
        def available(self) -> bool:
            return True

        def chat_json(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise TimeoutError("timed out")

    service.runtime.research = SimpleNamespace(model=lambda: BrokenAI())  # type: ignore[assignment]
    context = _approval_context(service, run_id)
    review = service._review_quark_file_action("delete", {"source": "/anime/E01.mkv"}, context)
    assert review["verdict"] == "deny"
    assert "审批器异常" in review["reason"]


def test_quark_file_approval_confirm_executes_and_marks_completed(tmp_path: Path) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    context = _approval_context(service, run_id)
    result = service.request_quark_file_action(context, "mkdir", {"destination": "/anime/Extras"})
    proposal_id = result["approval_id"]
    thread_id = service.repository.get_agent_run(run_id)["thread_id"]
    service.repository.append_agent_message(
        thread_id,
        "owner",
        "assistant",
        "已准备网盘文件操作，等待确认。",
        [],
        {"run_id": run_id, "approvals": context.approvals},
    )
    confirmed = service.confirm_action({"id": "owner", "username": "owner"}, run_id, proposal_id)
    assert confirmed["ok"] is True
    assert quark.created == ["/anime/Extras"]
    assert confirmed["action"]["state"] == "completed"
    run = service.repository.get_agent_run(run_id)
    message = service.repository.list_agent_messages(run["thread_id"], "owner")[-1]
    assert "已创建" in message["content"]
    # Reloading the thread must keep the approval card completed instead of ready.
    reloaded = service.thread_payload(run["thread_id"], "owner")
    approvals = [
        approval
        for item in reloaded["messages"]
        for approval in (item.get("payload") or {}).get("approvals", [])
    ]
    assert approvals and approvals[0]["action"]["id"] == proposal_id
    assert approvals[0]["action"]["state"] == "completed"


@pytest.mark.parametrize("field", ["webdav_base", "webdav_user"])
def test_quark_file_approval_rejects_changed_mount(tmp_path: Path, field: str) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    context = _approval_context(service, run_id)
    result = service.request_quark_file_action(context, "delete", {"source": "/anime/E01.mkv"})
    setattr(quark, field, "http://testserver/dav/other" if field == "webdav_base" else "other-user")

    with pytest.raises(ValueError, match="挂载或账号已变化"):
        service.confirm_action({"id": "owner", "username": "owner"}, run_id, result["approval_id"])
    assert quark.deleted == []


@pytest.mark.parametrize("declared", ["false", "0", 1])
def test_quark_move_requires_boolean_overwrite(tmp_path: Path, declared: object) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    context = _approval_context(service, run_id)
    result = service.request_quark_file_action(
        context, "move", {"source": "/anime/E01.mkv", "destination": "/anime/E02.mkv", "overwrite": declared},
    )

    assert result["ok"] is False and "overwrite" in result["error"]
    assert quark.moved == []
    assert context.approvals == []


def test_quark_file_approval_requires_permission_and_run(tmp_path: Path) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    no_permission = AgentToolContext(
        runtime=service.runtime,
        seen={"bangumi": set(), "mikan": set(), "local": set()},
        user_id="owner",
        service=service,
        permissions=frozenset({"agent.use"}),
        run_id=run_id,
    )
    denied = service.request_quark_file_action(no_permission, "delete", {"source": "/anime/E01.mkv"})
    assert denied["ok"] is False
    assert quark.deleted == []
    no_run = _approval_context(service, "")
    missing = service.request_quark_file_action(no_run, "delete", {"source": "/anime/E01.mkv"})
    assert missing["ok"] is False


def test_quark_operation_ai_unavailable_returns_user_error_code(tmp_path: Path, monkeypatch: Any) -> None:
    """AI 不可用时操作请求必须返回错误码, 不得再回退成找番推荐。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service, "_research",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("AI 失败不得回退推荐")),
    )

    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "从夸克网盘补齐天降之物",
        action_key="quark-ai-down",
    )
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "failed"
    assert run["error_code"] == "AGENT_AI_UNAVAILABLE"
    assert "错误码 AGENT_AI_UNAVAILABLE" in run["error"]
    assert not run["result"].get("items")
    job = monitor.jobs[queued["job"]["id"]]
    assert job["status"] == "failed"
    assert job["error_code"] == "AGENT_AI_UNAVAILABLE"


def test_agent_ai_timeout_returns_user_error_code_not_fallback(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = ModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service, "_intent",
        lambda *_args, **_kwargs: ({"conversation_only": False, "needs_clarification": False}, "fast_plan", ""),
    )
    monkeypatch.setattr(
        service, "_agentic_research",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError("model timed out")),
    )
    monkeypatch.setattr(
        service, "_research",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("AI 超时不得回退推荐")),
    )

    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "想看轻音少女",
        action_key="ai-timeout-code",
    )
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "failed"
    assert run["error_code"] == "AGENT_AI_TIMEOUT"
    assert "错误码 AGENT_AI_TIMEOUT" in run["error"]


def test_ai_decides_to_call_quark_netdisk_backfill_tool(tmp_path: Path, monkeypatch: Any) -> None:
    """操作工具由模型主动选择; 任务卡/聊天按操作结果而非找番候选汇报。"""
    class BackfillAI:
        def __init__(self) -> None:
            self.tool_rounds = 0

        def available(self) -> bool:
            return True

        def chat_json(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": ["天降之物"], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
            }

        def chat_tools(self, _messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools and self.tool_rounds == 0:
                self.tool_rounds += 1
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call-backfill",
                        "type": "function",
                        "function": {
                            "name": "quark_netdisk_backfill",
                            "arguments": json.dumps({"title": "天降之物"}, ensure_ascii=False),
                        },
                    }],
                }
            return {
                "role": "assistant",
                "content": json.dumps(
                    {"answer": "已从夸克网盘开始补齐《天降之物》。", "items": []},
                    ensure_ascii=False,
                ),
            }

        def parse_json_content(self, content: str) -> dict[str, Any]:
            return json.loads(content)

    class BackfillMonitor(FakeMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = BackfillAI()

        def ai_client(self) -> BackfillAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = BackfillMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service, "_intent",
        lambda *_args, **_kwargs: ({"conversation_only": False, "needs_clarification": False}, "fast_plan", ""),
    )
    monkeypatch.setattr(
        service, "request_quark_netdisk_backfill",
        lambda title, _context: {
            "ok": True,
            "state": "fetch_started",
            "answer": "已从夸克网盘开始补齐《天降之物》。",
            "job_error": "",
            "operation": {
                "title": "天降之物",
                "local_title": "天降之物",
                "job_id": "q-job-1",
                "selected": 1,
                "selected_labels": ["第2集"],
                "missing": ["第2集"],
            },
        },
    )

    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "从夸克网盘补齐天降之物",
        action_key="ai-tool-backfill",
    )
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    assert monitor.model.tool_rounds == 1
    assert run["result"]["items"] == []
    assert run["result"]["operations"][0]["tool"] == "quark_netdisk_backfill"
    assert "已从夸克网盘开始补齐" in run["result"]["answer"]
    job = monitor.jobs[queued["job"]["id"]]
    assert job["status"] == "succeeded"
    assert job["title"] == "后台操作：《天降之物》"
    assert "已从夸克网盘开始补齐" in job["message"]


def test_quark_move_explicit_overwrite_is_shown_and_preserved(tmp_path: Path) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    result = service.request_quark_file_action(
        _approval_context(service, run_id),
        "move",
        {"source": "/anime/E01.mkv", "destination": "/anime/E02.mkv", "overwrite": True},
    )
    assert result["approval"]["action"]["label"] == "确认移动并覆盖目标"
    assert quark.moved == []
    assert service.confirm_action({"id": "owner"}, run_id, result["approval_id"])["ok"]
    assert quark.moved == [("/anime/E01.mkv", "/anime/E02.mkv", True)]


def test_quark_browse_tool_forwards_exact_folder(tmp_path: Path, monkeypatch) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    seen = []

    def list_entries(folder, *, limit):
        seen.append((folder, limit))
        return {"folder": folder, "entries": []}

    monkeypatch.setattr(quark, "list_netdisk_entries", list_entries, raising=False)
    context = _approval_context(service, run_id)
    context.permissions = frozenset({"monitor.view"})
    result = _tool_registry().execute(
        "quark_netdisk", {"action": "browse", "folder": "/Show  A ", "limit": 10}, context,
    )
    assert result["ok"] is True
    assert seen == [("/Show  A ", 10)]


def test_quark_delete_keeps_the_exact_path_through_approval(tmp_path: Path) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    exact = "/anime/E  01.mkv "
    normalized = "/anime/E 01.mkv"
    quark.file_etags[exact] = '"original"'
    quark.file_etags[normalized] = '"other-file"'
    context = _approval_context(service, run_id)
    prepared = service.request_quark_file_action(context, "delete", {"source": exact})
    assert prepared["approval"]["source"] == exact
    payload = AgentService._message_payload({"approvals": context.approvals}, run_id)
    assert payload["approvals"][0]["source"] == exact
    assert service.confirm_action({"id": "owner"}, run_id, prepared["approval_id"])["ok"]
    assert quark.deleted == [exact]


@pytest.mark.parametrize("source", ["/" + "a" * 400, "/anime//E01.mkv", "/anime/E\u202e01.mkv"])
def test_quark_delete_does_not_rewrite_or_approve_ambiguous_paths(tmp_path: Path, source: str) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    quark.file_etags[source[:400]] = '"different-file"'
    result = service.request_quark_file_action(_approval_context(service, run_id), "delete", {"source": source})
    assert result["ok"] is False
    assert "路径" in result["error"]
    assert quark.deleted == []


@pytest.mark.parametrize("mode", ["manual", "ai"])
def test_quark_delete_rejects_replaced_source(tmp_path: Path, mode: str) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, mode)
    source = "/anime/E01.mkv"

    def review(*args, **kwargs):
        quark.file_etags[source] = '"source-v2"'
        return {"verdict": "allow", "reason": "用户指定"}

    service.quark_file_approvals.review = review
    context = _approval_context(service, run_id)
    if mode == "ai":
        with pytest.raises(ValueError, match="源文件已变化"):
            service.request_quark_file_action(context, "delete", {"source": source})
    else:
        result = service.request_quark_file_action(context, "delete", {"source": source})
        quark.file_etags[source] = '"source-v2"'
        with pytest.raises(ValueError, match="源文件已变化"):
            service.confirm_action({"id": "owner"}, run_id, result["approval_id"])
    assert quark.deleted == []


@pytest.mark.parametrize("present_at_approval", [False, True])
def test_quark_overwrite_rejects_new_destination_object(tmp_path: Path, present_at_approval: bool) -> None:
    service, quark, run_id = _quark_file_runtime(tmp_path, "manual")
    target = "/anime/E02.mkv"
    if not present_at_approval:
        quark.file_etags.pop(target)
    result = service.request_quark_file_action(
        _approval_context(service, run_id),
        "move",
        {"source": "/anime/E01.mkv", "destination": target, "overwrite": True},
    )
    quark.file_etags[target] = '"target-v2"'
    with pytest.raises(ValueError, match="目标文件已变化"):
        service.confirm_action({"id": "owner"}, run_id, result["approval_id"])
    assert quark.moved == []


@pytest.mark.parametrize("invalid", [[], "", None, [None], [" "], ["/" + "a" * 400]])
def test_quark_cancel_rejects_invalid_file_scope_without_canceling_anything(invalid) -> None:
    calls = []
    quark = SimpleNamespace(
        settings=lambda: SimpleNamespace(enabled=True),
        locate_running_netdisk_fetch=lambda **kwargs: ("job", "取回", "owner"),
        write_cancel_request=lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    context = AgentToolContext(
        runtime=SimpleNamespace(), service=SimpleNamespace(quark=quark), user_id="owner",
        seen={}, permissions=frozenset({"download.retry"}),
    )
    result = _tool_registry().execute("quark_netdisk_fetch_cancel", {"files": invalid}, context)
    assert result["ok"] is False
    assert calls == []


def test_quark_fetch_and_cancel_forward_exact_file_scope() -> None:
    calls = []
    quark = SimpleNamespace(
        settings=lambda: SimpleNamespace(enabled=True),
        submit_netdisk_fetch_job=lambda **kwargs: calls.append(kwargs) or {"id": "job"},
        locate_running_netdisk_fetch=lambda **kwargs: ("job", "取回", "owner"),
        write_cancel_request=lambda job, **kwargs: calls.append({"job": job, **kwargs}),
    )
    context = AgentToolContext(
        runtime=SimpleNamespace(), service=SimpleNamespace(quark=quark), user_id="owner",
        seen={}, permissions=frozenset({"download.retry"}),
    )
    registry = _tool_registry()
    folder = "/Show  A "
    selected = [f"{folder}/E01.mkv "]
    assert registry.execute("quark_netdisk_fetch", {"folder": folder, "title": "show", "files": selected}, context)["ok"]
    assert registry.execute("quark_netdisk_fetch_cancel", {"files": selected}, context)["ok"]
    assert registry.execute("quark_netdisk_fetch_cancel", {}, context)["mode"] == "all"
    assert calls[0]["folder"] == folder and calls[0]["files"] == selected
    assert calls[1] == {"job": "job", "mode": "files", "files": selected}
    assert calls[2] == {"job": "job", "mode": "all", "files": None}
