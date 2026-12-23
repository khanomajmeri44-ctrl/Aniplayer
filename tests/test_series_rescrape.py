"""Exercise a rescrape from the stored library item through to persisted provider metadata."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ab_monitor.rules.folder_identity import parse_folder_identity, parse_media_episode
from test_movie_categorization_and_scraper_guards import RecordingBgm, _repo_service


def tv(identifier, name, count, year, alias=""):
    return dict(id=identifier, type=2, name_cn=name, name="", platform="TV", eps=count,
                date=f"{year}-04-01", infobox=[{"key": "别名", "value": [{"v": alias}]}] if alias else [])


def library_item(repo, root, path, count, old=None, season=1, metadata=None, kind="tv", filenames=None):
    meta = dict(scan_file_count=count, scan_episode_count=count, **(metadata or {}))
    title = parse_folder_identity(path.split("/")[0])["title"]
    item = repo.upsert_item(root["id"], path, dict(title=title, folder_name=Path(path).name, season=season,
                                                 installment_kind=kind, metadata=meta))
    for i, name in enumerate(filenames or [f"Release - {n:02}.mp4" for n in range(1, count+1)], 1):
        repo.upsert_file(item["id"], name, dict(filename=Path(name).name, fingerprint=str(i), episode=parse_media_episode(name)[0]))
    if old:
        item = repo.apply_item_metadata(item["id"], dict(title=old["name_cn"], bangumi_subject_id=old["id"],
                                                         metadata={**meta, "platform": "TV", "eps": old["eps"]}),
                                        state="matched", confidence=1)
    return item["id"]


@pytest.mark.parametrize("pin", [None, "provider_hints", "binding_confirmed", "scan_provider_hints", "manual"])
def test_rescrape_corrects_unrelated_automatic_match_but_keeps_user_evidence(tmp_path, pin):
    old, actual = tv(10, "暮色迷城", 11, 2014), tv(20, "群星旅团", 12, 2015)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, actual]))
    override: dict[str, Any] = {}
    if pin:
        override[pin] = ({"title": "保持片名"} if pin == "manual" else 10 if pin == "binding_confirmed"
                         else {"bangumi_subject_id": 10})
    identifier = library_item(repo, root, "群星旅团/Season 1", 12, old, metadata=override)
    result = service.scrape_item(identifier, force=True)
    assert result["scrape_state"] == "matched"
    assert result["bangumi_subject_id"] == (10 if pin else 20)
    if not pin:
        assert result["title"] == "群星旅团"
        assert result["metadata"]["eps"] == 12


def test_rescrape_keeps_prior_match_during_outage_or_weak_translation(tmp_path):
    old, other = tv(10, "星空下", 12, 2020), tv(11, "星之海", 12, 2022)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, other]))
    identifier = library_item(repo, root, "天空之约/Season 1", 12, old)
    assert service.scrape_item(identifier)["bangumi_subject_id"] == 10


def test_explicit_alias_for_same_series_beats_suffix_guess_and_earlier_binding(tmp_path):
    actual = tv(20, "银河航线 晨星", 12, 2017, "银河航线 第二季")
    wrong = tv(21, "银河航线F", 12, 2020)
    rows = [wrong, tv(22, "另一部", 12, 2018, "遥远故事 第二季"), actual, tv(19, "银河航线", 12, 2016)]
    service, repo, root = _repo_service(tmp_path, RecordingBgm(rows))
    identifier = library_item(repo, root, "银河航线/第二季", 12, wrong, 2)
    result = service.scrape_item(identifier)
    assert result["bangumi_subject_id"] == 20
    assert result["season"] == 2


def test_roman_sequel_replaces_stale_season_number_and_persists_together(tmp_path):
    old, actual = tv(10, "短歌", 18, 2017), tv(11, "短歌：", 9, 2019, "Tanka 2nd Season")
    old["name"], actual["name"] = "タンカ", "タンカ："
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, actual]))
    identifier = library_item(repo, root, "[Studio] Tanka II [1080p]", 9, old)
    result = service.scrape_item(identifier)
    assert (result["bangumi_subject_id"], result["season"], result["metadata"]["eps"]) == (11, 2, 9)


def test_unnumbered_arcs_reordered_only_with_complete_sibling_evidence(tmp_path):
    old, first = tv(50, "错误系列", 20, 2014), tv(51, "星海信使", 22, 2017)
    early, late = tv(52, "星海信使 浪花篇", 15, 2018), tv(53, "星海信使 雪山篇", 11, 2019)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, first, early, late]))
    two = library_item(repo, root, "星海信使/Season 2", 11, old, 2)
    three = library_item(repo, root, "星海信使/Season 3", 15, old, 3)
    assert service.scrape_item(two)["bangumi_subject_id"] == 53
    assert service.scrape_item(three)["bangumi_subject_id"] == 52
    assert repo.get_item(two)["season"] == 2


def test_mixed_tv_pack_uses_bilingual_parent_evidence_not_the_bonus_suffix(tmp_path):
    actual = tv(35, "春日记", 12, 2015)
    actual["name"] = "はるにっき"

    class Provider(RecordingBgm):
        def search_subject(self, query, **kw):
            return {"data": [actual] if query == "春日记" else [tv(36, "夏之诗", 12, 2010)]}

    service, repo, root = _repo_service(tmp_path, Provider([actual]))
    folder = "[Studio] Haru Nikki - TV + SP"
    assert parse_folder_identity(folder)["installment_kind"] == "tv"
    assert parse_folder_identity("Haru Nikki SP")["installment_kind"] == "sp"
    path = f"春日记/{folder}"
    assert service._item_folder(tmp_path, tmp_path / path / "01.mp4", "auto") == tmp_path / path
    identifier = library_item(repo, root, path, 1, kind="sp")
    repo.upsert_item(root["id"], path, dict(title="Haru Nikki - TV + SP"))
    item = service.scrape_item(identifier)
    assert (item["scrape_state"], item["installment_kind"], item["bangumi_subject_id"]) == ("matched", "tv", 35)


@pytest.mark.parametrize(("mode", "expected"), [
    ("unique", 40), ("ambiguous", None), ("incomplete", None), ("mismatch", None), ("anime", 41),
])
def test_non_anime_fallback_requires_an_exact_unique_match_and_complete_numbering(tmp_path, mode, expected):
    live = dict(tv(40, "海边诊所", 8, 2013), type=6)
    anime = tv(41, "海边诊所", 8, 2020)
    if mode == "mismatch":
        live["name_cn"] += " 外传"

    class Provider(RecordingBgm):
        def search_subject(self, query, types=None, **kw):
            if types == [6]:
                return {"data": [live, dict(live, id=43)] if mode == "ambiguous" else [live]}
            return {"data": [anime] if mode == "anime" else [tv(42, "城市猎人", 8, 2021)]}

    service, repo, root = _repo_service(tmp_path, Provider([live, anime]))
    identifier = library_item(repo, root, "海边诊所", 5 if mode == "incomplete" else 8)
    result = service.scrape_item(identifier)
    assert result["bangumi_subject_id"] == expected
    assert (result["scrape_state"] == "matched") == (expected is not None)


def test_conflicting_season_aliases_stay_in_review_without_overriding_an_existing_choice(tmp_path):
    rows = [tv(51, "银河航线 冰岛", 9, 2010, "银河航线 第二季"), tv(52, "银河航线 月色", 9, 2020, "银河航线 第2期")]
    service, repo, root = _repo_service(tmp_path, RecordingBgm(rows))
    identifier = library_item(repo, root, "银河航线/Season 2", 9, season=2)
    result = service.scrape_item(identifier)
    assert result["scrape_state"] == "review"
    assert not result["bangumi_subject_id"]
    assert len(repo.list_reviews()[0]["candidates"]) == 2


def test_partial_sibling_or_other_root_cannot_overrule_chronology(tmp_path):
    rows = [tv(41, "平行轨迹", 14, 2011), tv(42, "平行轨迹 海篇", 12, 2014), tv(43, "平行轨迹 风篇", 9, 2017)]
    service, repo, root = _repo_service(tmp_path, RecordingBgm(rows))
    identifier = library_item(repo, root, "平行轨迹/Season 2", 9, season=2)
    library_item(repo, root, "平行轨迹/Season 3", 11, season=3)
    assert service.scrape_item(identifier)["bangumi_subject_id"] == 42


def test_typed_lookup_does_not_turn_a_query_error_or_wrong_type_into_a_match(tmp_path):
    wrong = tv(10, "海边诊所", 6, 2015)

    class Provider(RecordingBgm):
        def search_subject(self, query, types=None, **kw):
            if types != [6]:
                raise TimeoutError
            return {"data": [wrong]}

    service, repo, root = _repo_service(tmp_path, Provider([wrong]))
    identifier = library_item(repo, root, "海边诊所", 6)
    assert not service.scrape_item(identifier)["bangumi_subject_id"]


@pytest.mark.parametrize(("folder", "filenames", "season"), [
    ("银河航线", ["Orbits S03 - 09.mkv"], 3),
    ("银河航线 黎明 2nd 4", [f"Orbits Dawn 2nd {n:02}.mkv" for n in range(1, 8)], 2),
])
def test_unanimous_release_season_can_repair_stored_season_and_outweigh_collection_index(tmp_path, folder, filenames, season):
    title = "银河航线" if season == 3 else "银河航线 黎明"
    old = tv(11, title, 11, 2014)
    actual = tv(12, f"{title} 第{season}季", 10, 2018)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, actual]))
    identifier = library_item(repo, root, folder, len(filenames), old, filenames=filenames)
    result = service.scrape_item(identifier)
    assert (result["bangumi_subject_id"], result["season"]) == (12, season)


def test_mixed_file_seasons_do_not_change_the_bound_installment(tmp_path):
    old, sequel = tv(11, "银河航线", 11, 2014), tv(12, "银河航线 第三季", 10, 2018)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, sequel]))
    identifier = library_item(repo, root, "银河航线", 2, old, filenames=["Orbits S03 - 09.mkv", "Orbits S02 - 10.mkv"])
    result = service.scrape_item(identifier)
    assert (result["bangumi_subject_id"], result["season"]) == (11, 1)


@pytest.mark.parametrize("title", ["Spiral Notes", "Space Run", "Specialist", "Moviegoers", "Ovation"])
def test_english_title_prefixes_are_not_release_markers(title):
    assert parse_folder_identity(title)["title"] == title
    assert parse_folder_identity(title)["installment_kind"] == "tv"


def test_season_evidence_does_not_cross_roots_or_similar_folder_names(tmp_path):
    first, early, late = tv(10, "群山之间", 17, 2015), tv(11, "群山之间 山顶", 12, 2017), tv(12, "群山之间 海边", 8, 2018)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([first, early, late]))
    other = repo.create_root({"name": "other", "host_path": str(tmp_path / "other")})
    two = library_item(repo, root, "群山之间/Season 2", 8, season=2)
    library_item(repo, root, "群山之间特别版/Season 3", 12, season=3)
    library_item(repo, other, "群山之间/Season 3", 12, season=3)
    assert service.scrape_item(two)["bangumi_subject_id"] == 11


@pytest.mark.parametrize(("series", "marker", "season", "expected"), [
    ("Short Voyage", "", 1, 32), ("Short Voyage", " S2", 2, 33), ("Various", " S2", 2, 31),
])
def test_numbered_short_series_uses_a_repeated_filename_alias_not_the_parent_show(tmp_path, series, marker, season, expected):
    old = tv(31, "远洋物语", 13, 2019)
    early = tv(32, "远洋小剧场", 12, 2022, "Short Voyage")
    late = tv(33, "远洋小剧场 第二季", 12, 2024, "Short Voyage 2")
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, early, late]))
    filenames = [f"[Group][{series}{marker}][{n:02}][1080p].mp4" for n in range(1, 5)]
    identifier = library_item(repo, root, "远洋物语/短篇动画", 4, old, kind="sp", filenames=filenames)
    result = service.scrape_item(identifier)
    assert result["bangumi_subject_id"] == expected
    assert result["installment_kind"] == "sp"
    if expected != 31:
        assert result["season"] == season


@pytest.mark.parametrize("failure", ["network", "bad_detail", "bad_episode", "episode_timeout"])
def test_failed_refresh_keeps_pending_choices_and_review_state(tmp_path, failure):
    current = tv(24, "夜帆日记", 8, 2024)
    alternative = tv(25, "夜帆日记 外传", 8, 2025)

    class InterruptedProvider(RecordingBgm):
        def search_subject(self, *args, **kwargs):
            if failure == "network":
                raise TimeoutError("unavailable")
            return {"data": [current]}

        def subject(self, subject_id, **kwargs):
            return alternative if failure == "bad_detail" else current

        def episodes(self, subject_id, **kwargs):
            if failure == "episode_timeout":
                raise TimeoutError("episode lookup timed out")
            return [{"id": 42, "sort": 1, "subject_id": alternative["id"]}]

    service, repo, root = _repo_service(tmp_path, InterruptedProvider([current]))
    identifier = library_item(repo, root, "夜帆日记", 8)
    repo.apply_item_metadata(identifier, {}, state="review", confidence=0.72)
    repo.replace_candidates(identifier, [
        dict(provider="bangumi", provider_id="25", score=0.72, title=alternative["name_cn"], payload=alternative),
    ])
    previous = repo.list_reviews()[0]["candidates"]
    result = service.scrape_item(identifier, force=failure != "episode_timeout")
    assert result["scrape_state"] == "review" and not result["bangumi_subject_id"]
    assert repo.list_reviews()[0]["candidates"] == previous
    assert result["metadata"]["scrape_errors"] and result["match_confidence"] == 0.72


def test_mixed_titles_in_bonus_folder_do_not_move_the_entire_folder_to_one_show(tmp_path):
    old = tv(31, "远洋物语", 13, 2019)
    short = tv(32, "远洋小剧场", 12, 2022, "Short Voyage")
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, short]))
    files = [f"[Group][{series}][{n:02}][1080p].mp4"
             for series in ("Short Voyage", "Another Story") for n in range(1, 5)]
    identifier = library_item(repo, root, "远洋物语/短篇动画", len(files), old, kind="sp", filenames=files)
    assert service.scrape_item(identifier)["bangumi_subject_id"] == old["id"]


def test_non_anime_fallback_cannot_replace_a_previously_matched_animated_series(tmp_path):
    old = tv(31, "海岛动画", 12, 2018)
    live = dict(tv(32, "海边诊所", 12, 2023), type=6)

    class Provider(RecordingBgm):
        def search_subject(self, query, types=None, **kw):
            return {"data": [live] if types == [6] else [old]}

    provider = Provider([live, old])
    service, repo, root = _repo_service(tmp_path, provider)
    identifier = library_item(repo, root, "海边诊所", 12, old)
    result = service.scrape_item(identifier)
    assert result["bangumi_subject_id"] == old["id"]


@pytest.mark.parametrize(("child", "leaf", "format_name", "expected"), [
    ("飞往深海", "全集.mp4", "剧场版", "movie"),
    ("New Planet", "OVA.mkv", "OVA", "ova"),
    ("其他集", "OVA.mkv", "OVA", "tv"),
    ("New Planet", "01.mkv", "OVA", "tv"),
    ("New Planet", "OVA.mkv", "TV", "tv"),
])
def test_nested_edition_requires_both_child_title_and_format(tmp_path, child, leaf, format_name, expected):
    parent = tv(10, "银河航线", 12, 2018)
    special = dict(tv(11, "银河航线 New Planet", 1, 2023, "银河航线 剧场版 飞往深海"),
                   platform=format_name)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([parent, special]))
    identifier = library_item(repo, root, "银河航线", 1, parent, filenames=[f"{child}/{leaf}"])
    result = service.scrape_item(identifier)
    assert (result["bangumi_subject_id"], result["installment_kind"]) == (10 if expected == "tv" else 11, expected)


@pytest.mark.parametrize("mixed", [False, True])
def test_single_titled_spinoff_directory_uses_its_own_episode_run(tmp_path, mixed):
    old = dict(tv(10, "大陆列车", 1, 2018), platform="剧场版")
    actual = dict(tv(11, "Other Planet", 3, 2023), platform="WEB")
    service, repo, root = _repo_service(tmp_path, RecordingBgm([old, actual]))
    names = [f"外传《Other Planet》/[Team][Other Planet][{n:02} - Day {n}][1080p][x264 AAC].mkv" for n in range(1, 4)]
    if mixed:
        names.append("大陆列车 [Movie].mkv")
    identifier = library_item(repo, root, "大陆列车", len(names), old, kind="movie", filenames=names)
    result = service.scrape_item(identifier)
    assert (result["bangumi_subject_id"], result["installment_kind"]) == ((10, "movie") if mixed else (11, "tv"))


@pytest.mark.parametrize("conflict", [False, True])
def test_parent_release_with_same_subtitle_and_overlapping_child_episodes(tmp_path, conflict):
    original = tv(10, "暮光城", 12, 2018)
    arc = tv(11, "暮光城 第三季 归途篇", 6, 2023)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([original, arc]))
    names = [f"Night - {n:02}.mkv" for n in range(31, 37)]
    names += [f"Night 3rd Season - {n:02}.mkv" for n in (5, 6)]
    if conflict:
        names.append("Night S02E02.mkv")
    identifier = library_item(repo, root, "暮光城 归途篇", len(names), original, filenames=names)
    library_item(repo, root, "暮光城 归途篇/Season 3", 6, arc, season=3,
                 filenames=[f"Night S03E{n:02}.mkv" for n in range(31, 37)])
    result = service.scrape_item(identifier)
    assert (result["bangumi_subject_id"], result["season"]) == ((10, 1) if conflict else (11, 3))


@pytest.mark.parametrize("failure", [False, True])
def test_repeated_rescrape_with_a_cold_search_cache_can_still_verify_the_bound_subject(tmp_path, failure):
    bound = dict(tv(44, "山间诊所", 8, 2022), type=6)

    class Provider(RecordingBgm):
        def search_subject(self, query, types=None, **kw):
            return {"data": []}

        def subject(self, identifier, **kw):
            if failure:
                raise TimeoutError("provider unavailable")
            return super().subject(identifier, **kw)

    service, repo, root = _repo_service(tmp_path, Provider([bound]))
    identifier = library_item(repo, root, "山间诊所", 8, bound)
    result = service.scrape_item(identifier, force=True)
    assert (result["scrape_state"], result["bangumi_subject_id"]) == ("matched", 44)
    assert bool(result["metadata"].get("scrape_errors")) == failure
    if not failure:
        assert result["metadata"]["air_date"] == bound["date"]


def test_ova_chapters_in_original_language_are_reviewed_before_unrelated_music_clips(tmp_path):
    first = dict(tv(27, "雾中山谷 翡翠之森", 2, 2009), name="霞の谷 鉱石世界への招待", platform="OVA")
    last = dict(tv(28, "雾中山谷 水晶之城", 3, 2012), name="霞の谷 消えた城を探して", platform="OVA")
    promo = dict(tv(29, "霞の谷 MV", 1, 2008), platform="其他")
    later = dict(tv(30, "雾中山谷 前传", 2, 2020), name="霞の谷 最後の伝説", platform="OVA")
    service, repo, root = _repo_service(tmp_path, RecordingBgm([promo, later, last, first]))
    identifier = library_item(repo, root, "霞の谷", 5)
    result = service.scrape_item(identifier)
    assert result["scrape_state"] == "review" and not result["bangumi_subject_id"]
    choices = repo.list_reviews()[0]["candidates"]
    assert {c["provider_id"] for c in choices[:2]} == {"27", "28"}
    assert all(c["score"] < 0.88 for c in choices)


def test_dated_live_performances_retain_both_events_for_review_not_the_entire_franchise(tmp_path):
    live = [dict(tv(i, "晨星物语 " + title, 1, year), type=6, platform="演出")
            for i, title, year in [(11, "首场", 2015), (12, "再会", 2018), (13, "返场", 2024)]]

    class Provider(RecordingBgm):
        def search_subject(self, query, types=None, **kw):
            return {"data": live if types == [6] else []}

    service, repo, root = _repo_service(tmp_path, Provider(live))
    names = ["Stars (Concert.2015-04-01) [1].mkv", "Stars (Concert.2015-04-01) [2].mkv",
             "Stars (Concert.2018-04-01).mkv"]
    identifier = library_item(repo, root, "晨星物语Concert", len(names), filenames=names)
    result = service.scrape_item(identifier)
    assert result["scrape_state"] == "review" and not result["bangumi_subject_id"]
    assert {c["provider_id"] for c in repo.list_reviews()[0]["candidates"]} == {"11", "12"}


@pytest.mark.parametrize(("suffix", "length", "expected"), [
    (" SP", 8, ("tv", 50)), (" 特别篇", 8, ("tv", 50)), (" SP", 1, ("sp", 51)),
])
def test_parent_special_label_must_not_capture_a_complete_main_series(tmp_path, suffix, length, expected):
    title = "南风档案"
    main = tv(50, title, 8, 2019)
    bonus = tv(51, title + suffix, 1, 2022)
    service, repo, root = _repo_service(tmp_path, RecordingBgm([bonus, main]))
    identifier = library_item(repo, root, title + suffix, length, kind="sp")
    result = service.scrape_item(identifier)
    assert (result["installment_kind"], result["bangumi_subject_id"]) == expected


@pytest.mark.parametrize("failure", ["timeout", "empty", "invalid", "new_subject"])
def test_incremental_refresh_cannot_discard_existing_episode_details(tmp_path, failure):
    actual = tv(22, "晚星航线", 6, 2021)
    previous = tv(23, "独角兽森林", 7, 2015) if failure == "new_subject" else actual

    class Provider(RecordingBgm):
        def episodes(self, subject_id, **kwargs):
            if failure == "empty":
                return []
            if failure == "invalid":
                return [{"sort": "unknown"}]
            raise TimeoutError("temporarily unavailable")

    provider = Provider([previous, actual])
    service, repo, root = _repo_service(tmp_path, provider)
    details = [{"episode": 0, "provider_id": 1001, "title": "序幕"}, {"episode": 1, "provider_id": 1002}]
    identifier = library_item(repo, root, "晚星航线/Season 1", 6, previous, metadata={"episodes": details})
    result = service.scrape_item(identifier)
    assert result["scrape_state"] == "matched" and result["bangumi_subject_id"] == previous["id"]
    assert result["metadata"]["episodes"] == details
    assert result["metadata"]["scrape_errors"]

    provider.episodes = lambda subject_id, **kwargs: [{"id": 1050, "subject_id": subject_id, "sort": 1}]
    recovered = service.scrape_item(identifier)
    assert recovered["bangumi_subject_id"] == actual["id"]
    assert [e["provider_id"] for e in recovered["metadata"]["episodes"]] == [1050]
    assert not recovered["metadata"].get("scrape_errors")


@pytest.mark.parametrize("failure", ["timeout", "empty", "show", "season", "episode_show", "episode_season", None])
def test_tmdb_incremental_scrape_validates_existing_series_and_season(tmp_path, failure):
    class Provider:
        def enabled(self):
            return True

        def search(self, *args, **kwargs):
            return [{"name": "天际列车", "media_type": "tv", "id": 36}]

        def detail(self, *args, **kwargs):
            return {"id": 99 if failure == "show" else 36, "name": "天际列车"}

        def season(self, *args, **kwargs):
            if failure == "timeout":
                raise TimeoutError("season unavailable")
            episode = dict(id=120, show_id=50 if failure == "episode_show" else 36,
                           episode_number=1, season_number=3 if failure == "episode_season" else 2)
            return {"season_number": 1 if failure == "season" else 2, "episodes": [] if failure == "empty" else [episode]}

    service, repo, root = _repo_service(tmp_path, RecordingBgm([]), tmdb=Provider())
    identifier = library_item(repo, root, "天际列车/第二季", 8, season=2)
    previous = [{"episode": 1, "provider_id": 110, "title": "起点"}]
    repo.apply_item_metadata(identifier, {"tmdb_id": 36, "tmdb_media_type": "tv", "metadata": {"episodes": previous}},
                             state="matched", confidence=1)
    result = service.scrape_item(identifier)
    assert (result["tmdb_id"], result["season"], result["scrape_state"]) == (36, 2, "matched")
    if failure:
        assert result["metadata"]["episodes"] == previous and result["metadata"]["scrape_errors"]
    else:
        assert [e["provider_id"] for e in result["metadata"]["episodes"]] == [120]
        assert not result["metadata"].get("scrape_errors")
