"""Shared in-process models, providers and jobs for agent tests."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.config import AppConfig
from ab_monitor.jobs import MonitorJobsBridgeMixin
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
)
from job_domain_test_support import build_job_service, read_job_rows

import ab_bangumi_monitor as legacy_core

ROOT = Path(__file__).resolve().parents[1]


def config_for(root: Path) -> AppConfig:
    return AppConfig(
        root_dir=root,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=root / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=root / "uploads",
        app_releases_dir=root / "app-releases",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=2,
        public_https=False,
    )


class FakeCache:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], Any] = {}

    def get(self, namespace: str, key: str, *_args: Any) -> Any:
        return self.values.get((namespace, key))

    def set(self, namespace: str, key: str, value: Any, *_args: Any) -> None:
        self.values[(namespace, key)] = value


class UnavailableAI:
    def available(self) -> bool:
        return False


class CapturingAI:
    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []

    def available(self) -> bool:
        return True

    def chat_json(
        self,
        messages: list[dict[str, str]],
        max_tokens: int = 900,
        *,
        enable_search: bool = False,
        enable_thinking: bool = False,
    ) -> dict[str, Any]:
        del max_tokens, enable_thinking
        del enable_search
        self.messages = messages
        return {
            "search_terms": ["校园恋爱"],
            "genres": ["恋爱", "日常"],
            "exclude": ["异世界"],
            "year_from": 2020,
            "year_to": None,
            "completed": True,
            "local_only": False,
        }


class TransientAI(CapturingAI):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def chat_json(
        self,
        messages: list[dict[str, str]],
        max_tokens: int = 900,
        *,
        enable_search: bool = False,
        enable_thinking: bool = False,
    ) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 1:
            raise ValueError("AI HTTP 429: rate limit")
        return super().chat_json(messages, max_tokens=max_tokens, enable_search=enable_search)


class WebSearchAI(CapturingAI):
    def chat_json(
        self,
        messages: list[dict[str, str]],
        max_tokens: int = 900,
        *,
        enable_search: bool = False,
        enable_thinking: bool = False,
    ) -> dict[str, Any]:
        if enable_search:
            return {
                "items": [
                    {
                        "title": "测试动画",
                        "original_title": "Test Anime",
                        "year": 2026,
                        "summary": "校园恋爱动画",
                        "source_url": "https://example.com/anime/test",
                        "bangumi_id": None,
                        "mikan_id": None,
                    }
                ]
            }
        return super().chat_json(messages, max_tokens=max_tokens)


class FakeMikan:
    def search(self, _term: str) -> dict[str, Any]:
        return {
            "items": [
                {
                    "id": 3905,
                    "title": "轻音少女",
                    "cover": "/cover.jpg",
                    "bangumi": {"id": 1424, "score": 8.2, "total": 12000},
                }
            ]
        }

    def cached_cover_url(self, value: str, fetch_missing: bool = False) -> str:
        del fetch_missing
        return value


class FakeBangumi:
    def search_subject(self, _term: str) -> dict[str, Any]:
        return {
            "data": [
                {
                    "id": 1424,
                    "name": "けいおん！",
                    "name_cn": "轻音少女",
                    "summary": "轻松的校园音乐日常。",
                    "date": "2009-04-03",
                    "rating": {"score": 8.2, "total": 12000},
                    "images": {"large": "/cover.jpg"},
                }
            ]
        }


class DateALiveMikan(FakeMikan):
    def search(self, _term: str) -> dict[str, Any]:
        return {
            "items": [
                {"id": 298, "title": "约会大作战 第二季", "bangumi": {}},
                {"id": 1850, "title": "约会大作战 第三季", "bangumi": {"id": 228254}},
                {"id": 2710, "title": "约会大作战 第四季", "bangumi": {"id": 302128}},
                {"id": 3314, "title": "约会大作战 第五季", "bangumi": {"id": 389466}},
            ]
        }


class DateALiveBangumi(FakeBangumi):
    def search_subject(self, _term: str) -> dict[str, Any]:
        return {
            "data": [
                {"id": 49131, "name": "デート・ア・ライブ", "name_cn": "约会大作战", "date": "2013-04-06"},
                {"id": 98693, "name": "デート・ア・ライブ OAD", "name_cn": "约会大作战 OAD", "date": "2014-12-09"},
                {"id": 87972, "name": "デート・ア・ライブII", "name_cn": "约会大作战 第二季", "date": "2014-04-12"},
                {"id": 228254, "name": "デート・ア・ライブIII", "name_cn": "约会大作战 第三季", "date": "2019-01-11"},
                {"id": 302128, "name": "デート・ア・ライブIV", "name_cn": "约会大作战 第四季", "date": "2022-04-08"},
                {"id": 389466, "name": "デート・ア・ライブV", "name_cn": "约会大作战 第五季", "date": "2024-04-10"},
                {"id": 289100, "name": "デート・ア・バレット", "name_cn": "约会大作战 DATE A BULLET", "date": "2020-08-14"},
            ]
        }


def runtime_with_jobs(**values: Any) -> SimpleNamespace:
    """Explicitly construct the test runtime's required task-domain port."""
    monitor = values.get("monitor")
    if "jobs" not in values:
        values["jobs"] = getattr(monitor, "background_jobs", None) or build_job_service()
    from job_domain_test_support import inject_agent_tool_ports, inject_netdisk_test_ports
    return inject_agent_tool_ports(inject_netdisk_test_ports(SimpleNamespace(**values)))


