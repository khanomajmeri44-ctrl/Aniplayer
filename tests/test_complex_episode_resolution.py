from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.catalog.cumulative_seasons import route_cumulative_seasons
from ab_monitor.catalog.episode_mapping import EpisodeMappingService
from ab_monitor.catalog.media_projection import MediaCatalogProjection
from ab_monitor.catalog.projection import episode_matches_season
from ab_monitor.playback.sources import PlaybackSourcesService
from ab_monitor.rules.episode_evidence import directory_numbers
from ab_monitor.rules.episodes import episode_numbering_plan
from ab_monitor.rules.folder_identity import directory_installment_identity, parse_folder_identity, parse_media_episode
from ab_monitor.rules.scrape_evidence import incompatible_candidate, source_identity
from ab_monitor.subscriptions.title_parser import parse_release_title


def project(tmp_path, names, season=1, start=1, count=4, kind="tv", folder=None, durations=None):
    folder = folder or f"Demo/Season {season}"
    base = tmp_path / folder
    base.mkdir(parents=True, exist_ok=True)
    item = dict(id=season, title=f"Demo 第{season}季", library_key=f"x{season}", relative_path=folder,
                season=season, root_id=1, scrape_state="matched", installment_kind=kind, bangumi_subject_id=100 + season,
                metadata={"eps": count, "episodes": [dict(episode=n, airdate="2020-01-01") for n in range(start, start+count)]})
    files = []
    for n, name in enumerate(names):
        (base / name).write_bytes(b"test")
        files.append(dict(id=n, filename=name, relative_path=name, size=4, episode_kind="tv", episode=None,
                          media_info={"duration": (durations or {}).get(name, 1450)}))
    projection = MediaCatalogProjection(SimpleNamespace(), lambda _: {}, lambda _: None)
    return item, projection._virtual_item(item, files=files, root={"host_path": str(tmp_path)})


def sources(tmp_path, row, episode, kind="tv"):
    service = PlaybackSourcesService(configuration=lambda: SimpleNamespace(downloads_host=tmp_path),
                                     status=lambda _: row, refresh=lambda **kw: None,
                                     validator=lambda path: path.is_relative_to(tmp_path))
    return [f["name"] for f in service.video_candidates_for_item(row, episode, kind)]


@pytest.mark.parametrize(("prefix", "season"), [("Demo 第五季", 5), ("Demo S2 - 09", 2), ("Demo! 3", 3)])
def test_restarted_season_is_playable_without_accepting_foreign_season(tmp_path, prefix, season):
    name = f"{prefix} S01E02.mkv"
    _, view = project(tmp_path, [name, "Other S06E02.mkv"], season)
    assert sources(tmp_path, view, 2) == [name]
    assert not episode_matches_season({"name": "Other S01E02.mkv"}, season, 12)


def test_volume_and_bonus_not_spurious_movie_seasons(tmp_path):
    name = "Concert Ⅱ Final.mkv"
    _, view = project(tmp_path, [name, "Concert [SP01].mkv", "Concert [PV].mkv"], kind="movie", count=1)
    assert sources(tmp_path, view, 1) == [name]


def test_joint_numbering_preserves_evidence_and_keeps_combined_card(tmp_path):
    names = [f"Demo.S02E07.2025. S02E{n:02d}.mkv" for n in range(5, 11)]
    _, view = project(tmp_path, [*names, "Demo [01-04][Pre-air].mp4"], 2, count=10)
    assert view["local"]["episodes"] == [1, *range(5, 11)]
    assert view["episode_statuses"][0]["episode_end"] == 4
    assert sources(tmp_path, view, 9) == [names[4]]
    assert not directory_numbers([f"S01E{i} S01E{i+2}.mp4" for i in range(1, 5)])


def test_leading_titles_are_scoped_to_one_directory(tmp_path):
    names = [f"{n:02d} 任务{n} 标题_高清 1080P.mkv" for n in range(11, 15)]
    _, view = project(tmp_path, names, 2, 11)
    assert view["summary"]["landed_count"] == 4
    assert sources(tmp_path, view, 13) == [names[2]]
    assert not directory_numbers(["a/01 test.mkv", "a/02 title.mkv", "b/03 title.mp4", "2024 New.mkv"])


