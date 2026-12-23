"""Mixed numbering must preserve identity, official air state and playable files."""
from pathlib import Path
from types import SimpleNamespace

import pytest
from legacy_test_support import load_legacy_module

ROOT = Path(__file__).resolve().parents[1]
legacy = load_legacy_module(ROOT / "ab_bangumi_monitor.py")


def official(start=1, end=13):
    return [{"sort": n, "ep": n, "airdate": "2099-01-01"} for n in range(start, end + 1)]


def video(number, name, **extra):
    return {"episode": number, "name": name, "relative": name, "path_relative": name,
            "kind": "video", "completed": True, "size": 400_000_000, **extra}


def statuses(details, files=(), sources=(), qbs=(), collections=()):
    return legacy.build_episode_statuses(len(details), details, {"files": list(files)}, list(qbs), [], list(sources), list(collections))


def test_mixed_local_official_and_absolute_sources_keep_airdates_and_one_row():
    rows, numbering = statuses(official(), [video(11, "Show S04E11.mkv")], [
        {"episode": 83, "name": "Show - 11(83)", "url": "https://example.test/83.torrent"},
        {"episode": 84, "name": "Show - 12(84)", "url": "https://example.test/84.torrent"},
        {"episode": 85, "name": "Show - 85", "url": "https://example.test/85.torrent"},
    ])
    assert [r["episode"] for r in rows] == list(range(73, 86))
    assert [r["display_episode"] for r in rows] == list(range(1, 14))
    assert rows[10]["status"] == "complete"
    assert rows[12]["status"] == "upcoming"
    assert rows[12]["official_episode"] == 13
    assert rows[12]["official_airdate"] == "2099-01-01"
    assert numbering["global"] is False


def test_cumulative_official_range_displays_season_numbers_without_changing_ids():
    rows, _ = statuses(official(73, 85), [video(11, "Show S04E11.mkv")])
    assert [(rows[10][k]) for k in ("episode", "display_episode", "official_episode", "status")] == [83, 11, 83, "complete"]


def test_local_filenames_alone_supply_explicit_alias_evidence():
    rows, _ = statuses(official(), [video(83, "Show - 11(83).mkv"), video(84, "Show - 12(84).mkv")])
    assert rows[10]["episode"] == 83
    assert rows[10]["display_episode"] == 11


def test_split_cour_explicit_season_origin_does_not_merge_distinct_files():
    rows, _ = statuses(official(78, 88), [
        video(7, "Show S04E07.mkv"), video(12, "Show S04E12.mkv"),
    ], sources=[{"episode": 83, "name": "Show - 11(83)"}, {"episode": 84, "name": "Show - 12(84)"}])
    by_number = {r["episode"]: r for r in rows}
    assert by_number[79]["local_files"] == 1
    assert by_number[84]["local_files"] == 1
    assert by_number[84]["display_episode"] == 12


def test_single_pair_keeps_chronological_order_without_inventing_other_aliases():
    rows, _ = statuses(official(), [video(n, f"Show S04E{n:02d}.mkv") for n in range(1, 14)],
                       sources=[{"episode": 83, "name": "Show - 11(83)"}])
    assert [r["display_episode"] for r in rows] == list(range(1, 14))
    assert [r["episode"] for r in rows][9:12] == [10, 83, 12]


def test_equal_sizes_do_not_prove_episode_identity():
    rows, _ = statuses(official(), [video(1, "Show S01E01.mkv")], qbs=[
        {"name": "Show - 83", "size": 400_000_000, "progress": 0, "state": "queuedDL"},
    ])
    assert rows[0]["episode"] == 1
    assert rows[0]["status"] == "complete"


def test_later_season_majority_cannot_displace_confirmed_official_episodes():
    rows, numbering = statuses(official(), [video(1, "Show S01E01.mkv")], sources=[
        {"episode": n, "name": f"Show - {n}"} for n in (83, 84, 85)
    ])
    assert [r["episode"] for r in rows] == list(range(1, 14))
    assert not numbering["global"]


def test_conflicting_offsets_do_not_move_season_files():
    rows, _ = statuses(official(), [video(11, "Show S04E11.mkv")], sources=[
        {"episode": 83, "name": "Show - 11(83)"},
        {"episode": 96, "name": "Show - 12(96)"},
    ])
    assert next(r for r in rows if r["episode"] == 11)["status"] == "complete"


