"""Agent 资源站搜索/下载链路失败问题的回归测试(2026-10-11 生产取证批)。

根因: ① 本地 DNS 污染使 SSRF 门禁间歇性误杀公网站点(bangumi.moe/dmhy);
② animetosho 的 search.json API 已下线恒 404; ③ 站点失败详情被吞成异常
类型名, 无法诊断; ④ qB 对重复添加返回 Fails. 被当成提交失败。
以及用户指定的回退规则: 无 1080p+中文合格资源时接受 720p 简中。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import ab_monitor.services.agent as agent_module
import pytest
from ab_monitor.agents import network as agent_network
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.agent import AgentService, _public_url
from agent_test_support import (  # 复用 agent 测试基建
    FakeLegacy,
    FakeMonitor,
    _queued_external_torrent_job,
    runtime_with_jobs,
)

import ab_bangumi_monitor as legacy_core


def test_dns_pollution_retry_accepts_clean_round(monkeypatch: Any) -> None:
    """污染与真实结果轮换时, 有界重试拿到全全球轮次即通过(生产取证: dmhy/
    bangumi.moe 间歇性解析到保留地址被 SSRF 门禁误杀)。"""
    rounds = [
        [("10.10.0.6", 0)],  # 污染轮: 保留地址
        [("93.184.216.34", 0)],  # 干净轮
    ]
    calls = {"n": 0}

    def fake_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any):
        result = rounds[min(calls["n"], len(rounds) - 1)]
        calls["n"] += 1
        return [(2, 1, 6, "", (result[0][0], port or 443))]

    monkeypatch.setattr(agent_network.socket, "getaddrinfo", fake_getaddrinfo)
    assert _public_url("https://polluted.example.com/page") == "https://polluted.example.com/page"
    assert calls["n"] == 2


def test_dns_all_polluted_rounds_still_rejected(monkeypatch: Any) -> None:
    """恒定返回内网地址(真实内网域名或攻击域)时, 重试后仍然拒绝。"""
    calls = {"n": 0}

    def fake_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any):
        calls["n"] += 1
        return [(2, 1, 6, "", ("10.220.1.9", port or 443))]

    monkeypatch.setattr(agent_network.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="禁止读取"):
        _public_url("https://internal.example.com/page")
    assert calls["n"] == 3  # 有界重试 3 轮


def test_dns_literal_private_ip_single_round(monkeypatch: Any) -> None:
    """IP 字面量无轮换可言: 单次判定即终局, 不做无意义重试。"""
    calls = {"n": 0}

    def fake_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any):
        calls["n"] += 1
        return [(2, 1, 6, "", (str(host), port or 80))]

    monkeypatch.setattr(agent_network.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="禁止读取"):
        _public_url("http://10.220.1.2/file.torrent")
    assert calls["n"] == 1


ANIMETOSHO_HTML = """<html><body>
<a href="https://animetosho.org/view/heavens-lost-property-s02-1080p.n2074729">Heaven's Lost Property S02 1080p BluRay</a>
<a href="https://nyaa.si/view/2074729"></a>
<a href="https://nyaa.si/download/2074729.torrent"><img src="dl.png"></a>
<a href="magnet:?xt=urn:btih:HE6JGIM6B4AJV3SI42NRFNLLL2FS4U4N&amp;tr=udp%3A%2F%2Ftracker">[dl]</a>
<a href="https://animetosho.org/view/movie-eternal-my-master.n2072911">Movie: Eternal My Master 2014</a>
<a href="magnet:?xt=urn:btih:GBF4MLS5XH3GEKFLUMZFGJPM2EZK3FHD"></a>
</body></html>"""


def test_animetosho_html_search_pairs_titles_with_downloads(tmp_path: Path, monkeypatch: Any) -> None:
    """search.json 已 404 下线: 改用 HTML 搜索页, 每行 /view/ 标题配给同行的
    torrent/magnet; 磁力 href 实体已由 HTMLParser 解码。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    def fake_fetch(url: str, **_kwargs: Any) -> tuple[str, str, bytes]:
        assert url.startswith("https://animetosho.org/search/?q=")
        return url, "text/html", ANIMETOSHO_HTML.encode("utf-8")

    monkeypatch.setattr(agent_module, "_fetch_public_bytes", fake_fetch)
    sources = service._sources_from_animetosho_page(
        "https://animetosho.org/search/?q=%E5%A4%A9%E9%99%8D%E4%B9%8B%E7%89%A9", proxy=None, site="animetosho.org"
    )
    by_url = {row["url"]: row for row in sources}
    assert "https://nyaa.si/download/2074729.torrent" in by_url
    assert by_url["https://nyaa.si/download/2074729.torrent"]["label"] == "Heaven's Lost Property S02 1080p BluRay"
    assert by_url["https://nyaa.si/download/2074729.torrent"]["kind"] == "torrent"
    magnet1 = "magnet:?xt=urn:btih:HE6JGIM6B4AJV3SI42NRFNLLL2FS4U4N&tr=udp%3A%2F%2Ftracker"
    assert magnet1 in by_url, "magnet href must be entity-decoded"
    assert by_url[magnet1]["kind"] == "magnet"
    assert by_url[magnet1]["label"] == "Heaven's Lost Property S02 1080p BluRay"
    magnet2 = "magnet:?xt=urn:btih:GBF4MLS5XH3GEKFLUMZFGJPM2EZK3FHD"
    assert by_url[magnet2]["label"] == "Movie: Eternal My Master 2014"