def test_cumulative_reassignment_keeps_paths_and_missing_gap(tmp_path):
    first = project(tmp_path, [f"Demo S01E{n:02d}.mkv" for n in [1,2,3,4,6,7,9]])
    second = project(tmp_path, ["Demo S02E05.mkv"], 2, 5, 5)
    route_cumulative_seasons([first, second])
    assert first[1]["local"]["episodes"] == [1, 2, 3, 4]
    assert second[1]["local"]["episodes"] == [5, 6, 7, 9]
    assert sources(tmp_path, second[1], 9) == ["Demo S01E09.mkv"]
    assert not sources(tmp_path, second[1], 8)
    assert second[1]["summary"]["missing_count_estimate"] == 1


def test_no_reassignment_for_an_isolated_bonus_or_overlapping_ranges(tmp_path):
    first = project(tmp_path, ["Demo S01E05.mkv"])
    second = project(tmp_path, ["Demo S02E06.mkv"], 2, 5)
    route_cumulative_seasons([first, second])
    assert not sources(tmp_path, second[1], 5)
    assert first[1]["summary"]["landed_count"] == 0


def test_low_confidence_cache_cannot_upgrade_itself():
    cache = SimpleNamespace(get=lambda *args: dict(kind="tv", episode=2, confidence=.4))
    mapping = EpisodeMappingService(cache, dict, lambda: None)
    file = dict(kind="video", name="unknown.mp4")
    mapping.resolve_low_confidence_episode_mappings({"files": [file]}, [{"sort": 2}], [], {"id": 2})
    assert "episode" not in file


@pytest.mark.parametrize("marker", ["总第", "總第"])
def test_dual_labels_recover_cour_origin(marker):
    labels = [f"Show [3rd - {n}][{marker}{n+40}]" for n in (9, 10)]
    aliases, _ = episode_numbering_plan([dict(sort=n) for n in range(47, 53)], labels)
    assert aliases[8] == 48
    assert parse_media_episode(labels[0]+".mkv")[0] == parse_release_title(labels[0]).episode == 49


def test_fractional_sp_and_nonseason_labels():
    assert parse_release_title("Series SP10.5").episode == 10.5
    assert parse_release_title("Series 第十五话").episode == 15
    assert parse_folder_identity("Series - 14")["season"] == 1
    assert directory_installment_identity("Season 00")["installment_kind"] == "sp"


def test_scrape_conflict_respects_pins():
    item = dict(relative_path="Demo 电影版/Season 1", title="Demo", season=1, bangumi_subject_id=33,
                installment_kind="tv", metadata=dict(platform="TV", scan_episode_count=16))
    assert source_identity(item)["installment_kind"] == "movie"
    assert incompatible_candidate(item, dict(provider="bangumi", candidate_kind="tv", payload=dict(eps=8)))
    item["metadata"]["provider_hints"] = {"bangumi_subject_id": 33}
    assert source_identity(item) is item


def test_never_infer_a_single_tv_episode_for_pack_or_unassigned_special():
    def unexpected(*args):
        raise AssertionError("ineligible files reached AI mapping")

    model = EpisodeMappingService(SimpleNamespace(get=unexpected), dict, unexpected)
    files = [dict(kind="video", name="Title [01-03].mkv"),
             dict(kind="video", name="Show S01E00.mkv", episode_kind="sp"),
             dict(kind="video", name="Title NCOP 03.mp4")]
    model.resolve_low_confidence_episode_mappings({"files": files}, [{"sort": 1}], [], {"id": 2})
    assert not any("episode" in f for f in files)


def test_overflow_is_not_credited_without_official_overlap(tmp_path):
    _, view = project(tmp_path, ["Demo S01E21.mp4", "Demo S01E22.mp4"])
    assert view["summary"]["landed_count"] == 0
    assert view["summary"]["missing_count_estimate"] == 4