def test_collection_local_numbers_share_the_official_mapping():
    rows, _ = statuses(official(73, 85), collections=[{"episode_start": 1, "episode_end": 13, "name": "Season pack"}])
    assert rows[0]["rss_collection_sources"] == 1
    assert rows[-1]["rss_collection_sources"] == 1


def test_other_season_file_supplies_missing_episode_as_fallback():
    # 2026-10-24 生产事故(赛博朋克 边缘行者 2): 订阅 season 与发布组季标不一致时,
    # 本季缺同集文件的集应回退采用季标不符文件(见 media-sequel-identity 批);
    # 本季已有同集文件(S04E02)仍优先本季文件, 不混入季标不符文件。
    rows, _ = legacy.build_episode_statuses(13, official(), {"files": [
        video(1, "Show S03E01.mkv"), video(2, "Show S04E02.mkv"),
    ]}, [], [], [{"episode": 83, "name": "Show Season 3 - 11(83)"}], season=4)
    assert rows[0]["status"] == "complete"
    assert rows[1]["status"] == "complete"
    assert [r["episode"] for r in rows] == list(range(1, 14))


def test_s1_absolute_convention_is_allowed_inside_later_season():
    rows, _ = legacy.build_episode_statuses(13, official(73, 85), {"files": [
        video(83, "Show S01E83.mkv"),
    ]}, [], [], [], season=4)
    assert rows[10]["status"] == "complete"


@pytest.mark.parametrize("legacy_decimal_keys", [False, True])
def test_playback_uses_same_alias_as_status_without_mutating_scanned_files(tmp_path, legacy_decimal_keys):
    name = "Show S04E11.mkv"
    (tmp_path / name).write_bytes(b"video")
    raw = video(11, name)
    rows, numbering = statuses(official(73, 85), [raw])
    if legacy_decimal_keys:
        numbering["episode_aliases"] = {str(float(key)): value for key, value in numbering["episode_aliases"].items()}
    monitor = object.__new__(legacy.Monitor)
    monitor.settings = SimpleNamespace(downloads_host=tmp_path)
    monitor.media_path_validator = lambda path: path.is_relative_to(tmp_path)
    item = {"local": {"paths": [str(tmp_path)], "files": [raw]}, "episode_statuses": rows, "numbering": numbering}
    monitor.playback_sources = legacy._PlaybackSourcesService(
        configuration=lambda: monitor.settings, status=lambda identifier: item, refresh=lambda **options: None,
        validator=monitor.media_path_validator)
    candidates = monitor.video_candidates_for_item(item, 83)
    assert len(candidates) == 1
    assert candidates[0]["path"] == tmp_path / name
    assert raw["episode"] == 11


def _candidates(tmp_path, raws):
    monitor = object.__new__(legacy.Monitor)
    monitor.settings = SimpleNamespace(downloads_host=tmp_path)
    monitor.media_path_validator = lambda path: path.is_relative_to(tmp_path)
    item = {"local": {"paths": [str(tmp_path)], "files": list(raws)}, "episode_statuses": [], "numbering": {}}
    monitor.playback_sources = legacy._PlaybackSourcesService(
        configuration=lambda: monitor.settings, status=lambda identifier: item, refresh=lambda **options: None,
        validator=monitor.media_path_validator)
    return monitor.video_candidates_for_item(item, 1)


def test_credit_clips_never_outrank_the_real_episode(tmp_path):
    """生产回归(2026-10-28 天降之物): 1080p 的 NCED/NCOP 在候选排序里压过
    1072p 正片, 第 1 集的 file 0 实际是 NCED01。credit 必须不参与候选。"""
    names = ["[G] Show [01][Hi10p_1080p].mkv", "[G] Show [NCED01][Hi10p_1080p].mkv",
             "[G] Show [NCOP][Hi10p_1080p].mkv"]
    for name in names:
        (tmp_path / name).write_bytes(b"video")
    raws = [
        video(1, names[0], media_info={"codec_name": "h264", "pix_fmt": "yuv420p10le", "height": 1072, "duration": 1422}),
        video(1, names[1], episode_kind="sp",
              media_info={"codec_name": "h264", "pix_fmt": "yuv420p10le", "height": 1080, "duration": 99}),
        video(1, names[2], episode_kind="sp",
              media_info={"codec_name": "h264", "pix_fmt": "yuv420p10le", "height": 1080, "duration": 92}),
    ]
    candidates = _candidates(tmp_path, raws)
    assert [candidate["name"] for candidate in candidates] == [names[0]]


