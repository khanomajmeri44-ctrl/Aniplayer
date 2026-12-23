"""Intent, work identity, research sources, ranking and local catalog matches."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import (
    AgentService,
    _all_seasons_requested,
    _explicit_work_constraint,
    _public_url,
)
from agent_test_support import (
    CapturingAI,
    DateALiveMonitor,
    FakeLegacy,
    FakeMonitor,
    ModelMonitor,
    RomanceComedyMonitor,
    ScriptedToolsAI,
    WebModelMonitor,
    _clean_text_for_tools,
    runtime_with_jobs,
)
from job_domain_test_support import build_job_service

import ab_bangumi_monitor as legacy_core
from ab_bangumi_monitor import AppSettingsStore


def test_agent_research_merges_local_mikan_and_bangumi(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor)
    service = AgentService(runtime)  # type: ignore[arg-type]

    intent, mode, warning = service._intent("想看轻音少女")
    result = service._research(intent, "想看轻音少女")

    assert mode == "retrieval_only"
    assert "未执行" in warning
    assert len(result["items"]) == 1
    candidate = result["items"][0]
    assert candidate["locally_available"] is True
    assert candidate["local_bangumi_id"] == 7
    assert candidate["mikan_id"] == 3905
    assert set(candidate["sources"]) == {"local", "mikan", "bangumi"}
    assert result["retrieval_stats"]["query_terms"] >= 1
    assert result["retrieval_stats"]["cloud_candidates"] == 1
    assert result["retrieval_stats"]["local_matches"] == 1
    assert result["retrieval_stats"]["recommended"] == 1


def test_agent_exact_first_season_excludes_sequels_and_specials(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=DateALiveMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]

    result = service._research(
        {"search_terms": ["约会大作战"], "exclude": [], "local_only": False},
        "请找到《约会大作战》第一季，不要 OVA 或其他季度",
    )

    assert [item["bangumi_subject_id"] for item in result["items"]] == [49131]


def test_agent_merges_idless_mikan_entry_into_exact_bangumi_season(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=DateALiveMonitor())
    service = AgentService(runtime)  # type: ignore[arg-type]

    result = service._research(
        {"search_terms": ["约会大作战 第二季"], "exclude": [], "local_only": False},
        "请找到《约会大作战》第二季",
    )

    assert len(result["items"]) == 1
    assert result["items"][0]["bangumi_subject_id"] == 87972
    assert result["items"][0]["mikan_id"] == 298
    assert set(result["items"][0]["sources"]) == {"bangumi", "mikan"}


def test_agent_unquoted_all_seasons_returns_each_main_installment_once(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=DateALiveMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    query = "我想要约会大作战的全季度"

    assert _explicit_work_constraint(query) == ("约会大作战", None)
    assert _all_seasons_requested(query) is True
    intent, mode, _warning = service._intent(query)
    result = service._research(intent, query)
    service._prepare_proposals(result, run_id="run", owner_id="owner")
    payload = service._message_payload(result, "run")

    assert mode == "retrieval_only"
    assert intent["search_terms"][0] == "约会大作战"
    assert result["series_request"] is True
    assert [item["bangumi_subject_id"] for item in result["items"]] == [
        49131,
        87972,
        228254,
        302128,
        389466,
    ]
    assert [item["action"]["label"] for item in result["items"]] == ["下载"] * 5
    assert len(payload["items"]) == 5


def test_agent_intent_uses_conversation_context_and_previous_filters(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = ModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor)
    service = AgentService(runtime)  # type: ignore[arg-type]

    intent, mode, warning = service._intent(
        "再轻松一些，但仍然不要异世界",
        messages=[
            {"role": "user", "content": "想看近五年的校园恋爱番"},
            {"role": "assistant", "content": "上一轮为你整理了候选。"},
            {"role": "user", "content": "再轻松一些，但仍然不要异世界"},
        ],
        previous_intent={"search_terms": ["校园恋爱"], "year_from": 2020},
    )

    assert mode == "json_plan"
    assert warning == ""
    assert intent["search_terms"] == ["校园恋爱"]
    assert intent["exclude"] == ["异世界"]
    rendered = "\n".join(message["content"] for message in monitor.model.messages)
    assert "想看近五年的校园恋爱番" in rendered
    assert "上一轮生效条件" in rendered


def test_agent_intent_parses_status_query_flag(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()

    class StatusIntentAI(CapturingAI):
        def chat_json(self, messages: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            value = super().chat_json(messages, *args, **kwargs)
            value.update({"search_terms": [], "status_query": True, "research_depth": "quick", "conversation_only": True})
            return value

    monitor = ModelMonitor()
    monitor.model = StatusIntentAI()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor)
    service = AgentService(runtime)  # type: ignore[arg-type]

    intent, mode, warning = service._intent(
        "都下好了吗",
        messages=[
            {"role": "user", "content": "从夸克网盘补齐天降之物"},
            {"role": "assistant", "content": "已提交取回任务。"},
            {"role": "user", "content": "都下好了吗"},
        ],
        previous_intent={"search_terms": ["天降之物"], "local_only": False},
    )

    assert mode == "json_plan"
    assert warning == ""
    assert intent["status_query"] is True
    assert intent["conversation_only"] is False
    assert intent["research_depth"] == "quick"


def test_agent_deterministic_follow_up_preserves_previous_search_terms(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor)
    service = AgentService(runtime)  # type: ignore[arg-type]

    intent, mode, _warning = service._intent(
        "更轻松一点",
        messages=[{"role": "user", "content": "想看高分悬疑动画"}],
        previous_intent={"search_terms": ["悬疑动画"], "local_only": False},
    )

    assert mode == "retrieval_only"
    assert "悬疑动画" in intent["search_terms"]


def test_agent_deterministic_follow_up_prioritizes_context_and_new_exclusion(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor())

    intent, mode, _warning = AgentService(runtime)._intent(  # type: ignore[arg-type]
        "再轻松一点，但仍然不要异世界",
        messages=[{"role": "user", "content": "想看近五年的校园恋爱番"}],
        previous_intent={"search_terms": ["校园恋爱"], "exclude": [], "local_only": False},
    )

    assert mode == "retrieval_only"
    assert intent["search_terms"][0] == "校园恋爱"
    assert "异世界" in " ".join(intent["exclude"])


def test_agent_recommendations_are_limited_to_four(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    def add_local(target: dict[str, dict[str, Any]], *_args: Any) -> None:
        for index in range(12):
            target[f"local:{index}"] = {
                "key": f"local:{index}",
                "title": f"候选动画 {index}",
                "confidence": 0.9 - index / 100,
                "rating_score": 8 - index / 100,
                "rating_total": 1000 - index,
                "sources": ["local"],
                "locally_available": True,
                "local_bangumi_id": index + 1,
                "citations": [],
            }

    monkeypatch.setattr(service, "_local_candidates", add_local)
    result = service._research({"search_terms": ["候选"], "local_only": True}, "想看具体候选")

    assert len(result["items"]) == 4
    assert result["retrieval_stats"]["recommended"] == 4


def test_agent_excludes_local_results_and_keeps_primary_genre_consistent(
    tmp_path: Path, monkeypatch: Any
) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    intent, _mode, _warning = service._intent(
        "轻松搞笑，2015年以后，而且本地没有",
        previous_intent={"search_terms": ["恋爱"], "genres": ["恋爱"]},
    )
    assert intent["exclude_local"] is True

    def add_candidates(target: dict[str, dict[str, Any]], _term: str) -> None:
        if target:
            return
        for key, title, local, matched_term in (
            ("local", "本地恋爱喜剧", True, "恋爱"),
            ("romance-one", "恋爱候选一", False, "恋爱"),
            ("comedy", "纯搞笑候选", False, "搞笑"),
            ("romance-two", "恋爱候选二", False, "恋爱"),
        ):
            target[key] = {
                "key": key,
                "title": title,
                "summary": "",
                "confidence": 0.9,
                "rating_score": 7.0,
                "rating_total": 100,
                "sources": ["bangumi", *( ["local"] if local else [])],
                "locally_available": local,
                "local_bangumi_id": 1 if local else None,
                "citations": [],
                "_matched_terms": [matched_term],
            }

    monkeypatch.setattr(service, "_bangumi_candidates", add_candidates)
    monkeypatch.setattr(service, "_mikan_candidates", lambda *_args: None)
    monkeypatch.setattr(service, "_local_candidates", lambda *_args: None)
    result = service._research(
        {
            "search_terms": ["恋爱", "搞笑"],
            "genres": ["恋爱", "搞笑"],
            "local_only": False,
            "exclude_local": True,
        },
        "想看轻松搞笑恋爱番，而且本地没有",
    )

    assert [item["title"] for item in result["items"]] == ["恋爱候选一", "恋爱候选二"]
    assert all("_matched_terms" not in item for item in result["items"])


def test_agent_rejects_private_external_urls() -> None:
    for value in ("http://127.0.0.1/source", "http://[::1]/source", "http://10.220.1.2/file.torrent"):
        try:
            _public_url(value)
        except ValueError as exc:
            assert "禁止读取" in str(exc)
        else:  # pragma: no cover - documents the security invariant
            raise AssertionError(f"private URL accepted: {value}")


def test_agent_external_page_extracts_verified_magnet(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setattr(
        "ab_monitor.services.agent._fetch_public_bytes",
        lambda *_args, **_kwargs: (
            "https://example.com/releases",
            "text/html",
            f"<html><title>测试动画</title><a href='{magnet}'>测试动画 01 1080p CHS</a></html>".encode(),
        ),
    )
    candidates: dict[str, dict[str, Any]] = {}

    stats = service._external_candidates(candidates, ["测试动画"], "请从 https://example.com/releases 查找")

    assert stats == {"pages": 1, "sources": 1}
    candidate = next(iter(candidates.values()))
    assert candidate["sources"] == ["external"]
    assert candidate["_external_sources"][0]["url"] == magnet


def test_agent_source_selection_keeps_best_release_for_each_episode(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    selected = service._select_sources(
        [
            {"kind": "magnet", "url": "magnet:?xt=urn:btih:0000000000000000000000000000000000000001", "label": "测试动画 01 1080p CHT"},
            {"kind": "magnet", "url": "magnet:?xt=urn:btih:0000000000000000000000000000000000000002", "label": "测试动画 01 1080p CHS"},
            {"kind": "magnet", "url": "magnet:?xt=urn:btih:0000000000000000000000000000000000000003", "label": "测试动画 02 1080p CHS"},
        ],
        ["测试动画"],
    )

    assert len(selected) == 2
    assert selected[0]["url"].endswith("0002")
    assert selected[1]["url"].endswith("0003")


def test_agent_archive_source_selection_is_season_strict_and_allows_pack_fallback(
    tmp_path: Path,
) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    rows = [
        {
            "kind": "torrent",
            "url": "https://acg.rip/t/1.torrent",
            "label": "[DBD-Raws][\u7ea6\u4f1a\u5927\u4f5c\u6218 \u7b2c\u4e00\u5b63/Date A Live S1][01-12TV\u5168\u96c6+OAD][1080P][\u7b80\u7e41\u5916\u6302]",
        },
        {
            "kind": "torrent",
            "url": "https://acg.rip/t/2.torrent",
            "label": "[DBD-Raws][\u7ea6\u4f1a\u5927\u4f5c\u6218 \u7b2c\u4e94\u5b63/Date A Live V][01-12][1080P][\u7b80\u7e41\u5916\u6302]",
        },
        {
            "kind": "torrent",
            "url": "https://acg.rip/t/3.torrent",
            "label": "[DBD-Raws][\u5267\u573a\u7248 \u7ea6\u4f1a\u5927\u4f5c\u6218][1080P][\u7b80\u7e41\u5916\u6302]",
        },
    ]

    assert service._select_sources(rows, ["\u7ea6\u4f1a\u5927\u4f5c\u6218"], target_season=1) == []
    selected = service._select_sources(
        rows,
        ["\u7ea6\u4f1a\u5927\u4f5c\u6218"],
        target_season=1,
        allow_collections=True,
    )

    assert [item["url"] for item in selected] == ["https://acg.rip/t/1.torrent"]
    assert service._resource_matches_season("Date A Live V - S05E09 1080P CHS", 1) is False


def test_agent_external_source_requires_the_full_work_title_not_just_season_marker(
    tmp_path: Path,
) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    selected = service._select_sources(
        [
            {
                "kind": "torrent",
                "url": "https://acg.rip/t/wrong.torrent",
                "label": "Katainaka no Ossan, Kensei ni Naru II 06 1080p CHS",
            },
            {
                "kind": "torrent",
                "url": "https://acg.rip/t/right.torrent",
                "label": "\u7ea6\u4f1a\u5927\u4f5c\u6218 \u7b2c\u4e8c\u5b63 / Date A Live II - 06 1080p CHS",
            },
        ],
        ["\u7ea6\u4f1a\u5927\u4f5c\u6218 \u7b2c\u4e8c\u5b63", "\u30c7\u30fc\u30c8\u30fb\u30a2\u30fb\u30e9\u30a4\u30d6II"],
        target_season=2,
    )

    assert [item["url"] for item in selected] == ["https://acg.rip/t/right.torrent"]


def test_agent_source_discovery_uses_configured_sites_before_generic_search(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    monitor.jobs["job"] = {"id": "job", "status": "running"}
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    calls: list[str] = []
    magnet = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    monkeypatch.setattr(service, "_resource_sites", lambda: ["https://first.example/", "https://second.example/"])

    def site_search(site: str, _terms: list[str]) -> list[dict[str, str]]:
        calls.append(site)
        if "second" in site:
            return [{"kind": "magnet", "url": magnet, "label": "测试动画 01 1080p CHS"}]
        return []

    monkeypatch.setattr(service, "_search_resource_site", site_search)
    monkeypatch.setattr(service, "_generic_source_search", lambda _terms: (_ for _ in ()).throw(AssertionError("generic search should not run")))

    source = service._discover_source({"title": "测试动画"}, "job")

    assert source["url"] == magnet
    assert [row["status"] for row in source["_audit"]] == ["checked", "selected"]
    assert calls == ["https://first.example/", "https://second.example/"]


def test_agent_acg_rip_search_pairs_release_title_with_icon_torrent_link(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    html = b"""
      <html><head><title>ACG.RIP</title></head><body><table><tr>
        <td class='title'><a href='/t/309516'>
          [DBD-Raws][Date A Live S1][01-12][1080P][CHS&amp;CHT]
        </a></td>
        <td class='action'><a href='/t/309516.torrent'><i>download</i></a></td>
      </tr></table></body></html>
    """

    monkeypatch.setattr(
        "ab_monitor.services.agent._fetch_public_bytes",
        lambda *_args, **_kwargs: ("https://acg.rip/?term=Date+A+Live", "text/html", html),
    )

    sources = service._sources_from_search_url(
        "https://acg.rip/?term=Date+A+Live",
        ["Date A Live"],
        proxy="",
        follow_details=True,
    )

    assert sources == [
        {
            "kind": "torrent",
            "url": "https://acg.rip/t/309516.torrent",
            "label": "[DBD-Raws][Date A Live S1][01-12][1080P][CHS&CHT]",
            "site": "acg.rip",
        }
    ]


def test_agent_source_discovery_combines_missing_episodes_from_later_sites(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    monitor.jobs["job"] = {"id": "job", "status": "running"}
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service,
        "_resource_sites",
        lambda: ["https://first.example/", "https://second.example/"],
    )

    def site_search(site: str, _terms: list[str]) -> list[dict[str, str]]:
        episode = "01" if "first" in site else "02"
        suffix = "1" if "first" in site else "2"
        return [
            {
                "kind": "magnet",
                "url": f"magnet:?xt=urn:btih:{suffix * 40}",
                "label": f"测试动画 {episode} 1080p CHS",
            }
        ]

    monkeypatch.setattr(service, "_search_resource_site", site_search)
    monkeypatch.setattr(
        service,
        "_generic_source_search",
        lambda _terms: (_ for _ in ()).throw(AssertionError("generic search should not run")),
    )

    result = service._discover_sources({"title": "测试动画"}, "job")

    assert [service._source_episode_key(source) for source in result["sources"]] == ["tv:1", "tv:2"]
    assert [row["status"] for row in result["_audit"]] == ["selected", "selected"]


def test_agent_explicit_page_source_still_passes_quality_gate(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    result = {
        "items": [
            {
                "key": "external:test",
                "title": "测试动画",
                "locally_available": False,
                "sources": ["external"],
                "_external_sources": [
                    {
                        "kind": "magnet",
                        "url": "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567",
                        "label": "测试动画 01 720p RAW",
                    }
                ],
            }
        ]
    }

    service._prepare_proposals(result, run_id="run", owner_id="owner")

    assert result["items"][0]["action"]["type"] == "agent_source_discovery"


def test_agent_source_selection_applies_existing_quality_requirements(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    good = "magnet:?xt=urn:btih:0123456789abcdef0123456789abcdef01234567"
    bad = "magnet:?xt=urn:btih:89abcdef0123456789abcdef0123456789abcdef"

    selected = service._select_source(
        [
            {"kind": "magnet", "url": bad, "label": "测试动画 01 720p RAW"},
            {"kind": "magnet", "url": good, "label": "测试动画 01 1080p CHS"},
        ],
        ["测试动画"],
    )

    assert selected["url"] == good


def test_agent_resource_site_settings_are_ordered_and_reject_private_hosts(tmp_path: Path) -> None:
    store = AppSettingsStore(tmp_path / "settings.json")
    payload = store.update_from_payload(
        {"ai": {"resource_sites": ["https://acg.rip", "https://share.dmhy.org/"]}}
    )

    assert payload["ai"]["resource_sites"] == ["https://acg.rip/", "https://share.dmhy.org/"]
    try:
        store.update_from_payload({"ai": {"resource_sites": ["https://127.0.0.1/"]}})
    except ValueError as exc:
        assert "内网" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("private resource site accepted")


def test_agent_model_web_search_adds_only_validated_public_candidates(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = WebModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr("ab_monitor.services.agent._public_url", lambda value: value)
    candidates: dict[str, dict[str, Any]] = {}

    stats = service._model_web_candidates(candidates, ["测试动画"], "请全网找测试动画")

    assert stats["candidates"] == 1
    candidate = next(iter(candidates.values()))
    assert candidate["title"] == "测试动画"
    assert candidate["sources"] == ["web"]
    assert candidate["citations"][0]["url"] == "https://example.com/anime/test"


def test_agent_research_uses_web_model_for_specific_cloud_request(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = WebModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr("ab_monitor.services.agent._public_url", lambda value: value)

    result = service._research(
        {"search_terms": ["轻松校园恋爱"], "local_only": False},
        "想看近五年已完结、轻松甜的校园恋爱番",
    )

    assert any("web" in item.get("sources", []) for item in result["items"])
    assert result["retrieval_stats"]["recommended"] <= 4


class AsobiMikan:
    def cached_cover_url(self, remote: str, fetch_missing: bool = False) -> str:
        return remote

    def search(self, _term: str) -> dict[str, Any]:
        return {
            "items": [
                {
                    "id": 1673,
                    "title": "来玩游戏吧",
                    "bangumi": {"id": 236020, "name": "あそびあそばせ", "name_cn": "来玩游戏吧", "score": 7.6},
                }
            ]
        }


class AsobiBangumi:
    def search_subject(self, _term: str) -> dict[str, Any]:
        return {
            "data": [
                {
                    "id": 236020,
                    "name": "あそびあそばせ",
                    "name_cn": "来玩游戏吧",
                    "summary": "三名女高中生的休闲游戏日常。",
                    "rating": {"score": 7.6, "total": 2400},
                    "images": {"large": "https://lain.bgm.tv/pic/cover/l/asobi.jpg"},
                },
                {
                    "id": 112451,
                    "name": "魔法遊戯 3D",
                    "name_cn": "魔法游戏 3D",
                    "summary": "飞行机舰队最后的战争。",
                    "rating": {},
                    "images": {},
                },
            ]
        }


class AsobiMonitor(FakeMonitor):
    def __init__(self) -> None:
        super().__init__()
        self.mikan = AsobiMikan()
        self.bgm = AsobiBangumi()

    def status_snapshot(self, *_args: Any) -> dict[str, Any]:
        return {
            "items": [
                {
                    "id": 5,
                    "title": "恶魔高校 D×D HERO",
                    "official_completed": True,
                    "bangumi_tv": {"subject": {"id": 195845, "name": "ハイスクールD×D HERO", "name_cn": "恶魔高校 D×D HERO"}},
                }
            ]
        }


def test_agent_alias_terms_rank_original_title_match_first(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=AsobiMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    query = "帮我添加番剧《游戏3人娘》(Asobi Asobase / あそびあそばせ) 的全部集数"

    intent, _mode, _warning = service._intent(query)

    assert "Asobi Asobase" in intent["search_terms"]
    assert "あそびあそばせ" in intent["search_terms"]

    result = service._research(intent, query)

    top = result["items"][0]
    assert top["bangumi_subject_id"] == 236020
    assert top["mikan_id"] == 1673
    # the exact original-title hit must outrank generic local/noise matches
    assert top["confidence"] >= 0.84
    assert all(
        float(top["confidence"]) >= float(item.get("confidence") or 0)
        for item in result["items"][1:]
    )


def test_score_text_ignores_char_overlap_for_sentence_terms() -> None:
    summary = "三名女高中生的休闲游戏日常喜剧，恋爱元素与搞笑桥段轮番上演。"
    sentence = "帮我找搞笑一点但也要有主线剧情评分不要太低的恋爱喜剧"
    from ab_monitor.services.agent import _score_text

    assert _score_text([sentence], summary) < 0.2
    assert _score_text(["恋爱喜剧"], summary) > 0.5


def test_parse_min_rating_from_common_phrasing() -> None:
    from ab_monitor.services.agent import _parse_min_rating

    assert _parse_min_rating("搞笑一点 但也要有主线剧情 评分不要太低") == 6.5
    assert _parse_min_rating("推荐评分 7.5 分以上的") == 7.5
    assert _parse_min_rating("要高分神作") == 7.5
    assert _parse_min_rating("随便推荐点恋爱喜剧") is None


def test_intent_flags_not_in_library_and_keeps_rating_floor(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    try:
        runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor())
        service = AgentService(runtime)  # type: ignore[arg-type]
        intent, _mode, _warning = service._intent("我想要不在片库里的，评分别太低")
        assert intent["exclude_local"] is True
        assert intent["min_rating"] == 6.5
    finally:
        repository.engine.dispose()


def test_research_enforces_rating_floor_and_fresh_batch_prefix_exclusion(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=RomanceComedyMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]

    result = service._research(
        {"search_terms": ["恋爱喜剧"], "min_rating": 6.5, "exclude": [], "local_only": False},
        "搞笑一点 但也要有主线剧情 评分不要太低",
    )

    titles = [item["title"] for item in result["items"]]
    assert "阿U 第一季" not in titles
    assert "恋爱情结" in titles and "辉夜大小姐想让我告白-超级浪漫-" in titles

    fresh = service._research(
        {
            "search_terms": ["恋爱喜剧"],
            "min_rating": 6.5,
            "exclude": ["辉夜大小姐想让我告白～天才们的恋爱头脑战～"],
            "local_only": False,
        },
        "换一批",
    )
    fresh_titles = [item["title"] for item in fresh["items"]]
    assert "辉夜大小姐想让我告白-超级浪漫-" not in fresh_titles
    assert "恋爱情结" in fresh_titles


def test_agent_local_search_toggle_excludes_library(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = ModelMonitor()
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    monkeypatch.setattr(
        service, "_intent",
        lambda *_args, **_kwargs: (
            {"conversation_only": False, "needs_clarification": False, "local_only": False, "exclude_local": True},
            "fast_plan", "",
        ),
    )
    monkeypatch.setattr(
        service, "_agentic_research",
        lambda *_args, **_kwargs: {"answer": "本轮只看云端。", "items": [], "retrieval_stats": {"tool_calls": {}}},
    )

    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "想看轻音少女",
        action_key="local-search-off",
        local_search=False,
    )
    assert monitor.jobs[queued["job"]["id"]]["payload"]["local_search"] is False
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "completed"
    assert run["intent"]["exclude_local"] is True
    assert run["intent"]["local_only"] is False
    # the local-only fake library item must not be recommended
    assert run["result"]["items"] == []


def test_fallback_magnet_candidates_rank_by_expectation(tmp_path_factory: Any) -> None:
    repository = StateRepository(tmp_path_factory.mktemp("fallback") / "state.db")
    repository.initialize()
    service = AgentService(runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy()))  # type: ignore[arg-type]
    candidates = [
        {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "b" * 40, "label": "冷门番 720p RAW 无字幕"},
        {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "a" * 40, "label": "冷门番 1080p 简体中文字幕"},
        {"kind": "torrent", "url": "https://site.example/t/3.torrent", "label": "完全无关的作品"},
    ]
    fallback = service.fallback_magnet_candidates("冷门番", candidates)
    assert len(fallback) == 2
    # 期望最大: 1080p 简中排最前; 无关作品即使排进来也在后(标题期望低)。
    assert "1080p" in fallback[0]["title"]
    assert fallback[0]["url"].startswith("magnet:?xt=urn:btih:" + "a" * 40)
    assert service.fallback_magnet_candidates("冷门番", []) == []


def test_download_best_release_surfaces_fallback_magnets_when_nothing_usable(tmp_path: Path, monkeypatch: Any) -> None:
    """全部候选未通过本地筛选时: 结果带回期望最大的兜底磁力与夸克转存指引。"""
    import ab_monitor.agents.builtin_tools as bt

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    runtime = runtime_with_jobs(
        repository=repository, monitor=monitor,
        legacy=SimpleNamespace(ab_safe_path_segment=lambda v: v),
    )
    service = AgentService(runtime)  # type: ignore[arg-type]

    def web_search(_query: str) -> list[dict[str, str]]:
        # 有来源, 但全都不满足本地筛选(选源必空)。
        return [
            {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "c" * 40, "label": "完全不同的作品 1080p"},
            {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "d" * 40, "label": "冷门番全集 RAW 无字幕"},
        ]

    monitor.qb.torrents = lambda: []
    monkeypatch.setattr(service, "web_resource_search", web_search)
    tool = bt.DownloadBestReleaseTool(clean)
    context = AgentToolContext(
        runtime=runtime_with_jobs(monitor=SimpleNamespace(qb=monitor.qb, default_downloader_path=lambda: "/downloads")),
        seen={"bangumi": set()}, service=service,
    )
    result = tool.execute({"query": "冷门番"}, context)

    assert result["ok"] is False
    assert result["fallback_magnets"], "失败结果必须带回兜底磁力"
    assert result["fallback_magnets"][0]["url"].startswith("magnet:")
    assert "quark_fetch_download" in str(result.get("guidance"))
    assert monitor.qb.added == []  # 未通过筛选的候选不会真机试种


def test_extract_subject_aliases_handles_string_and_list_infobox() -> None:
    from ab_monitor.agents.builtin_tools import extract_subject_aliases

    subject = {
        "infobox": [
            {"key": "中文名", "value": "葬送的芙莉莲"},
            {"key": "别名", "value": [
                {"v": "葬送のフリーレン"}, {"v": "Frieren"}, {"v": "葬送的芙莉莲"},
                {"v": ""}, {"v": "Sousou no Frieren"},
            ]},
            {"key": "放送开始", "value": "2023-09-29"},
        ]
    }
    # Bangumi 的别名列表本来就常含中文译名, 忠实返回(调用方按需取舍)。
    assert extract_subject_aliases(subject) == ["葬送のフリーレン", "Frieren", "葬送的芙莉莲", "Sousou no Frieren"]
    # 字符串形态
    assert extract_subject_aliases({"infobox": [{"key": "别名", "value": "ロクでなし"}]}) == ["ロクでなし"]
    assert extract_subject_aliases({}) == []
    assert extract_subject_aliases({"infobox": [{"key": "别名", "value": 123}]}) == []


def test_get_bangumi_subject_returns_aliases_for_variant_search(tmp_path: Path) -> None:
    from ab_monitor.agents.builtin_tools import GetBangumiSubjectTool

    subject = {
        "id": 1, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲",
        "images": {}, "rating": {"score": 9.1, "total": 5000},
        "tags": [], "summary": "奇幻旅途",
        "infobox": [{"key": "别名", "value": [{"v": "Frieren"}, {"v": "Sousou no Frieren"}]}],
    }
    monitor = SimpleNamespace(bgm=SimpleNamespace(subject=lambda _id: subject))
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set()}, service=None)
    result = GetBangumiSubjectTool(lambda value, limit=500: str(value or "")[:limit]).execute({"subject_id": 1}, context)
    assert result["subject"]["aliases"] == ["Frieren", "Sousou no Frieren"]


def test_search_resource_site_animetosho_html_adapter(tmp_path: Path, monkeypatch: Any) -> None:
    """animetosho 适配器(search.json 已 404 下线): 走 HTML 搜索页, 尊重配置
    模板的 {query} 占位符, 每行 /view/ 标题配给同行的 torrent/magnet。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    monitor.settings = SimpleNamespace(outbound_proxy="")
    service = AgentService(runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy()))  # type: ignore[arg-type]
    site = "https://animetosho.org/search?q={query}"
    page = (
        "<html><body>"
        '<a href="https://animetosho.org/view/obscure-s01-1080p.n1">冷门番 S01 1080p</a>'
        '<a href="magnet:?xt=urn:btih:' + "a" * 40 + '"></a>'
        '<a href="https://animetosho.org/view/obscure-s01-720p.n2">冷门番 S01 720p</a>'
        '<a href="https://animetosho.org/storage/t/2.torrent"></a>'
        "</body></html>"
    ).encode("utf-8")
    captured: list[str] = []

    def fake_fetch(url: str, **kwargs: Any) -> tuple[str, str, bytes]:
        captured.append(url)
        return url, "text/html", page

    monkeypatch.setattr("ab_monitor.services.agent._fetch_public_bytes", fake_fetch)
    sources = service._search_resource_site(site, ["冷门番"])

    assert len(sources) == 2
    assert sources[0]["kind"] == "magnet" and sources[0]["site"] == "animetosho.org"
    assert sources[0]["label"] == "冷门番 S01 1080p"
    assert sources[1]["kind"] == "torrent" and sources[1]["label"] == "冷门番 S01 720p"
    # 尊重配置模板: {query} 被替换, 不再打已下线的 search.json。
    assert any("animetosho.org/search?q=" in url for url in captured)
    assert not any("search.json" in url for url in captured)