def test_overlapping_official_slots_never_move_sibling_files(tmp_path):
    first = project(tmp_path, [f"Demo S01E{n:02d}.mkv" for n in [1, 5, 6, 7]])
    second = project(tmp_path, ["Demo S02E04.mkv"], 2, 4, 4)
    route_cumulative_seasons([first, second])
    assert second[1]["local"]["episodes"] == [4]


@pytest.mark.parametrize("name", ["Demo S01E00.mkv", "Demo 第0話.mp4", "Demo 第零集.mkv", "Demo [00][BD].mkv", "00.mp4", "Demo - 00.mkv"])
def test_prologue_plays_and_only_counts_when_official(tmp_path, name):
    for start, count, expected in [(0, 3, 2), (1, 2, 1)]:
        _, row = project(tmp_path, [name, "Demo S01E01.mkv", "Demo NCOP00.mkv"], start=start, count=count)
        assert sources(tmp_path, row, 0) == [name]
        assert row["summary"]["landed_count"] == expected
        assert row["episode_statuses"][0]["episode"] == 0


@pytest.mark.parametrize("name", ["Demo [01-03][Pre-air].mp4", "Demo 01-03.mp4", "Demo 第1至3集.mkv", "Demo S01E01-E03.mkv", "01~03.mkv"])
def test_combined_video_is_one_card_one_playback(tmp_path, name):
    _, row = project(tmp_path, [name, "04.mp4"])
    assert [s["episode"] for s in row["episode_statuses"]] == [1, 4]
    assert row["episode_statuses"][0]["episode_end"] == 3
    assert sources(tmp_path, row, 1) == [name]
    assert not sources(tmp_path, row, 2)
    assert row["summary"]["landed_count"] == 4


def test_combined_video_keeps_separate_single_and_does_not_parse_release_titles():
    from ab_monitor.rules.combined_video import combined_cards, combined_span
    for name in ["Demo [01-12] S01E02.mp4", "Demo [1080-2160].mkv", "Demo [SP01-03].mkv",
                 "2024-01-04.mp4", "Demo [03-01].mp4", "Demo [01-03][04-06].mkv"]:
        assert combined_span(name) is None
    rows = [dict(episode=i, status="complete" if i < 3 else "missing") for i in range(1, 4)]
    files = [dict(kind="video", name="[01-03].mkv", episode=1, completed=True)]
    combined_cards(rows, files)
    assert [r["episode"] for r in rows] == [1, 2]


def test_season_mix_keeps_both_episode_ones_separate(tmp_path):
    first = project(tmp_path, ["Demo S02E01.mkv", "Demo S01E01.mkv"])
    second = project(tmp_path, ["Demo S02E02.mkv"], 2)
    route_cumulative_seasons([first, second])
    assert sources(tmp_path, first[1], 1) == ["Demo S01E01.mkv"]
    assert sources(tmp_path, second[1], 1) == ["Demo S02E01.mkv"]
    assert second[1]["summary"]["landed_count"] == 2


def test_parent_overflow_requires_overlapping_child_evidence(tmp_path):
    first = project(tmp_path, [f"Demo - {n:02}.mkv" for n in range(11, 15)])
    first[0]["relative_path"] = "Demo"
    second = project(tmp_path, [f"Demo S03E{n}.mkv" for n in range(11, 14)], 3, 11)
    route_cumulative_seasons([first, second])
    assert sources(tmp_path, second[1], 14) == ["Demo - 14.mkv"]
    assert not sources(tmp_path, first[1], 14)
    assert second[1]["summary"]["landed_count"] == 4


def test_zero_requires_explicit_playback_parameter():
    from urllib.parse import urlparse

    from ab_monitor.api.compatibility_handler import CompatibilityHandler
    handler = object.__new__(CompatibilityHandler)
    assert handler.video_query_payload(urlparse("/api/video?bangumi_id=3&episode=0")) == (3, 0, 0, "tv")
    for suffix in ("", "&episode=", "&episode=-1", "&episode=nan"):
        with pytest.raises(ValueError):
            handler.video_query_payload(urlparse("/api/video?bangumi_id=3" + suffix))


