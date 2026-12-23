"""Work and season identity must agree between search results and download decisions."""

import pytest
from ab_monitor.agents.download_target import DownloadTarget, season_of
from ab_monitor.services.agent import (
    AgentService,
    _candidate_season,
    _explicit_work_constraint,
    _main_series_season,
    _matches_explicit_work,
)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Green Harbor II", 2),
        ("星光の海Ⅲ", 3),
        ("空色の旅IV", 4),
        ("Night Route XII", 12),
        ("海上星光 第十一季", 11),
        ("雨之乡 第十二期", 12),
        ("北境旅团S03E02", 3),
        ("Green Harbor 4th Season", 4),
        ("Civic", None),
        ("Ivy", None),
        ("Phoenix", None),
        ("Remix", None),
        ("Safari IIx", None),
        ("Mark XVIth", None),
        ("旅途 Part 2", None),
    ],
)
def test_season_markers_are_tokens_instead_of_word_endings(title: str, expected: int | None) -> None:
    assert _candidate_season(title) == expected
    assert season_of(title) == expected


@pytest.mark.parametrize(
    ("title", "suffix", "index"),
    [("星之港湾", "Ⅱ", 2), ("Ocean Highway", " IV", 4), ("日向の歌", "III", 3)],
)
def test_alias_and_release_metadata_keep_the_same_season(title: str, suffix: str, index: int) -> None:
    label = f"[Group] [{title}{suffix}] - 04 [1080p]"
    assert _candidate_season(title + suffix, "英译名") == index
    assert AgentService._resource_matches_title(f"{title} S{index:02d}E04", [title + suffix])
    assert AgentService._resource_matches_season(label, index)
    assert not AgentService._resource_matches_season(label, 1)
    assert DownloadTarget(title, index, 4, False).identity(label)
    assert not DownloadTarget(title, 1, 4, False).identity(label)


@pytest.mark.parametrize("tag", ["特别篇", "外传", "SP", "OVA", "劇場版", "总集篇", "Special"])
def test_side_stories_do_not_satisfy_specific_tv_requests(tag: str) -> None:
    item = {"title": "晨风来信 第二季", "original_title": "Wind Mail " + tag}
    assert not _matches_explicit_work(item, "晨风来信", 2)
    assert _main_series_season(item, "晨风来信") is None
    assert not AgentService._resource_matches_season("晨风来信 S02 " + tag, 2)


def test_exact_query_and_catalog_use_the_same_number_parser() -> None:
    assert _explicit_work_constraint("请找《晨风来信》第十二季") == ("晨风来信", 12)
    assert _explicit_work_constraint("请找《风中的声音》第十一期") == ("风中的声音", 11)
    assert _matches_explicit_work({"title": "晨风来信 第十二季"}, "晨风来信", 12)
    assert not _matches_explicit_work({"title": "晨风来信 第十二季"}, "晨风来信", 2)


def test_conflicting_markers_never_default_to_a_first_season() -> None:
    item = {"title": "明日来信 第二季", "original_title": "Letters Season 3"}
    for index in (1, 2, 3):
        assert not _matches_explicit_work(item, "明日来信", index)
        assert not AgentService._resource_matches_season("明日来信 S02 S03", index)
    assert _main_series_season(item, "明日来信") is None


def test_bonus_in_tv_collection_does_not_change_the_series_identity() -> None:
    assert AgentService._resource_matches_season("Sunrise S01 [01-12 TV + OAD]", 1)
    assert not AgentService._resource_matches_season("Sunrise S01 [01-12 TV + OAD]", 2)