def test_discover_sources_audit_carries_real_error_detail(tmp_path: Path, monkeypatch: Any) -> None:
    """站点失败详情必须带真实异常文案(此前只给类型名, 排障全靠生产取证)。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]

    captured: list[dict[str, Any]] = []

    def fake_progress(job_id: str, token: str = "", percent: int | None = None, message: str | None = None, extra: Any = None) -> None:
        del job_id, token, percent, message
        if isinstance(extra, dict) and isinstance(extra.get("result"), dict):
            captured.append(extra["result"])

    monkeypatch.setattr(
        AgentService,
        "jobs",
        property(lambda self: SimpleNamespace(execution=SimpleNamespace(progress=fake_progress))),
    )

    def always_404(self: AgentService, site: str, terms: list[str]) -> list[dict[str, str]]:
        raise ValueError("页面返回 HTTP 404")

    monkeypatch.setattr(AgentService, "_search_resource_site", always_404)
    monkeypatch.setattr(AgentService, "_generic_source_search", lambda self, terms: [])
    with pytest.raises(ValueError, match="没有找到符合"):
        service._discover_sources_impl({"title": "某番", "type": "agent_source_discovery"}, "job-audit-1")
    audits = [row for payload in captured for row in payload.get("source_audit") or []]
    assert audits, "each configured site must produce an audit row"
    unavailable = [row for row in audits if row.get("status") == "unavailable"]
    assert unavailable, "failed sites must be marked unavailable"
    assert all("页面返回 HTTP 404" in row["detail"] for row in unavailable)


INFO_BYTES = b"d6:lengthi3e4:name4:teste"
TORRENT_BYTES = b"d4:info" + INFO_BYTES + b"e"


def test_action_job_treats_existing_qb_torrent_as_noop(tmp_path: Path, monkeypatch: Any) -> None:
    """qB 对重复添加返回 Fails.: 用 infohash 复核, 任务已在队列按「无需新增」
    完成, 不再把增量补集场景的正常重复当成提交失败(伪恋 follow 的生产实错)。"""

    def duplicate_torrent_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        return "https://acg.test/t/1.torrent", "application/x-bittorrent", TORRENT_BYTES

    service, monitor, job_id, _pid = _queued_external_torrent_job(monkeypatch, tmp_path, duplicate_torrent_fetch)
    existing_hash = hashlib.sha1(INFO_BYTES).hexdigest()

    def failing_add(content: bytes, filename: str, path: str) -> str:
        del filename, path
        assert content == TORRENT_BYTES
        return "Fails."

    monitor.qb = SimpleNamespace(
        added=[],
        add_url=lambda url, path: None,
        add_torrent_bytes=failing_add,
        torrents=lambda: [
            # 任务名与提案标题无字面交集(同作品守卫不触发), 仅凭 infohash
            # 命中「qB 已有该种子」的复核路径。
            {"name": "Unrelated.Release.2074729", "hash": existing_hash, "state": "pausedUP", "progress": 1.0},
        ],
    )
    service.run_action_job(job_id)
    job = monitor.jobs[job_id]
    # 任务已在 qB: 按「没有需要新增的资源」完成, 不算失败, 不重复提交。
    assert job["status"] == "succeeded"
    assert "没有需要新增的资源" in str(job.get("message") or "")
    assert monitor.qb.added == []


def test_action_job_rejects_magnet_when_qb_returns_fails(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    monitor = FakeMonitor()
    monitor.qb = SimpleNamespace(
        added=[],
        add_url=lambda url, path: "Fails.",
        add_torrent_bytes=lambda content, filename, path: "Ok.",
        torrents=lambda: [],
        delete=lambda *a, **k: None,
    )
    runtime = runtime_with_jobs(repository=repository, monitor=monitor, legacy=FakeLegacy())
    service = AgentService(runtime)  # type: ignore[arg-type]
    magnet_hash = "a" * 40
    proposal = {
        "id": "magnet-proposal",
        "owner_id": "owner",
        "type": "external_qb_download",
        "title": "磁力拒绝测试",
        "source": {"kind": "magnet", "url": f"magnet:?xt=urn:btih:{magnet_hash}", "label": "磁力资源"},
        "state": "queued",
        "target_season": 1,
    }
    service.runtime.cache.set("agent_proposal", "magnet-proposal", proposal)
    queued = service._enqueue_external_download(proposal, {"id": "owner", "username": "owner"})
    service.run_action_job(str(queued["job"]["id"]))
    job = monitor.jobs[str(queued["job"]["id"])]
    assert job["status"] == "failed"
    assert "qB 拒绝该磁力" in str(job.get("error") or "")


def test_action_job_still_fails_when_qb_rejects_new_torrent(tmp_path: Path, monkeypatch: Any) -> None:
    """真拒绝(qB 里没有该种子)仍按失败如实上报, 不被「已存在」分支吞掉。"""

    def duplicate_torrent_fetch(*_args: Any, **_kwargs: Any) -> tuple[str, str, bytes]:
        return "https://acg.test/t/1.torrent", "application/x-bittorrent", TORRENT_BYTES

    service, monitor, job_id, _pid = _queued_external_torrent_job(monkeypatch, tmp_path, duplicate_torrent_fetch)
    monitor.qb = SimpleNamespace(
        added=[],
        add_url=lambda url, path: None,
        add_torrent_bytes=lambda content, filename, path: "Fails.",
        torrents=lambda: [{"name": "无关任务", "hash": "ff" * 20, "state": "uploading", "progress": 1.0}],
    )
    service.run_action_job(job_id)
    job = monitor.jobs[job_id]
    assert job["status"] == "failed"
    assert "qB 拒绝该种子" in str(job.get("error") or "")


# ---------------- 720p 简中回退(用户指定) ----------------

from ab_monitor.rules.sources import item_requirement_rejections, requirement_flags  # noqa: E402

STRICT_REQUIREMENTS = "1080p 及以上；优先简体中文"
RELAXED_REQUIREMENTS = "1080p 及以上；优先简体中文\n无 1080p 时 720p 可接受"


def test_requirement_flags_720p_opt_out() -> None:
    flags = requirement_flags(RELAXED_REQUIREMENTS)
    assert flags["accept_720p"] is True
    assert flags["require_hd"] is True  # 只放低分辨率下限, HD 要求仍在
    assert requirement_flags(STRICT_REQUIREMENTS)["accept_720p"] is False


def test_720p_simplified_fallback_passes_rejection_gate() -> None:
    chs_720p = {"name": "[Grp] 某某作品 [720p][CHS]", "episode": 1, "episode_label": "1"}
    # 严格轮: 分辨率不足被拒。
    strict = item_requirement_rejections(chs_720p, STRICT_REQUIREMENTS)
    assert any("1080p" in reason for reason in strict)
    # 回退轮: 720p+简中放行。
    relaxed = item_requirement_rejections(chs_720p, RELAXED_REQUIREMENTS)
    assert not any("1080p" in reason for reason in relaxed)


def test_720p_fallback_still_requires_simplified_and_rejects_480p() -> None:
    no_sub_720p = {"name": "[Grp] 某某作品 [720p]", "episode": 1, "episode_label": "1"}
    assert any("1080p" in reason for reason in item_requirement_rejections(no_sub_720p, RELAXED_REQUIREMENTS))
    traditional_720p = {"name": "[Grp] 某某作品 [720p][BIG5]", "episode": 1, "episode_label": "1"}
    # 用户指定的是「简中」: 纯繁中 720p 不在回退范围内。
    assert any("1080p" in reason for reason in item_requirement_rejections(traditional_720p, RELAXED_REQUIREMENTS))
    low_480p = {"name": "[Grp] 某某作品 [480p][CHS]", "episode": 1, "episode_label": "1"}
    assert any("1080p" in reason for reason in item_requirement_rejections(low_480p, RELAXED_REQUIREMENTS))


def test_select_sources_relaxes_resolution_and_filters(tmp_path: Path) -> None:
    """回退轮同时放开要求文本与分辨率类排除词(FakeMonitor 的排除词即
    「720p」, 不放开会拦死全部回退候选); 字幕要求不放宽。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]
    candidates = [
        {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "b" * 40, "label": "[Grp] 某某作品名 第二季 [720p][CHS]", "site": "s1", "site_priority": "0"},
        {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "c" * 40, "label": "[Grp] 某某作品名 第二季 [720p]", "site": "s1", "site_priority": "1"},
        {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "d" * 40, "label": "[Grp] 某某作品名 第二季 [480p][CHS]", "site": "s1", "site_priority": "2"},
    ]
    terms = ["某某作品名 第二季"]
    assert service._select_sources(candidates, terms) == []
    relaxed = service._select_sources(candidates, terms, relax_720p=True)
    assert relaxed
    assert "[720p][CHS]" in relaxed[0]["label"]
    # 单数封装同样带回退: 外部下载提案路径受益。
    single = service._select_source(candidates, terms)
    assert "[720p][CHS]" in single.get("label", "")