def test_movie_candidates_skip_cm_and_menu_tracks(tmp_path):
    names = ["[G] Movie [CM01][1080p].mkv", "[G] Movie [Menu01][1080p].mkv",
             "[G] Movie [Hi10p_1080p].mkv"]
    for name in names:
        (tmp_path / name).write_bytes(b"video")
    info = {"codec_name": "h264", "pix_fmt": "yuv420p10le", "height": 1080, "duration": 5824}
    raws = [video(1, name, episode_kind="sp", media_info=dict(info)) for name in names]
    candidates = _candidates(tmp_path, raws)
    assert [candidate["name"] for candidate in candidates] == [names[2]]


@pytest.mark.parametrize("text", ["Show - 83(11)", "Show - 11（83）", "Show - 11(83)"])
def test_dual_number_order_is_normalized(text):
    assert legacy.episode_alias_pairs(text) == [(11, 83)]


@pytest.mark.parametrize("text", ["Show - 11.5(83)", "Show 1080(10)", "Show - 01 (10bit)"])
def test_decimal_and_technical_numbers_are_not_integer_aliases(text):
    assert legacy.episode_alias_pairs(text) == []


@pytest.mark.parametrize(("title", "expected"), [
    ("Series 09 GB MKV-1080p", 9),
    ("Series 18 gb mp4_720P", 18),
    ("Series 15v3 GB AVI 480p", 15),
    ("Series 2.5 GB MKV-1080p", None),
    ("Series 8GB MP4_720P", None),
    ("Series 30 GB", None),
    ("Series 7 GB [AAC]", None),
    ("Series 01-13 GB MP4_720P", None),
    ("Series 720 GB MP4_1080P", None),
])
def test_language_tag_is_distinct_from_file_size(title, expected):
    assert legacy.extract_rss_episode_number(title) == expected
    assert legacy.extract_rss_episode_label(title) == (str(expected) if expected is not None else None)


@pytest.mark.parametrize(("first", "extra"), [(45, 8.5), (133, 0.5), (73, 12.5)])
def test_earlier_decimal_does_not_shift_cumulative_episodes(first, extra):
    from ab_monitor.rules.episodes import episode_numbering_plan

    rows = [{"sort": n} for n in (extra, first, first + 0.5, first + 1)]
    for evidence in ([], [f"Episode 1 ({first})"], [f"1 ({first})", f"2 ({first + 1})"]):
        aliases, projected = episode_numbering_plan(rows, evidence)
        assert aliases == {1: first, 1.5: first + 0.5, 2: first + 1}
        assert [row["display_episode"] for row in projected] == [extra, 1, 1.5, 2]
        assert [row["sort"] for row in projected] == [row["sort"] for row in rows]


def test_decimals_alone_cannot_create_a_season_offset():
    from ab_monitor.rules.episodes import episode_numbering_plan

    rows = [{"sort": n} for n in (3.5, 7.5, 12.5)]
    aliases, projected = episode_numbering_plan(rows, [])
    assert not aliases
    assert [row["display_episode"] for row in projected] == [3.5, 7.5, 12.5]


@pytest.mark.parametrize(("title", "expected"), [
    ("Series OVA第二话", 2), ("Series SP 13 [HD]", 13), ("Series 番外篇 第十集", 10),
    ("Series S00E3.5", 3.5), ("Series OAD 第 2.5 話", 2.5),
])
def test_explicit_special_ordinals_do_not_leak_into_tv_numbers(title, expected):
    assert legacy.extract_special_episode_number(title) == expected
    assert legacy.extract_episode_number(title) is None
    assert legacy.extract_rss_episode_label(title) is None
    assert legacy.extract_episode_number(f"Series S03E06 + {title}") == 6