@pytest.mark.parametrize("suffix", [" II", "Ⅱ", "第二期", "S02", "2nd Season"])
def test_backfill_checks_the_selected_inventory_path_again(suffix: str) -> None:
    from ab_monitor.agents.run_scope import bind_backfill_fetch, scope_denial

    filename = "明日航线 - 02.mkv"
    folder = "/媒体/明日航线" + suffix
    args = {"folder": "/媒体", "files": [filename]}
    active = {"backfill": True, "backfill_title": "明日航线 第二季", "backfill_episode": 2}
    other = {**active, "backfill_title": "明日航线 第一季"}
    wrong = {**args, "folder": folder}
    inventory = [{"remote_path": folder + "/" + filename, "filename": filename}]
    assert scope_denial("quark_netdisk_fetch", wrong, active) == ""
    assert "季度" in scope_denial("quark_netdisk_fetch", wrong, other)
    assert bind_backfill_fetch(args, active, lambda _: inventory)["files"] == [folder + "/" + filename]
    with pytest.raises(ValueError, match="季度"):
        bind_backfill_fetch(args, other, lambda _: inventory)


def test_ambiguous_target_and_mixed_coverage_cannot_submit_a_pack() -> None:
    from ab_monitor.agents.release_evidence import prove_coverage

    with pytest.raises(ValueError, match="季度"):
        DownloadTarget.resolve("月夜来客 IV", {"season": 2}, "整季", "")
    target = DownloadTarget.resolve("月夜来客 Ⅳ", {}, "整季", "", total=2)
    assert (target.title, target.season) == ("月夜来客", 4)
    rows = [{"path": f"月夜来客 IV/月夜来客 - 0{ep}.mkv", "size": 50_000_000} for ep in (1, 2)]
    assert prove_coverage(target, rows)
    rows[1]["path"] = "月夜来客 IV/月夜来客 S03E02.mkv"
    assert not prove_coverage(target, rows)


@pytest.mark.parametrize("title", ["Star Route Part II", "第二部", "Movie II", "Silver Fox", "Vol. III"])
def test_an_unrelated_ordinal_does_not_override_a_season(title: str) -> None:
    assert season_of(title) is None


def test_compact_episode_and_conflicting_season_evidence() -> None:
    from ab_monitor.agents.run_scope import scope_denial

    scope = {"backfill": True, "backfill_episode": 2, "backfill_title": "海洋列车 S02 第三季"}
    assert "季度" in scope_denial(
        "quark_netdisk_fetch", {"folder": "/海洋列车 S02", "files": ["海洋列车 - 02.mkv"]}, scope
    )
    assert not AgentService._resource_matches_season("海洋列车 S00E02", 1)
    assert not AgentService._resource_matches_season("海洋列车 S03E02", 2)


@pytest.mark.parametrize("filename", ["云港 SP01.mkv", "云港 S00E01.mkv", "云港 S00 SP01.mkv"])
def test_season_zero_is_a_specials_folder_only_for_verified_specials(filename: str) -> None:
    from ab_monitor.agents.run_scope import scope_denial

    scope = {"backfill": True, "backfill_title": "云港", "backfill_episode": 1, "backfill_episode_label": "SP01"}
    args = {"folder": "/云港/Season 00", "files": [filename]}
    assert scope_denial("quark_netdisk_fetch", args, scope) == ""
    assert scope_denial("quark_netdisk_fetch", args, {**scope, "backfill_episode_label": "第01集"})
    assert scope_denial("quark_netdisk_fetch", {**args, "folder": "/云港/S02"}, scope)


def test_short_titles_require_a_real_boundary_after_the_season_is_removed() -> None:
    target = DownloadTarget("白昼", 2, None, False)
    assert target.identity("[字幕组] 白昼II - 03")
    assert not target.identity("[字幕组] 无尽白昼II - 03")
    assert not target.identity("[字幕组] 白昼之后II - 03")
    assert not target.identity("[字幕组] 白昼III - 03")


@pytest.mark.parametrize("marker", ["Season 03", "Third Season", "3rd Season", "Ⅲ", "III"])
def test_season_spellings_round_trip_between_lookup_and_submission(marker: str) -> None:
    title = "River Wind " + marker
    target = DownloadTarget.resolve(title, {}, "整季", "")
    assert target.title == "River Wind"
    assert target.season == 3
    assert target.identity("River Wind S03 [01-12]")
    assert not target.identity("River Wind S02 [01-12]")