def test_discover_sources_marks_relaxed_720p_in_audit(tmp_path: Path, monkeypatch: Any) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    runtime = runtime_with_jobs(repository=repository, monitor=FakeMonitor(), legacy=legacy_core)
    service = AgentService(runtime)  # type: ignore[arg-type]

    def fake_progress(job_id: str, token: str = "", percent: int | None = None, message: str | None = None, extra: Any = None) -> None:
        del job_id, token, percent, message, extra

    monkeypatch.setattr(
        AgentService,
        "jobs",
        property(lambda self: SimpleNamespace(execution=SimpleNamespace(progress=fake_progress))),
    )

    def fake_search(self: AgentService, site: str, terms: list[str]) -> list[dict[str, str]]:
        return [
            {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "e" * 40,
             "label": "[Grp] 天降之物 第二季 [720p][CHS]", "site": "share.dmhy.org"}
        ]

    monkeypatch.setattr(AgentService, "_search_resource_site", fake_search)
    result = service._discover_sources_impl(
        {"title": "天降之物 第二季", "type": "agent_source_discovery"}, "job-relax-1"
    )
    assert result["relaxed_720p"] is True
    assert result["sources"], "720p simplified candidate must be selected via fallback"
    selected_rows = [row for row in result["_audit"] if row["status"] == "selected"]
    assert selected_rows and "回退" in selected_rows[0]["detail"]