class FakeMonitor(MonitorJobsBridgeMixin):
    """Bridge-backed fake: task state lives in a real job domain service."""

    def __init__(self) -> None:
        self.cache = FakeCache()
        self.mikan = FakeMikan()
        self.bgm = FakeBangumi()
        self.background_jobs = build_job_service()
        from job_domain_test_support import job_store_for
        self._background_job_store = job_store_for(self.background_jobs)
        self._recover_jobs_on_restart = False
        self.subscribe_calls: list[dict[str, Any]] = []
        self.follow_calls: list[dict[str, Any]] = []
        self.qb = SimpleNamespace(
            added=[],
            add_url=lambda url, save_path: self.qb.added.append((url, save_path)),
            add_torrent_bytes=lambda content, filename, save_path: self.qb.added.append(
                (filename, save_path, len(content))
            ),
        )
        self.settings = SimpleNamespace(outbound_proxy="")

    def ai_client(self) -> UnavailableAI:
        return UnavailableAI()

    def status_snapshot(self, *_args: Any) -> dict[str, Any]:
        return {
            "items": [
                {
                    "id": 7,
                    "title": "轻音少女",
                    "official_completed": True,
                    "episode_statuses": [{"episode": 1, "status": "complete", "playable": True, "local_files": 1}],
                    "bangumi_tv": {
                        "subject": {
                            "id": 1424,
                            "name": "けいおん！",
                            "name_cn": "轻音少女",
                            "summary": "轻松的校园音乐日常。",
                            "air_date": "2009-04-03",
                            "rating": {"score": 8.2, "total": 12000},
                            "images": {"large": "/cover.jpg"},
                        }
                    },
                }
            ]
        }

    @property
    def jobs(self) -> dict[str, dict[str, Any]]:
        return read_job_rows(self.background_jobs)

    def record_user_mikan_follow(self, *args: Any, **kwargs: Any) -> None:
        self.follow_calls.append({"args": args, "kwargs": kwargs})

    def follow_requirements_default(self) -> str:
        return "1080p 及以上；优先简体中文"

    def default_rss_filters(self) -> list[str]:
        return ["720p"]

    def default_downloader_path(self) -> str:
        return "/downloads"

    def enqueue_subscribe_job(
        self,
        payload: dict[str, Any],
        user: dict[str, Any],
        *,
        start_thread: bool,
    ) -> dict[str, Any]:
        del start_thread
        self.subscribe_calls.append({"payload": payload, "user": user})
        return {
            "ok": True,
            "background": True,
            "job": {"id": "subscribe-job", "type": "subscribe", "status": "queued"},
        }


class DateALiveMonitor(FakeMonitor):
    def __init__(self) -> None:
        super().__init__()
        self.mikan = DateALiveMikan()
        self.bgm = DateALiveBangumi()

    def status_snapshot(self, *_args: Any) -> dict[str, Any]:
        return {"items": []}


class ModelMonitor(FakeMonitor):
    def __init__(self) -> None:
        super().__init__()
        self.model = CapturingAI()

    def ai_client(self) -> CapturingAI:
        return self.model


class TransientModelMonitor(ModelMonitor):
    def __init__(self) -> None:
        super().__init__()
        self.model = TransientAI()