def test_subscription_projection_keeps_zero_and_combined_cards():
    from ab_monitor.catalog.projection import build_episode_statuses
    from ab_monitor.rules.episode_evidence import apply_directory_numbers
    files = [dict(name=name, relative=name, episode=ep, episode_kind="tv", completed=True, kind="video", size=32768)
             for name, ep in [("Demo S01E00.mkv", 0), ("Demo [01-03].mkv", None)]]
    apply_directory_numbers(files)
    statuses, _ = build_episode_statuses(3, [{"sort": n} for n in range(1, 4)], {"files": files}, [], [], [], season=1)
    assert [s["episode"] for s in statuses] == [0, 1]
    assert statuses[1]["episode_end"] == 3
    assert all(s["status"] == "complete" for s in statuses)


@pytest.mark.parametrize(("label", "number"), [
    ("【春】示例 12（完结）【字幕】", 12),
    ("示例 ０９（完結）", 9),
    ("Series - 37 v2 [WEB]", 37),
    ("Series ［０４］［1080p］", 4),
])
def test_release_punctuation_and_separate_version_give_the_same_episode_on_disk_and_feed(label, number):
    assert parse_media_episode(label + ".mp4") == (number, 1, "tv")
    assert parse_release_title(label).episode == number


@pytest.mark.parametrize(("label", "number"), [
    ("Show [07_OAV][BD]", 7), ("Title【03-OVA】", 3),
    ("示例 [特別篇] - 02 [1080p]", 2), ("Title [OAD] [02.5]", 2.5),
])
def test_release_special_labels_never_overwrite_the_same_numbered_tv_episode(tmp_path, label, number):
    name = label + ".mkv"
    assert parse_media_episode(name) == (number, 1, "sp")
    release = parse_release_title(label)
    assert (release.episode_kind, release.episode) == ("sp", number)
    main = f"Show S01E{number}.mkv"
    _, row = project(tmp_path, [name, main], count=8)
    assert sources(tmp_path, row, number) == [main]
    assert sources(tmp_path, row, number, "sp") == [name]


@pytest.mark.parametrize("label", [
    "Show [1080_OAV]", "Show [720-OVA]", "Series [OVA] [10bit]", "Series [SP] - 01-05",
    "Series [SP] [PV][01]", "Show 2025（完结）", "Show 720 v2 [BD]", "Show [Menu01v2] [03]",
])
def test_release_noise_never_becomes_an_episode(label):
    assert parse_media_episode(label + ".mkv")[0] is None


@pytest.mark.parametrize("kind", ["sp", "ova"])
def test_standalone_combined_releases_have_one_playback_per_file(tmp_path, kind):
    from ab_monitor.rules.folder_identity import classify_scanned_media_episode

    names = ["01-03.mp4", "04~06.mkv", "[PV] 01-06.mkv"]
    _, view = project(tmp_path, names, count=6, kind=kind)
    assert [(e["episode"], e.get("episode_end")) for e in view["episode_statuses"]] == [(1, 3), (4, 6)]
    assert view["summary"]["landed_count"] == 6
    assert sources(tmp_path, view, 1) == [names[0]]
    assert sources(tmp_path, view, 4) == [names[1]]
    assert not sources(tmp_path, view, 2)
    assert classify_scanned_media_episode(names[1], "", kind, 1)[0] == 4
    assert classify_scanned_media_episode(names[2], "", kind, 1)[0] is None


def test_standalone_numbered_special_plays_without_opening_real_extras(tmp_path):
    _, view = project(tmp_path, ["Title [SP01].mkv", "Title [SP01] PV.mkv"], kind="sp", count=1)
    assert sources(tmp_path, view, 1) == ["Title [SP01].mkv"]
    assert not sources(tmp_path, view, 1, "sp")