def test_download_best_release_reports_relaxed_choice(monkeypatch: Any) -> None:
    """download_best_release 走同样的回退, 并把回退事实写进回话消息。"""
    import ab_monitor.agents.builtin_tools as bt
    from ab_monitor.agents.builtin_tools import DownloadBestReleaseTool
    from ab_monitor.agents.contracts import AgentToolContext

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    monkeypatch.setattr(bt, "_DL_TEST_WINDOW_SECONDS", 0)

    winner_source = {"kind": "magnet", "url": "magnet:?xt=urn:btih:" + "f" * 40 + "&dn=chs720", "label": "[Grp] 某某作品名 [720p][CHS]"}
    selects: list[bool] = []

    class FakeSvc:
        @staticmethod
        def web_resource_search(_query: str):
            return [dict(winner_source)]

        @staticmethod
        def _select_sources(candidates, _terms, target_season=None, relax_720p=False, allow_collections=False):
            selects.append(bool(relax_720p))
            return [dict(winner_source)] if relax_720p else []

        @staticmethod
        def fallback_magnet_candidates(_q, _c):
            return []

    added: dict[str, dict[str, Any]] = {}

    class FakeQb:
        @staticmethod
        def torrents():
            return list(added.values())

        @staticmethod
        def add_url(url: str, save_path: str, *, tag: str | None = None) -> str:
            added["f" * 40] = {
                "hash": "f" * 40, "name": url[:40], "state": "downloading", "progress": 0.1,
                "dlspeed": 1, "num_complete": 0, "save_path": save_path, "tags": tag,
            }
            return "Ok."

    runtime = runtime_with_jobs(
        monitor=SimpleNamespace(qb=FakeQb(), default_downloader_path=lambda: "/downloads"),
        legacy=SimpleNamespace(ab_safe_path_segment=lambda v: v),
    )
    ctx = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, service=FakeSvc())
    result = DownloadBestReleaseTool(clean).execute({"query": "某某作品名"}, ctx)
    assert result["ok"] is True
    assert selects == [False, True], "strict pass first, relaxed second"
    assert result["relaxed_720p"] is True
    assert "回退" in result["message"]