class WebModelMonitor(ModelMonitor):
    def __init__(self) -> None:
        super().__init__()
        self.model = WebSearchAI()


class FakeLegacy:
    @staticmethod
    def now_iso() -> str:
        return "2026-08-24T12:00:00+09:00"

    @staticmethod
    def ab_safe_path_segment(value: str) -> str:
        return value.replace("/", "_")


class RomanceComedyMonitor(FakeMonitor):
    def __init__(self) -> None:
        super().__init__()
        self.mikan = SimpleNamespace(
            search=lambda _term: {"items": []},
            cached_cover_url=lambda remote, fetch_missing=False: remote,
        )
        self.bgm = SimpleNamespace(
            search_subject=lambda _term: {
                "data": [
                    {"id": 1, "name": "恋爱情结", "name_cn": "恋爱情结", "summary": "校园恋爱喜剧，搞笑且主线明确。", "rating": {"score": 8.0, "total": 5000}, "images": {}},
                    {"id": 2, "name": "阿U 第一季", "name_cn": "阿U 第一季", "summary": "国产儿童动画短片合集。", "rating": {"score": 4.9, "total": 36}, "images": {}},
                    {"id": 3, "name": "辉夜大小姐想让我告白-超级浪漫-", "name_cn": "辉夜大小姐想让我告白-超级浪漫-", "summary": "校园恋爱头脑战喜剧第三季。", "rating": {"score": 8.3, "total": 23496}, "images": {}},
                ]
            }
        )

    def status_snapshot(self, *_args: Any) -> dict[str, Any]:
        return {"items": []}


class ScriptedToolsAI:
    """Drives the autonomous loop: one tool round, then a final answer."""

    def __init__(self, final_payload: dict[str, Any]) -> None:
        self.final_payload = final_payload
        self.tool_requests: list[dict[str, Any]] = []

    def available(self) -> bool:
        return True

    def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        # intent parsing on the scripted path
        return {
            "search_terms": ["恋爱喜剧"],
            "genres": ["恋爱"],
            "exclude": [],
            "min_rating": 6.5,
            "local_only": False,
            "exclude_local": False,
            "conversation_only": False,
            "needs_clarification": False,
        }

    def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        if tools:
            self.tool_requests.append({"messages": len(messages), "tools": len(tools)})
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "search_bangumi",
                            "arguments": json.dumps({"query": "恋爱喜剧"}),
                        },
                    }
                ],
            }
        return {"role": "assistant", "content": json.dumps(self.final_payload, ensure_ascii=False)}

    def parse_json_content(self, content: str) -> dict[str, Any]:
        return json.loads(content)


class AutonomousMonitor(RomanceComedyMonitor):
    def __init__(self, final_payload: dict[str, Any]) -> None:
        super().__init__()
        self.model = ScriptedToolsAI(final_payload)

    def ai_client(self) -> ScriptedToolsAI:
        return self.model


def _clean_text_for_tools(value: Any, limit: int = 160) -> str:
    return str(value or "").strip()[:limit]


def _tool_registry():
    from ab_monitor.agents.builtin_tools import build_builtin_tool_registry

    return build_builtin_tool_registry(
        clean_text=_clean_text_for_tools,
        normalized=lambda value: str(value or "").lower(),
    )


def _queued_external_torrent_job(monkeypatch: Any, tmp_path: Path, fetch_behavior: Any) -> tuple[AgentService, FakeMonitor, str, str]:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    thread = repository.create_agent_thread("owner", "换源测试")
    run, _created = repository.create_agent_run(thread["id"], "owner", "换源测试", "resource-test")
    repository.update_agent_run(run["id"], status="completed", completed_at=time.time())
    result = {"resources": [
        {"title": "【测试字幕组】测试动画 合集", "url": "https://acg.test/t/1.torrent",
         "kind": "torrent", "bangumi_id": 321, "reason": "简体 1080p"},
    ]}
    service._prepare_resource_proposals(result, run_id=run["id"], owner_id="owner", allowed_urls={"https://acg.test/t/1.torrent"})
    proposal_id = result["resources"][0]["action"]["id"]
    monkeypatch.setattr("ab_monitor.services.agent._fetch_public_bytes", fetch_behavior)
    queued = service.confirm_action({"id": "owner", "username": "owner"}, run["id"], proposal_id)
    return service, monitor, queued["job"]["id"], proposal_id