def test_repeated_special_placeholder_uses_only_the_varying_column_and_preserves_kind(tmp_path):
    from ab_monitor.rules.episode_evidence import apply_directory_numbers

    names = [f"Series S00E07 - 第7集 - S01E{n:02}.mkv" for n in [1, 2, 4]]
    _, row = project(tmp_path, [*names, "Other S00E08.mkv", "Series S01E02.mp4"])
    assert [s["episode"] for s in row["special_episode_statuses"]] == [1, 2, 4, 8]
    assert sources(tmp_path, row, 2, "sp") == [names[1]]
    assert sources(tmp_path, row, 2) == ["Series S01E02.mp4"]
    rows = [dict(kind="video", episode=7, episode_kind="sp", name=n, relative=n) for n in names]
    rows.append(dict(rows[-1], episode=5, name="Manual.mp4", relative="Manual.mp4", upload_episode_bound=True))
    apply_directory_numbers(rows)
    assert [r["episode"] for r in rows] == [1, 2, 4, 5]
    assert not directory_numbers([f"Series S00E{i:02} S01E{5-i:02}.mkv" for i in [1, 2, 3]])
    assert not directory_numbers([f"Series S01E07 S02E{i:02}.mkv" for i in [1, 2, 3]])


def test_explicit_parent_files_use_the_only_matching_season_and_kind(tmp_path):
    first = project(tmp_path, ["Demo [OVA][02].mkv", "Demo 第三季 [特別篇] - 02.mkv",
                               "Demo S3 - 03.mkv", "Demo S02E01.mkv"])
    first[0]["relative_path"] = "Demo"
    third = project(tmp_path, ["Demo S03E01.mkv"], 3)
    route_cumulative_seasons([first, third])
    assert sources(tmp_path, first[1], 2, "sp") == ["Demo [OVA][02].mkv"]
    assert sources(tmp_path, third[1], 2, "sp") == ["Demo 第三季 [特別篇] - 02.mkv"]
    assert not sources(tmp_path, third[1], 2)
    assert [s["episode"] for s in third[1]["special_episode_statuses"]] == [2]
    assert sources(tmp_path, third[1], 3) == ["Demo S3 - 03.mkv"]
    assert third[1]["summary"]["landed_count"] == 2
    assert not sources(tmp_path, first[1], 1)


def test_ambiguous_parent_and_unknown_season_cannot_fabricate_playable_specials(tmp_path):
    first = project(tmp_path, ["Demo S3 [特別篇] - 01.mkv"])
    first[0]["relative_path"] = "Demo"
    a = project(tmp_path, ["Demo S03E01.mkv"], 3)
    b = project(tmp_path, ["Demo S03E02.mkv"], 3)
    route_cumulative_seasons([first, a, b])
    for _, view in (first, a, b):
        assert not view["special_episode_statuses"]


def test_standalone_subseries_adopts_unanimous_explicit_season_without_mixing_seasons(tmp_path):
    names = ["Demo 短篇 第二季 - 01.mkv", "Demo Shorts S2 - 02.mkv", "Demo [PV].mkv"]
    _, row = project(tmp_path, names, kind="sp", folder="Demo/短篇动画")
    assert row["season"] == 2
    assert sources(tmp_path, row, 1) == [names[0]]
    assert sources(tmp_path, row, 2) == [names[1]]
    _, mixed = project(tmp_path, [*names, "Demo S3 - 01.mkv"], kind="sp", folder="Demo/短篇动画")
    assert mixed["season"] == 1
    assert not any(s["playable"] for s in mixed["episode_statuses"])


@pytest.mark.parametrize("title", ["Road 2030", "夜空的彼端", "Last Station"])
def test_episode_field_can_contain_a_subtitle(tmp_path, title):
    stem = f"[Group][Train][03 - {title}][1080p]"
    assert parse_media_episode(stem + ".mkv") == (3, 1, "tv")
    parsed = parse_release_title(stem)
    assert (parsed.episode, parsed.series_title) == (3, "Train")
    _, row = project(tmp_path, [stem + ".mkv"])
    assert sources(tmp_path, row, 3) == [stem + ".mkv"]


@pytest.mark.parametrize("field", ["10 - 12", "720 - WEB", "01 - BDRip", "10 - bit", "2020 - Winter", "02 - PV"])
def test_a_range_or_technical_field_is_not_an_episode_title(field):
    assert parse_media_episode(f"[Group][Train][{field}][1080p].mkv")[0] is None


