from pathlib import Path

import pytest
from ab_monitor.services.fetch_intake import normalize_fetch_title
from job_domain_test_support import build_job_service
from test_agent_download_target import release
from test_agent_download_target import rig as download_rig
from test_movie_categorization_and_scraper_guards import RecordingBgm, _repo_service

rig = download_rig
FILM = dict(
    id=123,
    name_cn="星际远征：月光之城",
    name="星間遠征 月光の城",
    platform="剧场版",
    eps=1,
    infobox=[dict(key="别名", value=[dict(v="星际远征剧场版M8")])],
)
LABEL = "[Group-Studio] 星际远征：月光之城 Star Trek Moon City [Bilibili WEB-DL 1080p AVC][简日内嵌]"


@pytest.mark.parametrize("query", ["星际远征 月光之城 剧场版", "星間遠征 月光の城", "星际远征 月光之城 M8"])
def test_automatic_lookup_then_download(rig, query):
    rig.monitor.bgm.subject = lambda *a, **k: FILM
    rig.monitor.bgm.search_subject = lambda *a, **k: {"data": [dict(id=222, name_cn="星际远征"), FILM]}
    rig.sources.append({**release(LABEL, "a"), "label": LABEL})
    result = rig.run(
        "下载远征m8",
        [
            ("lookup_work", {"query": "星际远征 月光之城"}),
            ("load_skill", {"name": "anime_download_and_trial"}),
            ("download_best_release", {"query": query}),
        ],
    )
    assert len(rig.calls) == 1, result["result"]["operations"]


@pytest.mark.parametrize("extra", [" M9", " TV", " E02", " 第2集", " [PV]", " 合集", " S1", " SP"])
def test_verified_title_does_not_override_conflicts(rig, extra):
    rig.monitor.bgm.subject = lambda *a, **k: FILM
    rig.sources.append(release(LABEL + extra, "b"))
    assert not rig.download("M8", query=FILM["name_cn"], subject_id=123)["ok"]
    assert not rig.calls


@pytest.mark.parametrize("tag", ["简日内嵌", "繁中外挂", "CHS&CHT", "简繁双语字幕"])
def test_fetch_and_rescan(tmp_path, tag):
    label = LABEL.replace("简日内嵌", tag)
    assert normalize_fetch_title(label).startswith("星际远征 月光之城")
    provider = RecordingBgm([FILM])
    service, repo, root = _repo_service(tmp_path, provider)
    service.runtime.jobs = build_job_service().capabilities()
    folder = Path(root["host_path"]) / tag
    folder.mkdir()
    (folder / (label.split("1080p")[0] + "1080p AVC.mp4")).write_bytes(b"x" * 128)
    service.scan_root(root["id"], full=True)
    (item,) = repo.list_items()
    assert item["bangumi_subject_id"] == 123, (item["title"], item["scrape_state"], provider.queries)
    from types import SimpleNamespace

    from ab_monitor.agents.import_report import ground_answer, indexed_tracks

    repo.state.set_cache("subjects", "123", FILM)
    catalog = service.enrich_catalog({"items": []})
    (row,) = catalog["items"]
    assert "星际远征 M8" in row["search_aliases"]
    stats = indexed_tracks(service, {"files": [str(next(folder.iterdir()))]})
    assert stats.get("media_item_id") == item["id"]
    runtime = SimpleNamespace(research=SimpleNamespace(catalog=SimpleNamespace(snapshot=lambda: catalog)))
    result = {}
    ground_answer(result, dict(track_report=stats, files_downloaded=1), runtime, dict(is_admin=True))
    assert result["ui"][0]["root"]["children"][0]["action"]["path"] == f"/library/{row['id']}"
    assert "作品归属仍需核对" not in result["answer"]
    result = {}
    ground_answer(result, {}, runtime, dict(permissions=[]), {item["id"]})
    assert "ui" not in result
    ground_answer(result, {}, runtime, dict(permissions=["monitor.view"]), {item["id"]})
    assert result["ui"]


def test_retry_empty_search_and_repeated_failed_page(rig, monkeypatch):
    from ab_monitor.agents import builtin_tools
    from ab_monitor.agents.release_evidence import resource_lookup

    calls = []

    def search(query):
        calls.append(query)
        return [release(LABEL, "a")] if query == "星际远征 月光之城" else []

    monkeypatch.setattr(rig.service, "web_resource_search", search)
    assert resource_lookup(rig.service, "星际远征 月光之城 剧场版 1080p")
    assert len(calls) == 2
    calls.clear()

    def unavailable(url, **kwargs):
        calls.append(url)
        raise ValueError("offline")

    monkeypatch.setattr(builtin_tools, "fetch_public_bytes", unavailable)
    rig.run("找资源", [("read_web_page", dict(url="https://example.com/page"))] * 2)
    assert len(calls) == 1


@pytest.mark.parametrize("variant", ["missing", "conflict", "tv", "other", "ambiguous"])
def test_no_guessing_from_unverified_number(rig, variant):
    subject = FILM.copy()
    if variant == "missing":
        subject.pop("infobox")
    if variant == "conflict":
        subject["infobox"] = [dict(key="别名", value="星际远征 M9")]
    if variant == "tv":
        subject["platform"] = "TV"
    if variant == "other":
        subject["name_cn"] = "星际远征：云端"
    if variant == "ambiguous":
        subject["infobox"] = [dict(key="别名", value=["星际远征 M8", "星际远征 M9"])]
    rig.monitor.bgm.subject = lambda *a, **k: subject
    rig.sources.append(release(LABEL, "a"))
    assert not rig.download("下载远征M8", query=FILM["name_cn"])["ok"]
    assert not rig.calls