def test_resource_sites_legacy_default_auto_upgrades(tmp_path: Path) -> None:
    """存量设置=老默认三站时自动升级为六站; 管理员自定义过的列表保持不动。"""
    from ab_bangumi_monitor import DEFAULT_RESOURCE_SITES_LEGACY, AppSettingsStore

    store = AppSettingsStore(tmp_path / "settings.json")
    store.data["ai"]["resource_sites"] = list(DEFAULT_RESOURCE_SITES_LEGACY)
    store.save()
    reloaded = AppSettingsStore(tmp_path / "settings.json")
    sites = reloaded.data["ai"]["resource_sites"]
    assert "https://animetosho.org/search?q={query}" in sites
    assert "https://nyaa.si/?f=0&c=0_0&q={query}" in sites
    assert "https://www.tokyotosho.se/search.php?terms={query}" in sites

    custom = AppSettingsStore(tmp_path / "custom.json")
    custom.data["ai"]["resource_sites"] = ["https://my-own-tracker.example/{query}"]
    custom.save()
    reloaded_custom = AppSettingsStore(tmp_path / "custom.json")
    assert reloaded_custom.data["ai"]["resource_sites"] == ["https://my-own-tracker.example/{query}"]


def test_discover_sources_enriches_terms_with_subject_aliases(tmp_path: Path, monkeypatch: Any) -> None:
    """冷门番下载: 检索词并入条目别名(日文名/简称), 各资源站都用别名重试。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    service = AgentService(runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy()))  # type: ignore[arg-type]
    seen_terms: list[list[str]] = []

    def fake_site_search(_site: str, terms: list[str]) -> list[dict[str, str]]:
        seen_terms.append(list(terms))
        return []

    monkeypatch.setattr(service, "_search_resource_site", fake_site_search)
    monkeypatch.setattr(service, "_generic_source_search", lambda _terms: [])
    monitor.jobs["job-x"] = {"id": "job-x", "type": "agent_download", "status": "running"}
    subject = {
        "id": 9, "name": "非常に見つけにくいアニメ",
        "infobox": [{"key": "别名", "value": [{"v": "Hard To Find Anime"}, {"v": "HTFA"}]}],
    }
    monkeypatch.setattr(monitor, "bgm", SimpleNamespace(subject=lambda _id: subject), raising=False)
    proposal = {
        "id": "p1", "owner_id": "owner", "type": "agent_source_discovery",
        "title": "非常难找的动画", "original_title": "",
        "bangumi_subject_id": 9, "state": "queued",
    }
    # 空结果会让 _discover_sources 抛「没有找到合格资源」, 检索词注入才是断言重点。
    with pytest.raises(ValueError):
        service._discover_sources(proposal, "job-x")
    assert seen_terms and seen_terms[0][0] == "非常难找的动画"
    assert "非常に見つけにくいアニメ" in seen_terms[0]
    assert "Hard To Find Anime" in seen_terms[0]
    assert len(seen_terms[0]) <= 4


def test_agent_impossible_rating_does_not_restore_rejected_results(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    service = AgentService(runtime_with_jobs(repository=repository, monitor=RomanceComedyMonitor(), legacy=FakeLegacy()))  # type: ignore[arg-type]
    result = service._research({"search_terms": ["恋爱"], "min_rating": 9.5}, "推荐恋爱动画")
    assert result["items"] == []


def test_quoted_seed_query_routes_and_filters() -> None:
    from ab_monitor.services.agent import _locates_explicit_work, _quoted_work_titles

    # 口味参照措辞 → 自主检索循环
    assert _quoted_work_titles("我喜欢《日常》和《City》，想找氛围相近、适合慢慢看的动画。") == ["日常", "City"]
    assert _locates_explicit_work("我喜欢《日常》，想找氛围相近的动画。", None) is False
    assert _locates_explicit_work("看过《命运石之门》，有同款风格的推荐吗", None) is False
    # 明确找片措辞 → 精确匹配管线
    assert _locates_explicit_work("找《日常》第二季", 2) is True
    assert _locates_explicit_work("把《日常》的全部季度补齐", None) is True
    assert _locates_explicit_work("《日常》在哪里看", None) is True
    # 只有偏好词(好看)而没有关系词时保持历史行为
    assert _locates_explicit_work("《轻音少女》好看吗", None) is True


def test_find_related_bangumi_tool_feeds_evidence() -> None:
    from ab_monitor.agents.builtin_tools import FindRelatedBangumiTool, GetBangumiSubjectTool
    from ab_monitor.agents.contracts import AgentToolContext
    from ab_monitor.agents.recommendations import RecommendationEvidence

    monitor = SimpleNamespace(
        bgm=SimpleNamespace(
            related_subjects=lambda subject_id: [
                # v0_subject_relation 真实行: 无 date 字段
                {"id": 100, "name": "Osomatsu-san", "name_cn": "阿松", "relation": "similar", "images": {"large": "http://img/100.jpg"}},
                {"id": 3210, "name": "日常 ETV", "name_cn": "日常 ETV版", "relation": "extra", "images": {}},
            ],
            subject=lambda subject_id: {
                "id": 100, "name": "Osomatsu-san", "name_cn": "阿松",
                "rating": {"score": 8.1, "total": 2000}, "images": {},
                "tags": [{"name": "搞笑", "count": 900}, {"name": "日常", "count": 700}],
            },
        ),
    )
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()})

    related = FindRelatedBangumiTool(_clean_text_for_tools).execute({"subject_id": 321}, context)
    assert [row["bangumi_subject_id"] for row in related["results"]] == [100, 3210]
    assert "year" not in related["results"][0]
    assert related["results"][0]["relation"] == "similar"
    assert context.seen["bangumi"] == {100, 3210}

    subject = GetBangumiSubjectTool(_clean_text_for_tools).execute({"subject_id": 100}, context)
    assert subject["subject"]["tags"][0]["name"] == "搞笑"
    assert subject["subject"]["rating"] == 8.1

    evidence = RecommendationEvidence()
    evidence.record("find_related_bangumi", related)
    evidence.record("get_bangumi_subject", subject)
    resolved = evidence.resolve({"bangumi_subject_id": 100, "reason": "同样是日常系搞笑"})
    assert resolved is not None
    assert resolved["title"] == "阿松"
    assert resolved["rating_score"] == 8.1
    assert resolved["sources"] == ["bangumi"]
    assert resolved["citations"][0]["url"].endswith("/subject/100")


def test_taste_profile_compacts_library_snapshot(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    items = [
        {
            "id": index,
            "title": f"动画 {index}",
            "official_completed": index % 2 == 0,
            "bangumi_tv": {"subject": {"id": 9000 + index, "date": "2020-04-01", "rating": {"score": 7.5}}},
        }
        for index in range(30)
    ]
    monitor = SimpleNamespace(status_snapshot=lambda *_args: {"items": items})
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    profile = service._taste_profile()
    assert profile["library_size"] == 24
    first = profile["items"][0]
    assert first == {"title": "动画 0", "bangumi_subject_id": 9000, "year": "2020", "rating": 7.5, "completed": True}


def test_similarity_seed_query_goes_autonomous_and_blocks_seeds(tmp_path: Path) -> None:
    class SeedAwareAI(ScriptedToolsAI):
        """Round 1: expand the seed via related subjects; then verify and answer."""

        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__(final_payload)
            self.rounds = 0
            self.first_user_message = ""

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            # 相关作品行不带评分; 这里不设评分下限, 避免把未核实详情的候选挡掉。
            return {
                "search_terms": ["日常"],
                "genres": [],
                "exclude": [],
                "min_rating": None,
                "local_only": False,
                "exclude_local": False,
                "conversation_only": False,
                "needs_clarification": False,
            }

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                self.rounds += 1
                if self.rounds == 1:
                    self.first_user_message = str(messages[1].get("content") or "")
                    return {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "call-related",
                            "type": "function",
                            "function": {"name": "find_related_bangumi", "arguments": json.dumps({"subject_id": 321})},
                        }],
                    }
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"call-verify-{self.rounds}",
                        "type": "function",
                        "function": {"name": "get_bangumi_subject", "arguments": json.dumps({"subject_id": 100})},
                    }],
                }
            return {"role": "assistant", "content": json.dumps(self.final_payload, ensure_ascii=False)}

    class SeedLibraryMonitor(RomanceComedyMonitor):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__()
            self.model = SeedAwareAI(final_payload)
            self.bgm = SimpleNamespace(
                search_subject=self.bgm.search_subject,
                related_subjects=lambda subject_id: [
                    {"id": 100, "name": "Osomatsu-san", "name_cn": "阿松", "relation": "similar", "date": "2015-10-05", "images": {}},
                    {"id": 3210, "name": "日常 ETV", "name_cn": "日常 ETV版", "relation": "extra", "date": "2012-01-01", "images": {}},
                    {"id": 200, "name": "Daily Lives of High School Boys", "name_cn": "男子高中生的日常", "relation": "similar", "date": "2012-01-05", "images": {}},
                ],
                subject=lambda subject_id: {
                    "id": 100, "name": "Osomatsu-san", "name_cn": "阿松",
                    "rating": {"score": 8.1, "total": 2000}, "images": {},
                    "tags": [{"name": "搞笑", "count": 900}],
                    "summary": "六胞胎的日常搞笑。",
                },
            )

        def ai_client(self) -> SeedAwareAI:
            return self.model

        def status_snapshot(self, *_args: Any) -> dict[str, Any]:
            return {"items": [{
                "id": 7,
                "title": "日常",
                "official_completed": True,
                "bangumi_tv": {"subject": {"id": 321, "date": "2011-04-03", "rating": {"score": 8.5}}},
            }]}

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {
        "answer": "阿松和男子高中生的日常与《日常》一样是日常系搞笑。",
        "items": [
            {"title": "阿松", "original_title": "Osomatsu-san", "year": 2015, "rating": 8.1, "bangumi_subject_id": 100, "reason": "同样是日常系搞笑，标签有搞笑"},
            {"title": "男子高中生的日常", "original_title": "Daily Lives of High School Boys", "year": 2012, "rating": 8.2, "bangumi_subject_id": 200, "reason": "短剧式日常搞笑"},
            {"title": "日常 ETV版", "original_title": "日常 ETV", "year": 2012, "rating": 8.4, "bangumi_subject_id": 3210, "reason": "同一作品的其他版本"},
            {"title": "日常", "original_title": "nichijou", "year": 2011, "rating": 8.5, "bangumi_subject_id": 321, "reason": "种子本身"},
        ],
    }
    monitor = SeedLibraryMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue(
        {"id": "owner", "username": "owner"},
        "我喜欢《日常》和《City》，想找氛围相近、适合慢慢看的动画。",
        action_key="seed-similarity-1",
    )
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None
    assert run["status"] == "completed"
    # 书名号口味参照不再被当作找片约束, 必须走自主检索循环
    assert "autonomous" in str(run.get("mode"))
    # 口味种子与片库档案注入了模型上下文
    assert "口味种子" in monitor.model.first_user_message
    assert "日常" in monitor.model.first_user_message
    assert "用户片库" in monitor.model.first_user_message
    # 新颖性护栏: 种子本体与同系列变体被拦截, 相似新作品保留
    titles = [item["title"] for item in run["result"]["items"]]
    assert "阿松" in titles and "男子高中生的日常" in titles
    assert all(not title.startswith("日常") for title in titles)


def test_llm_intent_routes_calendar_query_to_autonomous_loop(tmp_path: Path, monkeypatch: Any) -> None:
    """The LLM plan, not a server keyword override, decides clarification."""

    class CalendarPlanAI(ScriptedToolsAI):
        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": ["新番"], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False,
                "needs_clarification": False,
                "clarifying_question": "",
                "completed": False,
            }

    class CalendarMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = CalendarPlanAI({})

        def ai_client(self) -> CalendarPlanAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=CalendarMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    intent, _mode, _warning = service._intent("这季度星期三都在放送哪些新番？简单列几部")
    assert intent["needs_clarification"] is False
    assert intent["clarifying_question"] == ""

    # completed 布尔是排期查询的附带输出, 不得阻断自主检索循环。
    monkeypatch.setattr(
        service, "_agentic_research",
        lambda *_args, **_kwargs: {"answer": "星期三放送的几部新番如下。", "items": [], "retrieval_stats": {"tool_calls": {"browse_airing_calendar": 1}}},
    )
    queued = service.enqueue({"id": "owner", "username": "owner"}, "这季度星期三都在放送哪些新番？简单列几部", action_key="calendar-route-1")
    service.run_job(queued["job"]["id"])
    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    assert "autonomous" in str(run.get("mode"))


def test_variant_title_matcher_and_explicit_junk_cleanup(tmp_path: Path) -> None:
    from ab_monitor.services.agent import (
        _explicit_work_aliases,
        _title_matches,
        _variant_title_close,
    )

    # 异体字漂移: 拉/菈 视为同一作品; 无关标题不放过。
    assert _variant_title_close("再见菈菈", "再见拉拉") is True
    assert _variant_title_close("迷糊餐厅", "泽塔达尔编年史") is False
    assert _title_matches(["再见菈菈", "さよならララ"], "再见，拉拉") is True
    assert _title_matches(["迷糊餐厅working"], "泽塔达尔编年史xyzq") is False
    # 括号别名是合法匹配目标。
    aliases = _explicit_work_aliases("帮我添加番剧《游戏3人娘》(Asobi Asobase / あそびあそばせ) 的全部集数")
    assert aliases[0] == "游戏3人娘"
    assert "Asobi Asobase" in aliases and "あそびあそばせ" in aliases

    # 定位类请求查无此作: 模糊噪声候选必须清空, 不许挂在"查无此番"的回答下。
    class JunkMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.bgm = SimpleNamespace(
                search_subject=lambda _term: {"data": [
                    {"id": 4255, "name": "WORKING!!", "name_cn": "迷糊餐厅",
                     "summary": "餐厅喜剧。", "rating": {"score": 7.8, "total": 3000}, "images": {}},
                ]},
            )

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=JunkMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    result = service._research(
        {"search_terms": ["泽塔达尔编年史xyzq"], "exclude": [], "local_only": False},
        "我想看《泽塔达尔编年史xyzq》",
    )
    assert result["items"] == []


def test_triage_with_named_show_routes_to_autonomous_loop(tmp_path: Path) -> None:
    """生产实测: "帮我检查《欺诈游戏》的下载"曾被显式标题路由劫走, 模型只能
    回答"看不到任务详情"。体检类请求点名作品必须进自主循环调体检工具。"""

    class TriageAI(ScriptedToolsAI):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__(final_payload)

        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": [], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False,
                "needs_clarification": True,
                "clarifying_question": "你想为哪部作品换资源？",
                "completed": False,
            }

        def chat_tools(self, messages: Any, tools: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            if tools:
                return {"role": "assistant", "content": "", "tool_calls": [{
                    "id": "call-triage", "type": "function",
                    "function": {"name": "list_download_issues", "arguments": json.dumps({})},
                }]}
            return {"role": "assistant", "content": json.dumps(self.final_payload, ensure_ascii=False)}

    class TriageMonitor(RomanceComedyMonitor):
        def __init__(self, final_payload: dict[str, Any]) -> None:
            super().__init__()
            self.model = TriageAI(final_payload)

        def ai_client(self) -> TriageAI:
            return self.model

        def status_snapshot(self, *_args: Any) -> dict[str, Any]:
            return {"items": [{
                "id": 7, "title": "欺诈游戏",
                "episode_statuses": [
                    {"episode": 22, "status": "missing", "can_retry_download": True,
                     "retry_torrent_id": 88, "retry_source_url": "https://example.test/e22.torrent", "retry_source_hash": "c" * 40},
                ],
            }]}

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    final = {
        "answer": "第 22 集是死种但存在已核验补源，可以自动修复。",
        "items": [],
        "fixes": [{"bangumi_id": 7, "episode": 22, "title": "欺诈游戏", "reason": "缺集且有补源"}],
    }
    monitor = TriageMonitor(final)
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    queued = service.enqueue({"id": "owner", "username": "owner"}, "帮我检查《欺诈游戏》的下载，第 22 集死了的话能自动修复吗？", action_key="triage-route-1")
    service.run_job(queued["job"]["id"])

    run = service.get_run(queued["run"]["id"], "owner")
    assert run is not None and run["status"] == "completed"
    # 体检请求带书名号也要进自主循环(工具被真实调用)
    assert "autonomous" in str(run.get("mode"))
    assert (run["result"]["retrieval_stats"]["tool_calls"] or {}).get("list_download_issues") == 1
    # 可修复集生成修复提案, 而不是被澄清或回退管线吞掉
    fixes = run["result"]["fixes"]
    assert len(fixes) == 1 and fixes[0]["episode"] == 22
    assert fixes[0]["action"]["type"] == "agent_retry_download"


def test_completed_marker_trusts_llm_plan(tmp_path: Path) -> None:
    """语义条件由意图模型决定; 服务端不再用关键词覆盖模型输出。

    「已完结」的解析责任在模型: prompt 明确要求按用户措辞输出 completed,
    模型仍返回 null 时按其判断执行, 不再由关键词规则强行改写。
    """

    class ForgetfulAI(ScriptedToolsAI):
        def chat_json(self, _messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            return {
                "search_terms": ["治愈番"], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
                "completed": None,
            }

    class QuietMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = ForgetfulAI({})

        def ai_client(self) -> ForgetfulAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=QuietMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    intent, _mode, _warning = service._intent("推荐已完结的治愈番")
    assert intent["completed"] is None


def test_previous_titles_are_llm_context_not_forced_excludes(tmp_path: Path) -> None:
    """「换一批」的上一轮标题交给模型判断, 服务端不直接写入 exclude。"""
    captured: dict[str, Any] = {}

    class CaptureAI(ScriptedToolsAI):
        def chat_json(self, messages: Any, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            captured["messages"] = messages
            return {
                "search_terms": ["治愈番"], "genres": [], "exclude": [], "min_rating": None,
                "local_only": False, "exclude_local": False,
                "conversation_only": False, "needs_clarification": False,
            }

    class CaptureMonitor(RomanceComedyMonitor):
        def __init__(self) -> None:
            super().__init__()
            self.model = CaptureAI({})

        def ai_client(self) -> CaptureAI:
            return self.model

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=CaptureMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    intent, _mode, _warning = service._intent(
        "换一批",
        previous_titles=["辉夜大小姐想让我告白-超级浪漫-"],
    )
    assert intent["exclude"] == []
    rendered = json.dumps(captured["messages"], ensure_ascii=False)
    assert "上一轮推荐结果标题" in rendered
    assert "辉夜大小姐想让我告白-超级浪漫-" in rendered


class NisekoiLibraryMonitor(FakeMonitor):
    """生产快照重放: AB 把第二季录成冒号结尾标题, 条目无季号, 任务名只有「伪恋」。

    S1/S2 在 AB 快照里都是 0 集可播(生产实测); S1 的文件在 NAS 发布目录,
    只有媒体库能看到。
    """

    def __init__(self) -> None:
        super().__init__()
        self.bgm = SimpleNamespace(
            search_subject=lambda _term: {
                "data": [
                    {"id": 74628, "name": "ニセコイ", "name_cn": "伪恋", "date": "2013-01-12", "rating": {"score": 7.4, "total": 5000}, "images": {}},
                    {"id": 114758, "name": "ニセコイ:", "name_cn": "伪恋：", "date": "2015-04-10", "rating": {"score": 7.6, "total": 4000}, "images": {}},
                    {"id": 999999, "name": "ニセコイ 剧场版", "name_cn": "伪恋 剧场版", "date": "2018-12-21", "rating": {"score": 7.0, "total": 900}, "images": {}},
                ]
            },
            related_subjects=lambda _sid: [],
            subject=lambda _sid: {},
        )
        self.mikan = SimpleNamespace(
            search=lambda _term: {"items": []},
            cached_cover_url=lambda remote, fetch_missing=False: remote,
        )
        # S2 的 qB 任务(生产形态): 任务名只有「伪恋」, pausedDL 0%。
        self.qb = SimpleNamespace(
            torrents=lambda: [
                {"name": "【KNA字幕组】【伪恋: nisekoi:】[第01话][1920x1080][X264 Hi10P MKV][繁体外挂]", "state": "pausedDL", "progress": 0.0, "dlspeed": 0},
            ],
        )
        self.jobs_payload = lambda user: {"jobs": []}

    def status_snapshot(self, *_args: Any) -> dict[str, Any]:
        def entry(ab_id: int, title: str, subject_id: int, name: str, name_cn: str, save_path: str, statuses: list[dict[str, Any]]) -> dict[str, Any]:
            return {
                "id": ab_id,
                "title": title,
                "raw_title": title,
                "season": 1,
                "status": "missing",
                "save_path": save_path,
                "bangumi_tv": {"subject": {"id": subject_id, "name": name, "name_cn": name_cn, "summary": "", "air_date": "", "rating": {}, "images": {}}},
                "episode_statuses": statuses,
            }

        return {"items": [
            entry(50, "伪恋", 74628, "ニセコイ", "伪恋", "/downloads/伪恋/Season 1", [
                {"episode": 1, "status": "complete", "playable": True, "local_files": 1},
            ]),
            entry(52, "伪恋：", 114758, "ニセコイ:", "伪恋：", "/downloads/伪恋：/Season 1", [
                {"episode": n, "status": "missing", "playable": False, "local_files": 0}
                for n in range(1, 13)
            ]),
            entry(60, "伪恋 剧场版", 999999, "ニセコイ 剧场版", "伪恋 剧场版", "/downloads/伪恋 剧场版", [
                {"episode": 1, "status": "missing", "playable": False, "local_files": 0},
            ]),
        ]}


class FakeMediaLibraryRepository:
    """subject 74628 有 20 集可播(S1, NAS 文件), 114758 一集都没有(S2)。"""

    def __init__(self) -> None:
        self.items = [
            {"id": 85, "bangumi_subject_id": 74628, "season": 1, "available": True},
            {"id": 90, "bangumi_subject_id": 114758, "season": 1, "available": True},
        ]
        self.files = {
            85: [{"episode": n, "episode_kind": "tv"} for n in range(1, 21)],
            90: [],
        }

    def list_items(self, *, available_only: bool = True, include_path: bool = True) -> list[dict[str, Any]]:
        return [dict(row) for row in self.items]

    def files_for_item(self, item_id: int, *, available_only: bool = True, include_path: bool = True) -> list[dict[str, Any]]:
        return [dict(row) for row in self.files.get(item_id, [])]


def test_agent_exact_season_accepts_unnumbered_library_entries(tmp_path: Path) -> None:
    """「我想看伪恋第二季」必须认出 AB 冒号续作订阅, 但不得谎称可直接观看。

    生产快照里第二季订阅标题是冒号结尾的「伪恋:」(无季号), 旧季号硬门禁
    (candidate_season == 2)把它连同剧场版一起淘汰, 只剩网页候选, 答案变成
    「尚未在本地片库」并引导重复下载; 但快照命中也不等于可播放——S2 是
    0% 进度、0 集可播, 必须如实说「已订阅, 尚无可播集数」并带出下载队列状态。
    """
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(
        repository=repository,
        monitor=NisekoiLibraryMonitor(),
        media_library=SimpleNamespace(repository=FakeMediaLibraryRepository()),
        legacy=legacy_core,
    )
    service = AgentService(runtime)  # type: ignore[arg-type]

    result = service._research(
        {"search_terms": ["伪恋", "伪恋第二季"], "exclude": [], "local_only": False},
        "我想看伪恋第二季",
    )
    subjects = {item["bangumi_subject_id"] for item in result["items"]}
    assert 114758 in subjects
    assert 999999 not in subjects

    season_entry = next(item for item in result["items"] if item["bangumi_subject_id"] == 114758)
    # 已订阅但 0% 下载、0 集可播: 不能标记为可播放。
    assert season_entry["locally_available"] is False
    assert "已订阅" in season_entry["local_note"]
    first_season = next(item for item in result["items"] if item["bangumi_subject_id"] == 74628)
    # S1 的文件在 NAS 发布目录(AB 快照不可见), 只有媒体库能证明可播。
    assert first_season["locally_available"] is True
    assert "本地可播 20 集" in first_season["local_note"]

    service._annotate_active_downloads(
        result["items"],
        owner_id="owner",
    )
    assert season_entry.get("downloading") is True
    assert "已暂停" in season_entry.get("download_note", "")

    service._prepare_proposals(result, run_id="run", owner_id="owner")
    assert season_entry.get("action") is None
    assert first_season.get("action") is None


def test_annotation_matches_seasonless_task_names(tmp_path: Path) -> None:
    """任务名只有「伪恋」不含「第二季」全串时, 基础名匹配必须命中。"""
    monitor = SimpleNamespace(
        qb=SimpleNamespace(torrents=lambda: [
            {"name": "【KNA字幕组】【伪恋: nisekoi:】[第01话][1920x1080][X264 Hi10P MKV][繁体外挂]", "state": "pausedDL", "progress": 0.0, "dlspeed": 0},
        ]),
        jobs_payload=lambda user: {"jobs": []},
    )
    service = AgentService(runtime_with_jobs(monitor=monitor, repository=object(), jobs=build_job_service()))  # type: ignore[arg-type]
    items = [{"key": "bangumi:114758", "title": "伪恋 第二季", "original_title": "ニセコイ:", "locally_available": True}]
    service._annotate_active_downloads(items, owner_id="owner")
    assert items[0]["downloading"] is True
    assert "已暂停" in items[0]["download_note"]


def test_library_tools_report_playable_episodes_not_just_membership() -> None:
    """片库列表必须暴露可播集数: 订阅里有条目不等于可以直接观看(伪恋: 0/12)。"""
    from ab_monitor.agents.builtin_tools import ListSubscriptionsTool, SearchLocalLibraryTool

    monitor = SimpleNamespace(status_snapshot=lambda: {"items": [{
        "id": 52, "title": "伪恋：", "status": "missing",
        "episode_statuses": [
            {"episode": 1, "status": "missing", "playable": False, "local_files": 0},
            {"episode": 2, "status": "downloading", "playable": False, "local_files": 0},
        ],
        "bangumi_tv": {"subject": {"id": 114758, "name": "ニセコイ:", "name_cn": "伪恋：", "summary": "", "rating": {}, "images": {}}},
    }]})
    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    normalized = lambda value: str(value or "").lower()  # noqa: E731
    context = AgentToolContext(runtime=runtime_with_jobs(monitor=monitor), seen={"bangumi": set(), "mikan": set(), "local": set()})

    search_result = SearchLocalLibraryTool(clean, normalized).execute({"query": "伪恋"}, context)
    assert search_result["results"][0]["playable_episodes"] == 0

    subs_result = ListSubscriptionsTool(clean).execute({}, context)
    row = subs_result["results"][0]
    assert row["total_episodes"] == 2
    assert row["local_episodes"] == 1
    assert row["playable_episodes"] == 0


def test_media_playability_batches_files_for_items() -> None:
    batch_calls: list[list[int]] = []

    repository = SimpleNamespace(
        list_items=lambda **_kwargs: [
            {"id": 10, "title": "伪恋 第二季", "bangumi_subject_id": 1},
            {"id": 11, "title": "伪恋 第二季 OVA", "bangumi_subject_id": 1},
        ],
        files_for_items=lambda ids: (
            batch_calls.append(list(ids))
            or {
                10: [
                    {"episode_kind": "tv", "episode": 1},
                    {"episode_kind": "tv", "episode": 2},
                ],
                11: [
                    {"episode_kind": "tv", "episode": 1},
                    {"episode_kind": "tv", "episode": 3},
                ],
            }
        ),
    )
    service = AgentService(
        runtime_with_jobs(
            monitor=SimpleNamespace(qb=SimpleNamespace(torrents=lambda: [])),
            repository=object(),
            jobs=build_job_service(),
            media_library=SimpleNamespace(repository=repository),
        )
    )  # type: ignore[arg-type]

    index = service._media_items_by_subject()
    assert len(index[1]) == 2
    files = service._files_for_media_items(index[1])
    assert batch_calls == [[10, 11]]
    assert service._playable_episode_count(index[1], files_by_item=files) == 4
    playable, note = service._local_playability({"episode_statuses": []}, 1, index, files_by_item=files)
    assert playable == 4
    assert note == "本地可播 4 集"


def test_local_playability_falls_back_to_local_media_item_id() -> None:
    repository = SimpleNamespace(
        list_items=lambda **_kwargs: [],
        files_for_items=lambda _ids: {},
        files_for_item=lambda _item_id, **_kwargs: [
            {"episode_kind": "tv", "episode": number} for number in range(1, 15)
        ],
    )
    service = AgentService(
        runtime_with_jobs(
            monitor=SimpleNamespace(qb=SimpleNamespace(torrents=lambda: [])),
            repository=object(),
            jobs=build_job_service(),
            media_library=SimpleNamespace(repository=repository),
        )
    )  # type: ignore[arg-type]

    # 本地媒体条目可能没有 bangumi_subject_id, 不在 subject 索引里;
    # 但文件仍可按 media item id 读取, 不能误报「暂无可播放的集数」。
    playable, note = service._local_playability(
        {"id": 1000000289, "episode_statuses": []}, 2617, {}, files_by_item={}
    )
    assert playable == 14
    assert note == "本地可播 14 集"


def test_browse_media_files_reads_real_files_under_media_root(tmp_path) -> None:
    from ab_monitor.agents.builtin_tools import BrowseMediaFilesTool

    root = tmp_path / "media"
    show = root / "そらのおとしもの" / "Season 1"
    show.mkdir(parents=True)
    (show / "E01.mkv").write_bytes(b"x" * 10)
    (show / "E02.mkv").write_bytes(b"x" * 20)
    (show / "SP1.mkv").write_bytes(b"x" * 5)
    (show / "cover.jpg").write_bytes(b"x")
    repository = SimpleNamespace(
        list_roots=lambda **_kwargs: [
            {"id": 1, "name": "主媒体目录", "host_path": str(root), "is_primary": True, "enabled": True},
        ],
        list_items=lambda **_kwargs: [
            {
                "id": 10, "root_id": 1, "title": "天降之物", "original_title": "そらのおとしもの",
                "normalized_title": "天降之物", "folder_name": "そらのおとしもの",
                "relative_path": "そらのおとしもの",
            },
        ],
    )
    context = AgentToolContext(
        runtime=SimpleNamespace(media_library=SimpleNamespace(repository=repository)),
        seen={"bangumi": set(), "mikan": set(), "local": set()},
    )
    tool = BrowseMediaFilesTool(lambda value, limit=500: str(value or "").strip()[:limit])
    payload = tool.execute({"title": "天降之物", "depth": 2}, context)

    assert payload["ok"] is True
    assert payload["folder"] == "そらのおとしもの"
    assert payload["video_count"] == 3
    assert payload["episode_numbers"] == [1, 2]
    assert payload["special_numbers"] == [1]
    assert payload["other_files"] == 1
    assert payload["total_size"] == 35
    assert all(not str(row["relative"]).startswith("/") for row in payload["files"])
    assert "host_path" not in json.dumps(payload, ensure_ascii=False)

    escaped = tool.execute({"path": "../outside"}, context)
    assert escaped["ok"] is False
    absolute = tool.execute({"path": "/etc"}, context)
    assert absolute["ok"] is False
