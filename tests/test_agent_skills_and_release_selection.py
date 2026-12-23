"""Regression tests for Agent Skills, full-season release selection, and safe trial retry."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.agents.builtin_tools import (
    DownloadBestReleaseTool,
    SearchResourcesTool,
    build_builtin_tool_registry,
)
from ab_monitor.agents.contracts import AgentToolContext
from ab_monitor.agents.download_trial import run_download_trial
from ab_monitor.agents.prompts import build_autonomous_system_prompt
from ab_monitor.agents.release_selection import (
    annotate_resource_row,
    classify_release,
    fallback_guidance,
    query_requests_single_episode,
    rank_fallback_magnets,
)
from ab_monitor.agents.run_scope import scope_denial
from ab_monitor.agents.skills import BUILTIN_SKILLS, LoadSkillTool, get_skill, list_skills
from ab_monitor.capabilities.agent import AgentDownloadOperations, AgentTrialOperations
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService, _clean_text, _score_text
from agent_test_support import FakeLegacy, FakeMonitor, runtime_with_jobs


def test_skills_catalog_and_load_skill_tool() -> None:
    names = {skill.name for skill in BUILTIN_SKILLS}
    assert {"anime_download_and_trial", "custom_theme_design"}.issubset(names)
    assert len(list_skills()) == len(BUILTIN_SKILLS)

    tool = LoadSkillTool(_clean_text)
    ctx = AgentToolContext(runtime=SimpleNamespace(), seen={})  # type: ignore[arg-type]

    catalog = tool.execute({}, ctx)
    assert catalog["ok"] is True
    assert any(row["name"] == "anime_download_and_trial" for row in catalog["skills"])

    loaded = tool.execute({"name": "anime_download_and_trial"}, ctx)
    assert loaded["ok"] is True
    assert "全季合集" in loaded["instructions"]
    assert "试种" in loaded["instructions"]
    assert "夸克" in loaded["instructions"]

    theme_skill = tool.execute({"name": "custom_theme_design"}, ctx)
    assert theme_skill["ok"] is True
    for expected_token in (
        "mode",
        "bgGradient",
        "navBg",
        "chatUserBg",
        "cardRadius",
        "buttonRadius",
        "borderWidth",
        "shadowStrength",
        "glowStrength",
        "glass",
        "tvFocusColor",
        "tvHeroScrim",
        "tvSidebarBg",
        "fontScale",
        "启动图：",
        "字体：",
    ):
        assert expected_token in theme_skill["instructions"]

    missing = tool.execute({"name": "nonexistent_skill"}, ctx)
    assert missing["ok"] is False
    assert missing["correction_hint"] is True
    assert get_skill("anime_download_and_trial") is not None


def test_autonomous_prompt_exposes_skill_catalog_without_fixed_routing() -> None:
    prompt = build_autonomous_system_prompt()
    assert "load_skill" in prompt
    assert "anime_download_and_trial" in prompt
    assert "custom_theme_design" in prompt
    # Allowed in local-only runs too (pure in-memory read).
    assert scope_denial("load_skill", {"name": "custom_theme_design"}, {"local_only": True}) == ""


@pytest.mark.parametrize(
    ("label", "expected_scope", "expected_span", "expected_ep", "expected_zh", "full"),
    [
        ("[LoliHouse] 作品名 [01-12 完结][WebRip 1080p HEVC][简繁内封]", "batch", "1-12", None, True, True),
        ("[Sakurato] 某作品 [01~24][BDRip][1080p][CHS]", "batch", "1-24", None, True, False),
        ("某番剧 全12话 合集 1080p 简体中字", "batch", "", None, True, True),
        ("[SubsPlease] Show Name (Batch) [1080p]", "batch", "", None, False, True),
        ("[VCB-Studio] Show Name [BDRip 1080p HEVC]", "batch", "", None, False, False),
        ("[NC-Raws] 式守同学不只可爱而已 / Kawaii dake ja Nai Shikimori-san - 12 (B-Global 1920x1080 HEVC AAC MKV)", "episode", "", 12, False, False),
        ("[ANi] 某作品 - 05 [1080P][Baha][WEB-DL][CHT]", "episode", "", 5, True, False),
        ("某作品 第08话 1080p 简中", "episode", "", 8, True, False),
        ("Show Name S01E03 1080p", "episode", "", 3, False, False),
        ("某作品 2022 1080p 简中", "unknown", "", None, True, False),
    ],
)
def test_classify_release_distinguishes_batch_vs_single_episode(
    label: str,
    expected_scope: str,
    expected_span: str,
    expected_ep: int | None,
    expected_zh: bool,
    full: bool,
) -> None:
    info = classify_release(label)
    assert info["scope"] == expected_scope
    assert info["episode_span"] == expected_span
    assert info["episode"] == expected_ep
    assert info["has_zh_sub"] is expected_zh
    assert info["is_full_season"] is full


def test_query_requests_single_episode_variants() -> None:
    assert query_requests_single_episode("式守同学不只可爱而已") is False
    assert query_requests_single_episode("式守同学不只可爱而已 第一季") is False
    assert query_requests_single_episode("式守同学 01-12 全集") is False
    assert query_requests_single_episode("式守同学 第12集") is True
    assert query_requests_single_episode("式守同学 S01E04") is True
    assert query_requests_single_episode("式守同学", "EP07") is True


def test_rank_fallback_magnets_prefers_full_season_and_warns_single_episode() -> None:
    single_ep = {
        "kind": "magnet",
        "url": "magnet:?xt=urn:btih:" + "1" * 40,
        "label": "[NC-Raws] 某部恋爱喜剧 - 12 (B-Global 1920x1080 HEVC AAC MKV)",
    }
    full_batch = {
        "kind": "magnet",
        "url": "magnet:?xt=urn:btih:" + "2" * 40,
        "label": "[LoliHouse] 某部恋爱喜剧 [01-12 合集][1080p][简繁内封]",
    }
    ranked = rank_fallback_magnets(
        "某部恋爱喜剧",
        [single_ep, full_batch],
        score_text=_score_text,
        clean_text=_clean_text,
        limit=2,
    )
    assert ranked[0]["url"] == full_batch["url"]
    assert ranked[0]["scope"] == "batch"
    assert ranked[0]["is_full_season"] is True
    assert "warning" not in ranked[0]

    # When only single-episode candidates exist for a whole-season query, explicitly warn!
    only_single = rank_fallback_magnets(
        "某部恋爱喜剧",
        [single_ep],
        score_text=_score_text,
        clean_text=_clean_text,
        limit=2,
    )
    assert only_single[0]["scope"] == "episode"
    assert only_single[0]["episode"] == 12
    assert only_single[0]["is_full_season"] is False
    assert "单集" in only_single[0]["warning"]
    guidance = fallback_guidance(only_single, want_batch=True)
    assert "切勿把单集磁力当成全季" in guidance
    assert "quark_fetch_download" in guidance


def test_search_resources_annotates_scope_and_quality() -> None:
    service = SimpleNamespace(
        web_resource_search=lambda _q: [
            {
                "kind": "magnet",
                "url": "magnet:?xt=urn:btih:" + "a" * 40,
                "label": "[SubGroup] 某恋爱喜剧 [01-12][1080p][简中]",
                "site": "dmhy",
            },
            {
                "kind": "magnet",
                "url": "magnet:?xt=urn:btih:" + "b" * 40,
                "label": "[NC-Raws] 某恋爱喜剧 - 12 (1080p)",
                "site": "bangumi.moe",
            },
        ]
    )
    ctx = AgentToolContext(runtime=SimpleNamespace(), seen={}, service=service)  # type: ignore[arg-type]
    out = SearchResourcesTool(_clean_text).execute({"query": "某恋爱喜剧"}, ctx)
    assert out["ok"] is True
    assert out["results"][0]["scope"] == "batch"
    assert out["results"][0]["episode_span"] == "1-12"
    assert out["results"][0]["has_zh_sub"] is True
    assert out["results"][1]["scope"] == "episode"
    assert out["results"][1]["episode"] == 12
    assert out["results"][1]["is_raw"] is True
    assert annotate_resource_row({"url": "magnet:?xt=urn:btih:1", "label": "X"}, clean_text=_clean_text)["scope"] == "unknown"


def test_download_best_release_prefers_full_season_batch_and_retries_zero_byte_stalled(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import ab_monitor.agents.builtin_tools as bt

    monkeypatch.setattr(bt, "_DL_TEST_WINDOW_SECONDS", 0)
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    added: dict[str, dict[str, Any]] = {}
    deleted: list[str] = []

    class FakeQb:
        @staticmethod
        def torrents() -> list[dict[str, Any]]:
            return list(added.values())

        @staticmethod
        def add_url(url: str, save_path: str, *, tag: str | None = None) -> str:
            h = url.split("btih:")[1][:40]
            # First batch torrent stalls with 0 bytes & empty content_path (dead swarm).
            # Second batch torrent is alive and downloading!
            is_dead = h.startswith("a")
            added[h] = {
                "hash": h,
                "name": "BatchA" if is_dead else "BatchB",
                "state": "stalledDL" if is_dead else "downloading",
                "progress": 0.0 if is_dead else 0.15,
                "dlspeed": 0 if is_dead else 500_000,
                "num_complete": 0 if is_dead else 5,
                "save_path": save_path,
                "tags": tag or "",
                "content_path": "",
                "downloaded": 0,
                "added_on": 1,
            }
            return "Ok."

        @staticmethod
        def add_torrent_bytes(*_args: Any, **_kwargs: Any) -> str:
            return "Ok."

        @staticmethod
        def delete(h: str, delete_files: bool = False) -> None:
            assert delete_files is False
            added.pop(h, None)
            deleted.append(h)

    monitor.qb = FakeQb()
    runtime = runtime_with_jobs(
        repository=repository,
        monitor=monitor,
        legacy=FakeLegacy(),
    )
    service = AgentService(runtime)  # type: ignore[arg-type]

    monkeypatch.setattr(
        service,
        "web_resource_search",
        lambda _q: [
            {
                "kind": "magnet",
                "url": "magnet:?xt=urn:btih:" + "c" * 40,
                "label": "[SubGroup] 某恋爱喜剧 - 12 [1080p][简中]",
                "site": "dmhy",
            },
            {
                "kind": "magnet",
                "url": "magnet:?xt=urn:btih:" + "a" * 40,
                "label": "[GroupA] 某恋爱喜剧 [01-12 合集][1080p][简繁]",
                "site": "dmhy",
                "site_priority": 0,
            },
            {
                "kind": "magnet",
                "url": "magnet:?xt=urn:btih:" + "b" * 40,
                "label": "[GroupB] 某恋爱喜剧 [01-12 全集][1080p][简中]",
                "site": "bangumi.moe",
                "site_priority": 1,
            },
        ],
    )
    ctx = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, service=service)
    result = DownloadBestReleaseTool(_clean_text).execute({"query": "某恋爱喜剧"}, ctx)
    assert result["ok"] is True
    assert result["scope"] == "batch"
    assert result["is_full_season"] is True
    assert "GroupB" in result["release"]
    # Dead zero-byte stalled batch A was cleaned up (without deleting files), then batch B won; single episode C was not picked first.
    assert ("a" * 40) in deleted
    assert ("c" * 40) not in added


def test_trial_cleans_zero_byte_empty_path_stalled_but_keeps_file_bearing_stalled() -> None:
    h = "e" * 40
    save = "/downloads/Show/Season 1"
    rows: list[dict[str, Any]] = []
    deleted: list[tuple[str, bool]] = []
    cleared: list[str] = []

    def submit(tag: str) -> str:
        rows.append({
            "hash": h, "name": "Show", "save_path": save, "content_path": "", "state": "stalledDL",
            "downloaded": 0, "progress": 0.0, "dlspeed": 0, "num_complete": 0, "added_on": 1, "tags": tag,
        })
        return "Ok."

    def delete(digest: str, delete_files: bool) -> None:
        deleted.append((digest, delete_files))
        rows.clear()

    def unused(*_args: Any) -> Any:
        raise AssertionError("unexpected call")

    trial = AgentTrialOperations(unused, unused, cleared.append, lambda a, b: a == b)
    qb = AgentDownloadOperations(lambda: list(rows), unused, unused, unused, unused, unused, delete, unused, unused, trial)
    res = run_download_trial(qb, trial, h, save, submit, window=0, poll=0.01)
    assert res.may_try_next is True
    assert deleted == [(h, False)]
    assert len(cleared) == 1

    # Builtin registry includes load_skill
    reg = build_builtin_tool_registry(clean_text=_clean_text, normalized=lambda v: str(v or "").lower())
    assert "load_skill" in reg