def test_other_seasons_without_a_unique_destination_stay_accessible_separately(tmp_path):
    from ab_monitor.playback.bonus import category

    names = ["Demo - 01.mkv", "Demo S2 01.mkv", "Demo S02E02.mkv", "Demo S2 NCOP.mkv"]
    _, row = project(tmp_path, names)
    assert sources(tmp_path, row, 1) == [names[0]]
    assert not sources(tmp_path, row, 2)
    assert [category(Path(f["relative"]), f)
            for f in row["local"]["files"]] == ["", "S02", "S02", "OP / ED"]
    assert row["summary"]["landed_count"] == 1


def test_stamped_extras_cannot_reacquire_an_episode_from_repeated_labels():
    from ab_monitor.rules.episode_evidence import apply_directory_numbers

    names = [f"Show S00E02 - PV S01E{n:02}.mkv" for n in [1, 2, 3]]
    rows = [dict(kind="video", episode=None, episode_kind="sp", name=n, relative=n) for n in names]
    apply_directory_numbers(rows)
    assert all(r["episode"] is None for r in rows)


def test_matching_movie_encodes_are_sources_of_one_feature_not_additional_episodes(tmp_path):
    names = ["[Pack][Star Train][BDRip][1080p][CHS][v1].mkv",
             "[Pack][Star Train][Movie][BDRip][1080p][CHT][v2].mkv",
             "[Pack][Ocean Train][Movie][BDRip][1080p][CHT].mp4",
             "Star Train [PV].mp4"]
    _, row = project(tmp_path, names, count=1, kind="movie")
    assert set(sources(tmp_path, row, 1)) == set(names[:2])
    assert len(row["episode_statuses"]) == row["summary"]["landed_count"] == 1


@pytest.mark.parametrize(("official", "local", "declared", "expected"), [
    ({1, 2, 3}, {1, 2, 3, 4, 5}, 5, 5),
    ({5, 6, 7}, {1, 2, 3, 4, 5}, 5, 1),
    ({0, 1, 2}, {1, 2, 3, 4, 5}, 5, 2),
    ({1, 2, 3}, {1, 2, 3, 4, 5}, 3, 3),
    ({1, 2, 3}, {1, 3, 4, 7}, 5, 2),
])
def test_partial_provider_list_cannot_hide_a_full_numbered_local_run(official, local, declared, expected):
    from ab_monitor.catalog.media_projection import _count_landed_episodes

    assert _count_landed_episodes(local, official, declared) == expected


@pytest.mark.parametrize(("name", "duration", "count", "expected"), [
    ("Studio tour.mp4", 440, 3, "其他特典"),
    ("访客手记.mkv", 700, 3, "其他特典"),
    ("Untitled.mp4", 1350, 3, None),
    ("Missing title.mkv", 500, 4, None),
    ("Incomplete.mp4", 0, 3, None),
    ("Advert [PV].mkv", 120, 3, "PV / CM"),
    ("Demo [SP02].mkv", 540, 3, None),
    ("Other S03E04.mkv", 470, 3, "S03"),
])
def test_unassigned_short_video_needs_a_complete_main_series(tmp_path, name, duration, count, expected):
    episodes = [f"Demo S01E{n:02}.mkv" for n in (1, 2, 3)]
    _, row = project(tmp_path, [*episodes, name], count=count, durations={name: duration})
    playback = PlaybackSourcesService(
        configuration=lambda: SimpleNamespace(downloads_host=tmp_path), status=lambda _: row, refresh=lambda: None,
        validator=lambda path: path.is_relative_to(tmp_path),
    )
    assert row["summary"]["landed_count"] == 3
    assert [f["name"] for f in playback.video_candidates_for_item(row, 2)] == [episodes[1]]
    extras = playback.bonus_material(row["id"])
    assert {f.path.name: f.group for f in extras} == ({name: expected} if expected else {})
    if expected:
        assert playback.bonus_material(row["id"], extras[0].path) == extras
        extras[0].path.write_bytes(b"changed contents")
        assert not playback.bonus_material(row["id"])
