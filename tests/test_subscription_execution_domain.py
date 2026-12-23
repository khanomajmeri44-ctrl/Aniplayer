from __future__ import annotations

import copy
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.repositories.state import StateRepository
from ab_monitor.subscriptions import manual_rss as manual_rss_module
from ab_monitor.subscriptions.engine import save_local_subscription
from ab_monitor.subscriptions.service import SubscriptionService, explain_subscribe_steps
from runtime_test_support import graph_for

ROOT = Path(__file__).resolve().parents[1]
URL = "https://example.test/feed"
MANUAL_URL = "https://example.test/manual-feed"


def item(name: str) -> dict[str, object]:
    return {"name": name, "url": "https://example.test/torrent", "hash": "a" * 40}


class LocalInputs:
    def __init__(self, case: dict | None = None) -> None:
        self.case = case or {}
        self.trace: list[list] = []
        self.store: object | None = None
        self.detail = {
            "id": 7,
            "title": "Show",
            "cover": "/static/cover.png",
            "bangumi": {"id": 9},
            "groups": [
                {"id": 2, "name": "Group", "rss_url": URL},
                {"id": 3, "name": "Other", "rss_url": "https://example.test/other"},
            ],
            "selected_group": {"id": 2, "name": "Group", "rss_url": URL},
            **copy.deepcopy(self.case.get("detail") or {}),
        }
        self.selection = SimpleNamespace(
            follow_requirements_default=self.follow_requirements,
            default_rss_filters=self.default_filters,
            existing_rss_by_url=self.existing_rss,
            group_quality_candidates=self.quality_candidates,
            ai_choose_follow_group=self.ai_choose_group,
            initial_sources_for_group=self.initial_sources_for_group,
            initial_sources_across_candidates=self.initial_sources_across,
        )
        self.browse = SimpleNamespace(mikan_detail_payload=self.mikan_detail)
        self.model = self

    def make(self, store) -> SubscriptionService:
        self.store = store
        return SubscriptionService(
            model=lambda: self,
            prompt=lambda: self.case.get("prompt"),
            downloader_path=lambda: "/downloads",
            browse=self.browse,
            selection=self.selection,
            feed=self.feed,
            waiting=self.waiting,
            initial_downloads=self.initial_downloads,
            refresh=lambda **options: self.trace.append(["refresh", options]),
            begin_commit=lambda: self.trace.append(["begin_phase"]),
            execution=self,
            local_submit=partial(save_local_subscription, store),
        )

    def checkpoint(self) -> None:
        pass

    def wait(self, delay: float) -> None:
        self.trace.append(["sleep", delay])

    def commit(self, callback) -> None:
        callback()

    def available(self) -> bool:
        return bool(self.case.get("model_available", False))

    def chat_json(self, messages, max_tokens):
        self.trace.append(["chat", copy.deepcopy(messages), max_tokens])
        return copy.deepcopy(self.case.get("model_response", {
            "data": {
                "official_title": "AI Show",
                "title_raw": "AI Show",
                "season": 1,
                "season_raw": "",
                "group_name": "Group",
                "dpi": "1080P",
                "source": "WEB-DL",
                "subtitle": "CHS",
                "episode_offset": 0,
                "season_offset": 0,
                "rule_name": None,
            },
            "confidence": 0.9,
            "reason": "fixture AI",
            "warnings": [],
        }))

    def mikan_detail(self, *args, **kwargs):
        self.trace.append(["detail"])
        return copy.deepcopy(self.detail)

    def follow_requirements(self):
        return "1080p 简体"

    def existing_rss(self):
        return copy.deepcopy(self.case.get("existing_rss") or {})

    def default_filters(self):
        return ["RAW"]

    def quality_candidates(self, *args, **kwargs):
        return [{"group_id": 2, "group_name": "Group", "acceptable": True, "reasons": ["local"], "items": []}]

    def ai_choose_group(self, *args, **kwargs):
        return None

    def initial_sources_for_group(self, *args, **kwargs):
        return copy.deepcopy(self.case.get("sources") or []), {"rss_count": len(self.feed(URL))}

    def initial_sources_across(self, *args, **kwargs):
        return self.initial_sources_for_group()

    def feed(self, url, *, force_refresh=False, purpose=None):
        self.trace.append(["feed", url])
        return copy.deepcopy(self.case.get("items") or [
            item("[Group] Show - 01 [1080p][CHS]"),
            item("[Group] Show - 02 [1080p][CHS]"),
            item("[Group] Show - 03 [1080p][CHS]"),
        ])

    def waiting(self, *args, **kwargs):
        self.trace.append(["waiting"])
        return {"ok": True, "waiting": True, "message": "waiting"}

    def initial_downloads(self, sources, save_path, dry_run=False):
        self.trace.append(["initial_downloads", copy.deepcopy(sources), save_path, dry_run])
        if self.case.get("initial_error"):
            raise OSError("qB unavailable")
        return {"submitted_count": len(sources), "error_count": 0, "submitted": list(sources)}