def test_download_best_release_reports_qb_add_rejection_without_trial(monkeypatch: Any) -> None:
    """qB 返回 Fails. 时不得进入试种轮询或删种: 如实区分拒绝与既有任务。"""
    import ab_monitor.agents.builtin_tools as bt
    from ab_monitor.agents.builtin_tools import DownloadBestReleaseTool
    from ab_monitor.agents.contracts import AgentToolContext

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    monkeypatch.setattr(bt, "_DL_TEST_WINDOW_SECONDS", 0)
    rejected_hash = "a" * 40
    preexisting_hash = "b" * 40
    preexisting = {
        "hash": preexisting_hash, "name": "既有任务", "state": "pausedDL",
        "progress": 0.0, "dlspeed": 0, "num_complete": 0,
    }
    deleted: list[str] = []

    class FakeSvc:
        @staticmethod
        def web_resource_search(_query: str):
            return [
                {"kind": "magnet", "url": f"magnet:?xt=urn:btih:{rejected_hash}&dn=rejected",
                 "label": "某番 Rejected Release"},
                {"kind": "magnet", "url": f"magnet:?xt=urn:btih:{preexisting_hash}&dn=pre",
                 "label": "某番 Preexisting Release"},
            ]

        @staticmethod
        def _select_sources(candidates, _terms, target_season=None):
            return list(candidates)

        @staticmethod
        def fallback_magnet_candidates(_q, _c):
            return []

    class FakeQb:
        @staticmethod
        def torrents():
            return [dict(preexisting)]

        @staticmethod
        def add_url(url: str, save_path: str, *, tag: str | None = None) -> str:
            del url, save_path
            return "Fails."

        @staticmethod
        def delete(h: str, delete_files: bool = False) -> None:
            del delete_files
            deleted.append(h)

    runtime = runtime_with_jobs(
        monitor=SimpleNamespace(qb=FakeQb(), default_downloader_path=lambda: "/downloads"),
        legacy=SimpleNamespace(ab_safe_path_segment=lambda v: v),
    )
    ctx = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, service=FakeSvc())
    result = DownloadBestReleaseTool(clean).execute({"query": "某番"}, ctx)
    verdicts = {row["release"]: row["verdict"] for row in result["tested"]}
    assert verdicts["某番 Rejected Release"] == "qB 拒绝了该任务（可能保存路径不可用）"
    assert verdicts["某番 Preexisting Release"] == "相同任务已存在"
    assert deleted == []
    assert result["ok"] is False


