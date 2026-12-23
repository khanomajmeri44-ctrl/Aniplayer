"""Deterministic behavior observations from the real pre-migration projection."""

from __future__ import annotations

import copy


def observations(core, installments):
    records = []

    def normalize(x):
        if isinstance(x, dict):
            return {str(k): normalize(v) for k, v in x.items()}
        if isinstance(x, set):
            return sorted(x)
        if isinstance(x, (list, tuple)):
            return [normalize(v) for v in x]
        return x

    def observe(name, function, *args, **kwargs):
        args = copy.deepcopy(args)
        kwargs = copy.deepcopy(kwargs)
        try:
            result = {"result": normalize(function(*args, **kwargs))}
        except Exception as error:
            result = {"error": type(error).__name__, "message": str(error)}
        records.append({"name": name, **result, "args_after": normalize(args), "kwargs_after": normalize(kwargs)})

    episodes = [
        {"sort": 1, "ep": 1, "type": 0, "airdate": "2026-07-05", "name": "past"},
        {"sort": 2, "ep": 2, "type": 0, "airdate": "2026-07-06", "name": "today"},
        {"sort": 3, "ep": 3, "type": 0, "airdate": "2026-07-07", "name": "future"},
        {"sort": 4, "ep": 4, "type": 0, "airdate": "bad", "name": "undated"},
    ]
    observe("airdate-full-day-grace", core.episode_air_sets, episodes)
    observe(
        "airdate-decimal-and-invalid-number",
        core.episode_air_sets,
        [
            {"sort": 12.5, "airdate": "2026-07-05"},
            {"sort": 0, "airdate": "2026-07-05"},
            {"sort": "bad"},
            {"ep": 1, "airdate": None},
        ],
    )
    for name, subject, listed, aired in [
        ("declared-main-full-count", {"eps": 12, "total_episodes": 13}, episodes, episodes[:1]),
        ("declared-total-fallback", {"eps": 0, "total_episodes": 12}, episodes, episodes[:1]),
        ("listed-fallback", {}, episodes, episodes[:1]),
        ("aired-fallback", {}, [], episodes[:1]),
        ("invalid-negative-declarations", {"eps": -1, "total_episodes": "bad"}, [], []),
        ("not-dict-subject", None, episodes, []),
    ]:
        observe(name, core.official_expected_count, subject, listed, aired)
    base = dict(
        expected_count=4,
        main_episodes=episodes,
        local={"files": []},
        qb_related=[],
        related_torrents=[],
        rss_sources=[],
    )
    for name, changes in [
        ("missing-upcoming-undated", {}),
        ("empty-no-official", {"expected_count": 0, "main_episodes": []}),
        (
            "collection-range",
            {
                "rss_collection_sources": [
                    {
                        "name": "Show 01-04",
                        "episode_start": 1,
                        "episode_end": 4,
                        "url": "https://example.invalid/batch.torrent",
                        "source_type": "rss",
                    }
                ]
            },
        ),
        ("invalid-collection-range", {"rss_collection_sources": [{"episode_start": 1, "episode_end": 202}]}),
        (
            "early-rss-retains-grace",
            {
                "rss_sources": [
                    {
                        "episode": 2,
                        "name": "Show - 02",
                        "url": "https://example.invalid/2.torrent",
                        "hash": "a" * 40,
                        "source_type": "rss",
                    }
                ]
            },
        ),
        (
            "completed-local-vs-stale-qb",
            {
                "local": {
                    "files": [
                        {"name": "Show S01E01.mkv", "kind": "video", "episode": 1, "size": 300000000, "completed": True}
                    ]
                },
                "qb_related": [
                    {
                        "name": "Show S01E01.mkv",
                        "hash": "a" * 40,
                        "state": "downloading",
                        "progress": 0.5,
                        "size": 300000000,
                        "completed": 150000000,
                        "dlspeed": 1000,
                    }
                ],
            },
        ),
        (
            "partial-local-download",
            {
                "local": {
                    "files": [
                        {
                            "name": "Show S01E01.mkv",
                            "kind": "video",
                            "episode": 1,
                            "size": 300000000,
                            "completed": False,
                        }
                    ]
                }
            },
        ),
        (
            "decimal-special-not-tv",
            {
                "local": {
                    "files": [
                        {
                            "name": "Show SP01.mkv",
                            "kind": "video",
                            "episode": 1,
                            "episode_kind": "sp",
                            "completed": True,
                            "size": 10,
                        },
                        {"name": "Show - 12.5.mkv", "kind": "video", "episode": 12.5, "completed": True, "size": 10},
                    ]
                }
            },
        ),
        (
            "absolute-numbering-25-to-36",
            {
                "expected_count": 12,
                "main_episodes": [{"sort": i, "ep": i, "type": 0, "airdate": "2026-01-01"} for i in range(25, 37)],
                "qb_related": [
                    {"name": "Show - 28.mkv", "hash": "b" * 40, "state": "queuedDL", "progress": 0, "size": 1000000000}
                ],
            },
        ),
        (
            "season-mismatch",
            {
                "season": 1,
                "local": {
                    "files": [
                        {"name": "Show S02E01.mkv", "kind": "video", "episode": 1, "completed": True, "size": 300000000}
                    ]
                },
            },
        ),
    ]:
        value = copy.deepcopy(base)
        value.update(changes)
        observe(name, core.build_episode_statuses, **value)
    observe(
        "explicit-local-alias",
        core.remap_local_season_episode_aliases,
        {1: [{"episode": 1, "kind": "video", "extra": {"kept": True}}]},
        set(),
        {1: 25},
    )
    observe(
        "no-local-alias", core.remap_local_season_episode_aliases, {1: [{"episode": 1, "kind": "video"}]}, set(), {}
    )
    observe(
        "completed-local-hash-protection",
        core.unresolved_active_qb,
        [{"hash": "ABC", "state": "downloading"}, {"hash": "DEF", "state": "downloading"}, {"state": "downloading"}],
        [{"completed_files": 1, "qb_tasks": [{"hash": "abc"}]}],
    )
    observe(
        "incomplete-local-does-not-satisfy",
        core.unresolved_active_qb,
        [{"hash": "ABC"}],
        [{"completed_files": 0, "qb_tasks": [{"hash": "abc"}]}],
    )

    for label, rows in [
        ("none", []),
        ("finished", [{"state": "uploading"}, {"state": "uploading"}, {"status": "failed"}, {"unknown": 1}]),
    ]:
        observe("state-counts-" + label, core.state_counts, rows)
    for label, qbs in [
        ("empty", []),
        ("download", [{"size": 300000000, "completed": 150000000, "dlspeed": 1000}]),
        ("unknown-size", [{"size": 0, "completed": 0, "dlspeed": 0}]),
    ]:
        observe("progress-text-" + label, core.download_progress_line, qbs)
    observe("completed-progress", core.aggregate_completed_file_progress, [{"size": 300000000}, {"size": 400000000}])
    observe(
        "size-alias-unique",
        core.local_episode_aliases_from_qb_sizes,
        {1: [{"kind": "video", "size": 300000000}]},
        {25: [{"size": 300000000}]},
        12,
    )
    observe(
        "size-alias-ambiguous",
        core.local_episode_aliases_from_qb_sizes,
        {1: [{"kind": "video", "size": 300000000}]},
        {25: [{"size": 300000000}], 26: [{"size": 300000000}]},
        12,
    )
    for value in [None, "", "10.5", "bad", -1, "inf"]:
        observe("integer-fallback-" + str(value), core.safe_episode_int, value)
    for label, row in [
        (
            "hash-override",
            {
                "id": 1,
                "name": "Show - 01",
                "qb_hash": "A" * 40,
                "url": "https://example.invalid/notahash.torrent",
                "downloaded": 1,
            },
        ),
        ("url-hash", {"id": 2, "name": "Show - 02", "url": "https://example.invalid/" + ("b" * 40) + ".torrent"}),
        ("no-source", {}),
        ("invalid-hash", {"qb_hash": "bad", "url": ""}),
    ]:
        observe("torrent-source-" + label, core.torrent_source_from_row, row)
        observe(
            "compact-torrent-" + label,
            core.compact_torrent,
            row,
            {"a" * 40: {"hash": "a" * 40, "state": "uploading", "extension": "kept"}},
        )
    for label, local in [
        ("empty", {"files": []}),
        (
            "completed-sp",
            {
                "files": [
                    {
                        "kind": "video",
                        "name": "Show SP01.mkv",
                        "episode": 1,
                        "episode_kind": "sp",
                        "completed": True,
                        "size": 300000000,
                    }
                ]
            },
        ),
        (
            "fractional-sp",
            {
                "files": [
                    {
                        "kind": "video",
                        "name": "Show SP10.5.mkv",
                        "episode": 10.5,
                        "episode_kind": "sp",
                        "completed": True,
                        "size": 300000000,
                    }
                ]
            },
        ),
    ]:
        observe(
            "special-" + label,
            core.build_special_episode_statuses,
            [{"sort": 1, "ep": 1, "airdate": "2026-07-05"}, {"sort": 10.5, "ep": 10.5, "airdate": "2026-07-05"}],
            local,
            [],
            [],
            [],
        )
    for value in [
        "某作品 第四季 丧失篇",
        "某作品 Season 2 Part 2",
        "某作品 第二季 第二章",
        "某作品 第二章",
        "某作品 劇場版",
        "某作品 OVA",
        "某作品 总集篇",
        "某作品 新编集",
        "Nisekoi",
        "Nisekoi:",
    ]:
        observe("installment-" + value, installments.installment_identity, value, 1, "/media/Some Show/Season 2")
    items = [
        {"id": 1, "title": "某作品 第二季 丧失篇", "season": 2, "summary": {"landed_count": 3, "expected_count": 12}},
        {"id": 2, "title": "某作品 第二季 夺还篇", "season": 2, "summary": {"landed_count": 2, "expected_count": 12}},
        {"id": 3, "title": "某作品 OVA", "summary": {"landed_count": 1, "expected_count": 1}},
    ]
    observe("series-split-cour-and-ova", installments.annotate_series_installments, items)
    observe(
        "provider-known-sequel",
        installments.annotate_series_installments,
        [
            {"id": 1, "title": "Nisekoi", "bangumi_tv": {"subject": {"id": 74628}}},
            {"id": 2, "title": "Nisekoi:", "bangumi_tv": {"subject": {"id": 114758}}},
        ],
    )

    return records
