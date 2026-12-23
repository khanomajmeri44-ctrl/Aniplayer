"""Reproduce cross-language search misses using the scan and provider cache contracts."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from ab_monitor.services.fetch_intake import normalize_fetch_title
from ab_monitor.services.movie_search import recover_movie
from test_media_frame_identify import MemoryCache
from test_movie_categorization_and_scraper_guards import RecordingBgm, _repo_service

FOLDER = "星际列车"
TITLE = "Galaxy Train Movie 8 Northern Lights"


def film(n, **fields):
    return dict(
        {
            "id": 100 + n,
            "type": 2,
            "platform": "剧场版",
            "eps": 1,
            "date": "2024-10-01",
            "name_cn": FOLDER + (" 极光" if n == 8 else " 星海"),
            "name": "銀河列車",
            "infobox": [{"key": "别名", "value": [{"v": f"{FOLDER} M{n}"}]}],
        },
        **fields,
    )


def setup_case(tmp_path, old=False):
    bgm = RecordingBgm([film(7)], {108: film(8), 107: film(7)})
    service, repo, root = _repo_service(tmp_path, bgm)
    meta = {"scan_movie_title": TITLE, "scan_episode_count": 1, "scan_file_count": 3}
    item = repo.upsert_item(
        root["id"],
        FOLDER,
        dict(folder_name=FOLDER, title=TITLE, season=1, installment_kind="movie", metadata=meta, scrape_state="review"),
    )
    if old:
        item = repo.apply_item_metadata(
            item["id"],
            dict(
                title=FOLDER,
                year=1997,
                bangumi_subject_id=81,
                installment_kind="tv",
                metadata={**meta, "platform": "TV", "eps": 1000},
            ),
            state="matched",
            confidence=0.9,
        )
    return service, repo, item, bgm


@pytest.mark.parametrize("old", [True, False])
def test_real_search_miss_uses_related_film_alias(tmp_path, old):
    service, repo, item, bgm = setup_case(tmp_path, old)
    repo.state.set_cache("search", FOLDER, {"data": [dict(id=81, name_cn=FOLDER)]})
    repo.state.set_cache("related_subjects", "81", [film(7), film(8), film(8, id=991, type=1)])
    for n in (7, 8):
        repo.state.set_cache("subjects", str(100 + n), film(n))
    result = service.scrape_item(item["id"], force=True)
    assert result["scrape_state"] == "matched"
    assert result["bangumi_subject_id"] == 108 and result["installment_kind"] == "movie"
    assert result["title"] == film(8)["name_cn"]
    assert result["metadata"]["official_completed"]
    assert all("M8" not in s for s in bgm.queries)
    assert service.scrape_item(item["id"])["bangumi_subject_id"] == 108


@pytest.mark.parametrize("mode", ["normal", "changed", "ambiguous", "unrelated", "novel", "wrong", "cancel"])
def test_localized_second_search_requires_unique_matching_alias(tmp_path, mode):
    service, _, item, bgm = setup_case(tmp_path)
    extra = film(8)
    hits = [extra]
    if mode == "changed":
        bgm._subjects[108] = film(7, id=108)
    if mode == "ambiguous":
        hits.append(film(8, id=109))
    if mode == "unrelated":
        extra["infobox"][0]["value"][0]["v"] = "Other M8"
    if mode == "novel":
        extra["type"] = 1
    if mode == "wrong":
        hits = [film(7)]

    def search(query, **kwargs):
        if query == FOLDER + " M8":
            if mode == "cancel":
                raise InterruptedError()
            return {"data": hits}
        return {"data": [film(7)]}

    bgm.search_subject = search
    if mode == "cancel":
        with pytest.raises(InterruptedError):
            service.scrape_item(item["id"])
        return
    result = service.scrape_item(item["id"])
    assert result["bangumi_subject_id"] == (108 if mode == "normal" else None)


@pytest.mark.parametrize("verified", [True, False])
def test_ai_queries_are_bounded_and_not_binding_evidence(tmp_path, verified):
    service, _, item, bgm = setup_case(tmp_path)
    calls = []

    def chat(*args, **kwargs):
        calls.append(1)
        return {"titles": ["https://invalid", film(8)["name_cn"], "銀河列車 劇場版", "more"], "provider_id": 777}

    service.runtime.media_catalog = replace(
        service.runtime.media_catalog,
        cache=MemoryCache(),
        model=lambda: SimpleNamespace(available=lambda: True, chat_json=chat),
    )

    def search(query, **kwargs):
        bgm.queries.append(query)
        if query == film(8)["name_cn"]:
            return {"data": [film(8) if verified else film(8, infobox=[])]}
        return {"data": []}

    bgm.search_subject = search
    recover_movie(service, item, [], assist=False, old_id=None)
    assert not calls
    for _ in range(2):
        rows = recover_movie(service, item, [], assist=True, old_id=None)
        assert len(rows) == 1 and rows[0]["provider_id"] == "108"
        assert (rows[0]["score"] >= 0.88) == verified
    assert len(calls) == 1 and "more" not in bgm.queries and "https://invalid" not in bgm.queries


def test_corrected_identity_reaches_both_ai_stages(tmp_path, monkeypatch):
    service, repo, item, bgm = setup_case(tmp_path, True)
    root = repo.get_root(item["root_id"])
    monkeypatch.setattr(repo, "get_root", lambda *_: {**root, "llm_assist": True})
    seen = []

    def record(current, rows):
        seen.append((current["title"], current["installment_kind"], current["year"], current["bangumi_subject_id"]))

    monkeypatch.setattr(service, "_frame_identify_enabled", lambda: True)
    monkeypatch.setattr(service, "_identify_by_frames", record)
    monkeypatch.setattr(service, "_llm_rank_candidates", lambda i, r: record(i, r) or r)
    bgm._rows = [film(7, infobox=[])]
    service.scrape_item(item["id"])
    assert seen == [(TITLE, "movie", None, None)] * 2


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("[Studio][天际 剧场版 5][黑夜][BDRip]", "天际 剧场版 5 黑夜"),
        ("[Group][星空][Movie 3 Black Night][1080p]", "星空 Movie 3 Black Night"),
        ("[Team][星空][剧场版][3][月光][正片+SP][1080p]", "星空 剧场版 3 月光"),
    ],
)
def test_keep_download_subtitle(raw, expected):
    assert normalize_fetch_title(raw) == expected


def test_conflicting_ordinal_in_alias_beats_high_search_score(tmp_path):
    service, _, item, _ = setup_case(tmp_path)
    row = dict(provider_id="107", payload=film(7), score=1.0)
    result = recover_movie(service, item, [row], assist=False, old_id=None)
    assert result[0]["score"] < 0.88 and result[0]["structural_conflict"]


def test_unrelated_parent_cannot_override_explicit_film_name(tmp_path):
    service, _, item, bgm = setup_case(tmp_path)
    bgm._rows = [film(8)]
    other = "极地追踪 Movie 8 冬日"
    item.update(title=other, metadata={"scan_movie_title": other})
    assert not recover_movie(service, item, [], assist=False, old_id=None)


@pytest.mark.parametrize(
    "hint",
    [{"manual": {"title": "Edited"}}, {"binding_confirmed": 44}, {"scan_provider_hints": {"bangumi_subject_id": 45}}],
)
def test_explicit_binding_never_triggers_alias_search(tmp_path, hint):
    service, _, item, bgm = setup_case(tmp_path)
    item["metadata"].update(hint)
    assert not recover_movie(service, item, [], assist=True, old_id=None)
    assert not bgm.queries