def test_lookup_does_not_merge_same_title_different_ids():
    from ab_monitor.agents.aggregate_tools import LookupWorkTool
    from test_agent_aggregate_tools import _clean, _context, _normalized, _runtime

    runtime = _runtime()
    title = "太空城市"
    runtime.research.metadata.search_subject = lambda query: {"data": [dict(id=5, name_cn=title)]}
    runtime.research.metadata.search_mikan = lambda query: {"items": [dict(id=6, title=title, bangumi=dict(id=7))]}
    runtime.research.catalog.snapshot = lambda: {"items": [dict(id=8, title=title, bangumi_tv=dict(subject_id=9))]}
    result = LookupWorkTool(_clean, _normalized).execute(dict(query=title), _context(runtime))
    rows = {r["bangumi_subject_id"]: r for r in result["results"]}
    assert set(rows) == {5, 7, 9}
    assert not rows[5]["local_id"] and not rows[5]["mikan_id"]
    assert rows[7]["mikan_id"] == 6 and rows[9]["local_id"] == 8


def test_lookup_short_movie_expands_and_prioritizes_verified_result():
    from ab_monitor.agents.aggregate_tools import LookupWorkTool
    from test_agent_aggregate_tools import _clean, _context, _normalized, _runtime

    runtime = _runtime()
    ctx = _context(runtime, permissions=frozenset())
    ctx.query = "下载远征M8"
    runtime.research.metadata.search_subject = lambda q: {
        "data": [dict(id=4, name_cn="远征"), FILM] if "剧场版" in q else []
    }
    runtime.research.metadata.subject = lambda sid, *a: FILM if sid == 123 else {}
    result = LookupWorkTool(_clean, _normalized).execute(dict(query="远征M8"), ctx)
    assert result["results"][0]["download_query"] == FILM["name_cn"] + " M8"


@pytest.mark.parametrize(
    "host,path,param",
    [("share.dmhy.org", "/topics/rss/rss.xml", "keyword"), ("acg.rip", "/", "term"), ("nyaa.si", "/", "q")],
)
def test_site_request_and_title_provenance(rig, monkeypatch, host, path, param):
    from urllib.parse import parse_qs, urlsplit

    from ab_monitor.services.agent import AgentService

    seen = []
    title = "长夜 旅人 + 海"
    magnet = release("", "b")["url"]

    def fetch(url, **kwargs):
        seen.append(url)
        if host == "share.dmhy.org":
            return (
                url,
                "application/rss+xml",
                f'<rss><channel><item><title>{title}</title><enclosure url="{magnet}" /></item></channel></rss>'.encode(),
            )
        if host == "nyaa.si":
            return (
                url,
                "text/html",
                f'<tr><td><a href="/view/7">{title}</a></td><td><a href="{magnet}"><i></i></a></td></tr>'.encode(),
            )
        return url, "text/html", f'<a href="/t/12345">{title}</a><a href="/t/12345.torrent"></a>'.encode()

    monkeypatch.setattr("ab_monitor.services.agent._fetch_public_bytes", fetch)
    monkeypatch.setattr("ab_monitor.services.agent._public_url", lambda url: url)
    site = "https://" + host + ("/?q={query}" if host == "nyaa.si" else "/")
    rows = AgentService._search_resource_site(rig.service, site, [title])
    assert seen and all(
        urlsplit(url).path == path and parse_qs(urlsplit(url).query) == {param: [title]} for url in seen
    )
    assert any(r["label"] == title and r["url"] in {magnet, "https://acg.rip/t/12345.torrent"} for r in rows), rows


def test_no_labels_from_other_rows_or_conflicting_links():
    from ab_monitor.agents.release_links import ListingParser

    parser = ListingParser("https://nyaa.si/")
    parser.feed(
        '<tr><a href="/view/7">One</a></tr><tr><a href="/download/7.torrent"></a></tr>'
        '<tr><a href="/view/8">Two</a><a href="/download/9.torrent"></a></tr>'
    )
    assert [label for url, label in parser.links if url.endswith(".torrent")] == ["", ""]


@pytest.mark.parametrize(
    "suffix,ok", [("", True), ("续集", False), (" - 02", False), (" Part 2", False), (" M18", False)]
)
def test_other_franchise_number_and_release_without_marker(rig, suffix, ok):
    subject = dict(
        id=123,
        name_cn="夜行列车 海边的约定",
        platform="Movie",
        eps=1,
        infobox=[dict(key="別名", value="夜行列车 Movie 08")],
    )
    rig.monitor.bgm.subject = lambda *a, **kw: subject
    rig.sources.append(release("[字幕组] 夜行列车：海边的约定" + suffix, "c"))
    result = rig.download("夜行列车 Movie 8", query=subject["name_cn"], subject_id=123)
    assert result["ok"] is ok, result
    assert len(rig.calls) == int(ok)