def _store(tmp_path: Path) -> tuple[StateRepository, object]:
    from ab_monitor.subscriptions.store import SqliteSubscriptionStore

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    return repository, SqliteSubscriptionStore(repository)


def _payload() -> dict:
    return {"mikan_bangumi_id": 7, "subgroup_id": 2}


def test_local_subscription_persists_rows_and_runs_initial_downloads(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({"sources": [{"episode": 1, "name": "Show 01", "hash": "b" * 40}]})
        response = inputs.make(store).subscribe_mikan_payload(_payload())
        assert response["ok"] is True
        assert response["data"]["official_title"] == "Show"
        assert response["data"]["group_name"] == "Group"
        assert response["data"]["season"] == 1
        assert response["ab_response"]["local"] is True
        assert response["ab_response"]["rss_id"] >= 1_000_000_000
        assert len(store.rss_items()) == 1
        assert len(store.bangumi_items()) == 1
        assert store.rss_by_url(URL)[0]["id"] == response["ab_response"]["rss_id"]
        bangumi = store.bangumi_by_rss(URL)[0]
        assert bangumi["official_title"] == "Show"
        assert bangumi["save_path"].endswith("/Season 1")
        initial = [row for row in inputs.trace if row[0] == "initial_downloads"]
        assert initial and initial[0][2] == bangumi["save_path"]
        assert ["begin_phase"] in inputs.trace
        assert ["refresh", {"force_refresh": False}] in inputs.trace
        assert not any(row[0] == "chat" for row in inputs.trace)
    finally:
        repository.engine.dispose()


def test_duplicate_subscription_is_rejected_by_owned_rows(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        store.upsert_rss({"id": 1000000000, "url": URL})
        store.upsert_bangumi({"id": 1000000001, "rss_link": URL, "official_title": "Show"})
        inputs = LocalInputs({"detail": {"existing_subscriptions": [{"name": "Show", "rss_id": 1000000000}]}})
        response = inputs.make(store).subscribe_mikan_payload(_payload())
        assert response["already_subscribed"] is True
        assert "本地订阅库" in response["message"]
        assert len(store.rss_items()) == 1
        assert not any(row[0] == "initial_downloads" for row in inputs.trace)
    finally:
        repository.engine.dispose()


def test_submit_subscription_is_idempotent(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs()
        service = inputs.make(store)
        data = {"official_title": "Show", "rss_link": URL, "save_path": "/downloads/Show/Season 1", "filter": ""}
        rss = {"name": "Show", "url": URL}
        first = service.submit_subscription(data, rss)
        second = service.submit_subscription(data, rss)
        assert first["already_subscribed"] is False
        assert second["already_subscribed"] is True
        assert second["rss_id"] == first["rss_id"]
        assert len(store.rss_items()) == 1 and len(store.bangumi_items()) == 1
    finally:
        repository.engine.dispose()


def test_low_confidence_uses_ai_fallback(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({
            "items": [item("") for _index in range(3)],
            "model_available": True,
        })
        response = inputs.make(store).subscribe_mikan_payload(_payload())
        assert response["ai_translation"]["group_name"] == "Group"
        assert response["data"]["official_title"] == "AI Show"
        assert any(row[0] == "chat" for row in inputs.trace)
        assert store.bangumi_by_rss(URL)[0]["official_title"] == "AI Show"
    finally:
        repository.engine.dispose()


def test_dry_run_writes_nothing_and_submits_no_initial_downloads(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({"sources": [{"episode": 1, "name": "Show 01"}]})
        response = inputs.make(store).subscribe_mikan_payload({**_payload(), "dry_run": True})
        assert response["dry_run"] is True
        assert "本地解析" in response["message"]
        assert store.rss_items() == [] and store.bangumi_items() == []
        assert not any(row[0] == "initial_downloads" for row in inputs.trace)
    finally:
        repository.engine.dispose()


def test_initial_download_failure_is_reported_after_persisting(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({"sources": [{"episode": 1, "name": "Show 01"}], "initial_error": True})
        response = inputs.make(store).subscribe_mikan_payload(_payload())
        assert response["ab_response"]["local"] is True
        assert "initial_download_submit_error" in response
        assert len(store.bangumi_items()) == 1
    finally:
        repository.engine.dispose()


def test_explain_subscribe_steps_for_local_submit() -> None:
    steps = explain_subscribe_steps({
        "message": "本地解析未能识别 Group，已使用 AI 转译订阅元数据。订阅已保存到本地订阅库。",
        "ai_translation": {"group_name": "Group"},
        "ab_response": {"local": True, "msg_zh": "订阅已保存到本地订阅库。"},
        "initial_download_plan": [{"episode": 1.0}],
    })
    assert [step["title"] for step in steps] == ["识别订阅源", "保存订阅", "补齐已有集数"]
    assert "本地解析器" in steps[0]["detail"]
    assert "本地订阅库" in steps[1]["detail"]


def manual_feed_item(episode: int) -> dict[str, object]:
    return {
        "name": f"[Group] Show - {episode:02d} [1080p][CHS]",
        "url": f"https://example.test/{episode}.torrent",
        "hash": f"{episode:040d}",
        "episode": episode,
    }


def allow_public_manual_url(monkeypatch) -> None:
    monkeypatch.setattr(manual_rss_module, "is_private_target", lambda host: (False, "public"))


def test_manual_rss_preview_analyses_without_persisting(tmp_path: Path, monkeypatch) -> None:
    allow_public_manual_url(monkeypatch)
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({"items": [manual_feed_item(1), manual_feed_item(2), manual_feed_item(3)]})
        response = inputs.make(store).subscribe_manual_rss_payload({"url": MANUAL_URL, "dry_run": True})
        assert response["ok"] is True and response["dry_run"] is True
        assert response["title"] == "Show"
        assert response["group_name"] == "手动 RSS"
        assert response["season"] == 1
        assert response["item_count"] == 3
        assert response["samples"][0].startswith("[Group] Show - 01")
        assert len(response["initial_download_plan"]) == 3
        assert response["manual_rss"] == {"requirements": "1080p 简体", "filters": response["manual_rss"]["filters"], "download_existing": True}
        assert store.rss_items() == [] and store.bangumi_items() == []
        assert not any(row[0] == "initial_downloads" for row in inputs.trace)
    finally:
        repository.engine.dispose()


def test_manual_rss_subscribes_and_downloads_existing_episodes(tmp_path: Path, monkeypatch) -> None:
    allow_public_manual_url(monkeypatch)
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({"items": [manual_feed_item(1), manual_feed_item(2), manual_feed_item(3)]})
        response = inputs.make(store).subscribe_manual_rss_payload({
            "url": MANUAL_URL,
            "title": "My Show",
            "group_name": "My Group",
            "season": 2,
        })
        assert response["subscribed"] is True
        assert response["title"] == "My Show"
        assert response["group_name"] == "My Group"
        assert response["season"] == 2
        assert response["initial_downloads"]["submitted_count"] == 3
        rss_rows = store.rss_by_url(MANUAL_URL)
        bangumi_rows = store.bangumi_by_rss(MANUAL_URL)
        assert len(rss_rows) == 1 and len(bangumi_rows) == 1
        assert bangumi_rows[0]["official_title"] == "My Show"
        assert bangumi_rows[0]["group_name"] == "My Group"
        assert bangumi_rows[0]["season"] == 2
        assert bangumi_rows[0]["rss_link"] == MANUAL_URL
        assert bangumi_rows[0]["save_path"].endswith("/Season 2")
        assert any(row[0] == "initial_downloads" for row in inputs.trace)
    finally:
        repository.engine.dispose()


def test_manual_rss_can_skip_existing_episode_downloads(tmp_path: Path, monkeypatch) -> None:
    allow_public_manual_url(monkeypatch)
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({"items": [manual_feed_item(1), manual_feed_item(2)]})
        response = inputs.make(store).subscribe_manual_rss_payload({
            "url": MANUAL_URL,
            "download_existing": False,
        })
        assert response["subscribed"] is True
        assert response["manual_rss"]["download_existing"] is False
        assert len(response["initial_download_plan"]) == 2
        assert "initial_downloads" not in response
        assert "已关闭已有集数下载" in response["message"]
        assert not any(row[0] == "initial_downloads" for row in inputs.trace)
        assert len(store.bangumi_items()) == 1
    finally:
        repository.engine.dispose()


def test_manual_rss_duplicate_url_returns_before_fetch(tmp_path: Path, monkeypatch) -> None:
    allow_public_manual_url(monkeypatch)
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({"existing_rss": {MANUAL_URL: {
            "id": 1_000_000_000,
            "url": MANUAL_URL,
            "official_title": "Old Show",
            "group_name": "Old Group",
            "season": 1,
        }}})
        response = inputs.make(store).subscribe_manual_rss_payload({"url": MANUAL_URL})
        assert response["already_subscribed"] is True
        assert response["subscribed"] is False
        assert response["title"] == "Old Show"
        assert response["rss"]["id"] == 1_000_000_000
        assert not any(row[0] == "feed" for row in inputs.trace)
        assert store.rss_items() == []
    finally:
        repository.engine.dispose()


def test_manual_rss_rejects_private_and_non_http_urls(tmp_path: Path) -> None:
    repository, store = _store(tmp_path)
    try:
        service = LocalInputs().make(store)
        with pytest.raises(ValueError, match="公网"):
            service.subscribe_manual_rss_payload({"url": "http://127.0.0.1/feed"})
        with pytest.raises(ValueError, match="http/https"):
            service.subscribe_manual_rss_payload({"url": "file:///etc/passwd"})
        with pytest.raises(ValueError, match="用户名或密码"):
            service.subscribe_manual_rss_payload({"url": "https://user:pass@example.com/feed"})
    finally:
        repository.engine.dispose()


def test_manual_rss_requires_a_title_when_feed_titles_are_unparseable(tmp_path: Path, monkeypatch) -> None:
    allow_public_manual_url(monkeypatch)
    repository, store = _store(tmp_path)
    try:
        inputs = LocalInputs({"items": [{"name": "", "url": "https://example.test/1", "episode": 1}]})
        with pytest.raises(ValueError, match="作品名"):
            inputs.make(store).subscribe_manual_rss_payload({"url": MANUAL_URL})
        response = inputs.make(store).subscribe_manual_rss_payload({"url": MANUAL_URL, "title": "Manual Title", "dry_run": True})
        assert response["title"] == "Manual Title"
    finally:
        repository.engine.dispose()


def test_runtime_wires_local_submit_and_the_engine(tmp_path, monkeypatch) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        owner = runtime.subscription_service
        monitor = graph_for(runtime)
        assert owner is monitor.subscription_service
        assert owner.local_submit is not None and owner.local_submit.func is save_local_subscription
        assert runtime.subscription_engine.store is runtime.subscription_store
        assert runtime.follow_queue.subscribe.__self__ is owner
        adapter = runtime.job_execution._subscribe.__self__
        assert adapter._subscribe.__self__ is owner and adapter._explain.__self__ is owner
        assert not hasattr(monitor.clients, "ab")
        assert not hasattr(runtime, "_monitor")
        monkeypatch.setattr(
            owner.browse, "mikan_detail_payload", lambda *a, **k: {"existing_subscriptions": [{"name": "existing"}]}
        )
        assert owner.subscribe_mikan_payload({"mikan_bangumi_id": 7, "auto_select": True})["already_subscribed"]
    finally:
        runtime.close()


def test_child_runs_local_workflow_without_ab_or_legacy_modules(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    program = r"""
import sys
from pathlib import Path
from test_subscription_execution_domain import LocalInputs, _payload
from ab_monitor.repositories.state import StateRepository
from ab_monitor.subscriptions.store import SqliteSubscriptionStore
repo=StateRepository(Path(sys.argv[1])/'state.db');repo.initialize()
store=SqliteSubscriptionStore(repo)
inputs=LocalInputs({'sources':[{'name':'Show','episode':2.5}]})
response=inputs.make(store).subscribe_mikan_payload({**_payload(),'dry_run':True})
assert response['initial_download_plan'][0]['episode']==2.5
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
assert 'ab_monitor.integrations.autobangumi' not in sys.modules
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "backend") + os.pathsep + str(ROOT / "tests")
    result = subprocess.run(
        [sys.executable, "-c", program, str(tmp_path)], env=env, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 0, result.stderr


def test_sanitize_filters_accepts_csv_string_and_explicit_empty() -> None:
    from ab_monitor.subscriptions.service import sanitize_filters

    assert sanitize_filters("720p, 繁体, \\d+-\\d+", ["default"]) == ["720p", "繁体", r"\d+-\d+"]
    assert sanitize_filters("", ["default"]) == []
    assert sanitize_filters([], ["default"]) == []
    assert sanitize_filters(None, ["default"]) == ["default"]


def test_filters_from_requirements_respects_accept_720p() -> None:
    from ab_monitor.subscriptions.selection import filters_from_requirements

    derived = filters_from_requirements("1080p 及以上，无 1080p 时 720p 可接受，仅简体", [])
    assert "720p" not in derived
    assert "720" not in derived
    assert "480p" in derived
    assert "CHT" in derived


def test_manual_subscribe_preserves_explicit_traditional_filter_from_csv(tmp_path: Path) -> None:
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.subscriptions.store import SqliteSubscriptionStore

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    store = SqliteSubscriptionStore(repo)
    inputs = LocalInputs({"sources": [{"name": "[Group] Show - 01 [1080p][CHS]", "episode": 1}]})
    response = inputs.make(store).subscribe_mikan_payload(
        {
            **_payload(),
            "auto_select": False,
            "subgroup_id": 1,
            "filters": "720p,繁体,\\d+-\\d+",
            "requirements": "1080p 及以上；有简体中文字幕，繁体中文字幕可接受",
            "dry_run": True,
        }
    )
    assert "繁体" in response["filters"]
    assert "720p" in response["filters"]