def test_download_best_release_reports_torrent_add_rejection(monkeypatch: Any) -> None:
    """种子文件路径同样要识别 Fails., 不能被当成死种进入轮询后删除。"""
    import ab_monitor.agents.builtin_tools as bt
    from ab_monitor.agents.builtin_tools import DownloadBestReleaseTool
    from ab_monitor.agents.contracts import AgentToolContext

    clean = lambda value, limit=500: str(value or "")[:limit]  # noqa: E731
    monkeypatch.setattr(bt, "_DL_TEST_WINDOW_SECONDS", 0)
    monkeypatch.setattr(bt, "fetch_public_bytes", lambda *_a, **_k: ("u", "application/x-bittorrent", b"torrent"))
    monkeypatch.setattr(bt, "_torrent_info_hash", lambda *_args: "c" * 40)
    deleted: list[str] = []

    class FakeSvc:
        @staticmethod
        def web_resource_search(_query: str):
            return [{"kind": "torrent", "url": "https://example.com/a.torrent", "label": "某番 Torrent Release"}]

        @staticmethod
        def _select_sources(candidates, _terms, target_season=None):
            return list(candidates)

        @staticmethod
        def fallback_magnet_candidates(_q, _c):
            return []

    class FakeQb:
        @staticmethod
        def torrents():
            return []

        @staticmethod
        def add_torrent_bytes(content: bytes, name: str, save_path: str, *, tag: str | None = None) -> str:
            del content, name, save_path
            return "Fails."

        @staticmethod
        def delete(h: str, delete_files: bool = False) -> None:
            del delete_files
            deleted.append(h)

    runtime = runtime_with_jobs(
        monitor=SimpleNamespace(qb=FakeQb(), default_downloader_path=lambda: "/downloads"),
        legacy=SimpleNamespace(ab_safe_path_segment=lambda v: v),
    )
    ctx = AgentToolContext(runtime=runtime, seen={"bangumi": set(), "mikan": set(), "local": set()}, service=FakeSvc())
    result = DownloadBestReleaseTool(clean).execute({"query": "某番"}, ctx)
    assert result["tested"][0]["verdict"] == "qB 拒绝了该任务（可能保存路径不可用）"
    assert result["tested"][0]["hash"] == "c" * 40
    assert deleted == []
    assert result["ok"] is False


# ---------------- SSRF 门禁 Teredo 噪声豁免(2026-10-12 取证) ----------------

import ipaddress  # noqa: E402

from ab_monitor.agents.network import _resolve_public_addresses  # noqa: E402

TEREDO = "2001::c760:3a0f"
CLEAN_V4 = "93.184.216.34"


def test_teredo_noise_is_exempted_and_never_pinned(monkeypatch: Any) -> None:
    """污染 DNS 每轮稳定混入 Teredo(2001::/32)时不再整轮拒绝; 钉扎列表
    也绝不包含隧道地址(它们只出公网隧道, 但不是可连接的目标站点)。"""
    def fake_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any):
        return [
            (2, 1, 6, "", (CLEAN_V4, port or 443)),
            (23, 1, 6, "", (TEREDO, port or 443)),
        ]

    monkeypatch.setattr(agent_network.socket, "getaddrinfo", fake_getaddrinfo)
    resolved = _resolve_public_addresses("polluted.example.com", 443)
    assert resolved == [CLEAN_V4]
    assert all(ipaddress.ip_address(item) not in ipaddress.ip_network("2001::/32") for item in resolved)


def test_private_addresses_still_rejected_alongside_teredo(monkeypatch: Any) -> None:
    """豁免只针对隧道前缀: 真内网/回环地址混入仍整轮拒绝(3 轮重试后如实拒)。"""
    calls = {"n": 0}

    def fake_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any):
        calls["n"] += 1
        return [
            (2, 1, 6, "", ("10.220.1.9", port or 443)),
            (23, 1, 6, "", (TEREDO, port or 443)),
        ]

    monkeypatch.setattr(agent_network.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="禁止读取"):
        _resolve_public_addresses("internal.example.com", 443)
    assert calls["n"] == 3


def test_teredo_only_resolution_rejected(monkeypatch: Any) -> None:
    """只有隧道地址(没有任何可连接地址)时仍拒绝。"""
    def fake_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any):
        return [(23, 1, 6, "", (TEREDO, port or 443))]

    monkeypatch.setattr(agent_network.socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(ValueError, match="没有可用地址"):
        _resolve_public_addresses("tunnel-only.example.com", 443)
