"""Folder identity, provider correction and source selection for disc releases."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.catalog.media_projection import MediaCatalogProjection
from ab_monitor.playback.sources import PlaybackSourcesService
from ab_monitor.rules.movie_bundle import movie_bundle
from ab_monitor.rules.scrape_evidence import source_identity
from job_domain_test_support import build_job_service
from test_movie_categorization_and_scraper_guards import RecordingBgm, _repo_service

TITLE = "Sky Patrol Movie 7 Red Moon"
FEATURE = f"[Group][{TITLE}][1080P][BDRip][HEVC][FLAC].mkv"
EXTRA = f"[Group][{TITLE}][Tokuten][1080P][BDRip][HEVC].mkv"
COMPANION = "[Group][Sky Patrol][304][1080P][BDRip][HEVC].mkv"
TV = dict(id=51, name_cn="天空巡逻队", name="Sky Patrol", platform="TV", eps=501, date="1998-03-08")
FILM = dict(id=52, name_cn="天空巡逻队：红月", name=TITLE, platform="剧场版", eps=1, date="2024-03-02")


@pytest.mark.parametrize(
    "other",
    [
        COMPANION.replace("Group", "Different"),
        COMPANION.replace("Sky Patrol", "Forest"),
        COMPANION.replace("304", "S02E11"),
        COMPANION.replace("BDRip", "WEB"),
        "TV/" + COMPANION,
        "Sky Patrol OVA 1.mkv",
        "Sky Patrol - 01.mkv",
        FEATURE.replace("7", "8"),
    ],
)
def test_independent_releases_do_not_become_companions(other):
    assert movie_bundle([FEATURE, EXTRA, other]) is None
    assert movie_bundle([FEATURE, COMPANION, other]) is None


@pytest.mark.parametrize("name", ["Sky Patrol TV全集", "Sky Patrol", "Sky Patrol OVA"])
def test_unknown_episode_count_is_not_film_evidence(name):
    item = dict(
        folder_name=name,
        installment_kind="tv",
        bangumi_subject_id=51,
        metadata=dict(scan_file_count=1, scan_episode_count=0, eps=501),
    )
    assert source_identity(item) is item


@pytest.mark.parametrize(
    "pin",
    [
        {"manual": {"title": "My Series"}},
        {"binding_confirmed": 51},
        {"scan_provider_hints": {"bangumi_subject_id": 51}},
    ],
)
def test_pins_override_file_evidence(pin):
    item = dict(
        folder_name="天空巡逻队",
        installment_kind="tv",
        bangumi_subject_id=51,
        metadata={"scan_movie_title": TITLE, **pin},
    )
    assert source_identity(item) is item


@pytest.mark.parametrize(
    "mode", ["fresh", "full", "incremental", "no_result", "tv_only", "offline", "rescrape", "explicit"]
)
def test_movie_scan_through_playback(tmp_path, mode):
    provider = RecordingBgm([] if mode == "no_result" else [TV] if mode == "tv_only" else [TV, FILM])
    if mode == "offline":

        def offline(*args, **kwargs):
            raise TimeoutError("offline")

        provider.search_subject = offline
    service, repo, root = _repo_service(tmp_path, provider)
    service.runtime.jobs = build_job_service().capabilities()
    folder = TITLE if mode == "explicit" else TV["name_cn"]
    directory = Path(root["host_path"]) / folder
    directory.mkdir()
    for name in (FEATURE, EXTRA, COMPANION):
        (directory / name).write_bytes(b"x" * 128)
    if mode != "fresh":
        item = repo.upsert_item(
            root["id"], folder, dict(title=folder, folder_name=folder, season=1, installment_kind="tv")
        )
        repo.apply_item_metadata(
            item["id"],
            dict(
                title=TV["name_cn"],
                year=1998,
                bangumi_subject_id=51,
                installment_kind="tv",
                metadata=dict(
                    platform="TV", eps=501, scan_file_count=3, scan_episode_count=0, episodes=[{"episode": 401}]
                ),
            ),
            state="matched",
            confidence=0.99,
        )
    if mode == "rescrape":
        for name in (FEATURE, EXTRA, COMPANION):
            repo.upsert_file(
                item["id"],
                name,
                dict(filename=name, size=128, fingerprint=name, mtime_ns=0, episode_kind="tv", episode=1, season=1),
            )
        service.scrape_item(item["id"], force=True)
    else:
        service.scan_root(root["id"], full=mode != "incremental")
    (result,) = repo.list_items()
    if mode != "fresh":
        assert result["id"] == item["id"]
    assert result["installment_kind"] == "movie"
    if mode in {"no_result", "tv_only", "offline"}:
        assert not result["bangumi_subject_id"] and not result["year"]
        assert result["title"] == TITLE
        assert not result["metadata"].get("episodes")
    else:
        assert result["bangumi_subject_id"] == FILM["id"]
        assert result["year"] == 2024
    rows = repo.files_for_item(result["id"])
    for row in rows:
        row["media_info"] = {"duration": 6600 if row["filename"] == FEATURE else 1300}
        repo.save_file_probe(row["id"], row["fingerprint"], row["media_info"])
    projection = MediaCatalogProjection(repo, lambda _: {}, lambda _: None)
    (detail,) = projection.enrich_catalog({"items": []})["items"]
    assert detail["installment_kind"] == "movie"
    assert [entry["kind"] for entry in detail["series_entries"]] == ["movie"]
    assert detail["summary"]["expected_count"] == 1
    assert detail["summary"]["landed_count"] == 1
    assert not detail["special_episode_statuses"]
    assert detail["local"]["episodes"] == [1.0]
    sources = PlaybackSourcesService(
        configuration=lambda: SimpleNamespace(downloads_host=directory.parent, path_aliases={}),
        status=lambda _: detail,
        refresh=lambda: None,
        validator=lambda _: True,
    )
    assert [f["name"] for f in sources.video_candidates_for_item(detail, 1)] == [FEATURE]
    assert {f.path.name: f.group for f in sources.bonus_material(result["id"])} == {
        EXTRA: "其他特典",
        COMPANION: "随片收录",
    }
    service.scan_root(root["id"], full=False)
    (again,) = repo.list_items()
    assert again["id"] == result["id"] and again["installment_kind"] == "movie"
    assert again["bangumi_subject_id"] == result["bangumi_subject_id"]


@pytest.mark.parametrize(
    "path",
    [
        "Bonus/Patrol Movie 2.mkv",
        "Patrol Movie 2 [SP].mkv",
        "Patrol Movie 2 EP02.mkv",
        "Patrol Movie 2 OVA.mkv",
        "Patrol Movie 1-3.mkv",
        "Patrol Movie 2 S01E03.mkv",
    ],
)
def test_special_or_pack_is_not_an_individual_feature(path):
    assert movie_bundle([path]) is None


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("[Studio][天际 M8 银月][BDRip].mkv", "天际 M8 银月"),
        ("[Group][Sky Patrol][Movie 3][Moon][1080P].mkv", "Sky Patrol Movie 3 Moon"),
        ("Sky Patrol Movie 4 [1080p].mkv", "Sky Patrol Movie 4"),
    ],
)
def test_localized_file_title(path, expected):
    bundle = movie_bundle([path, "PV.mkv"])
    assert bundle and bundle.title == expected


def test_ambiguous_pair_and_tv_batch_are_not_a_disc_bundle():
    assert movie_bundle([FEATURE, COMPANION]) is None
    assert movie_bundle([FEATURE, "Unrelated [Tokuten].mkv", COMPANION]) is None
    assert movie_bundle([FEATURE, EXTRA, COMPANION, COMPANION.replace("304", "305")]) is None


@pytest.mark.parametrize("filename", [COMPANION, "Sky Patrol [OVA].mkv", "Sky Patrol 全集.mkv"])
def test_isolated_non_feature_does_not_infer_movie(filename):
    from ab_monitor.rules.folder_identity import _refine_item_identity

    assert _refine_item_identity({"installment_kind": "tv"}, [filename])["installment_kind"] == "tv"
