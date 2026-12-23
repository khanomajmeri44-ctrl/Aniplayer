from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.rules.episodes import extract_episode_number
from ab_monitor.services.duplicate_episodes import DuplicateEpisodeCleaner, release_version


class FakeRepository:
    def __init__(self) -> None:
        self.lease = True
        self.released: list[str] = []
        self.audits: list[tuple[Any, ...]] = []
        self.records: dict[tuple[str, str], Any] = {}

    def acquire_lease(self, key: str, owner: str, seconds: float) -> bool:
        return self.lease

    def renew_lease(self, key: str, owner: str, seconds: float) -> bool:
        return self.lease

    def release_lease(self, key: str, owner: str) -> None:
        self.released.append(key)

    def record_audit(self, *args: Any, **kwargs: Any) -> None:
        self.audits.append((args, kwargs))

    def set_cache(self, namespace: str, key: str, value: Any, *, ts: float | None = None) -> None:
        self.records[(namespace, key)] = value


class FakeQb:
    def __init__(self, torrents: list[dict[str, Any]], *, multi_file: set[str] | None = None) -> None:
        self.torrent_list = torrents
        self.deleted: list[tuple[str, bool]] = []
        self.multi_file = multi_file or set()

    def torrents(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self.torrent_list]

    def torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        if torrent_hash in self.multi_file:
            return [{"name": "a.mkv"}, {"name": "b.mkv"}]
        task = next(item for item in self.torrent_list if item["hash"] == torrent_hash)
        return [{"size": len(b"video-data"), "progress": 1.0, "name": task["content_path"].rsplit("/", 1)[-1]}]

    def delete(self, torrent_hash: str, delete_files: bool = False) -> None:
        self.deleted.append((torrent_hash, delete_files))



def cleaner(
    torrents: list[dict[str, Any]],
    *,
    services: dict[str, Any] | None = None,
    now: float = 1_000_000.0,
    multi_file: set[str] | None = None,
    downloader_path: str = "/downloads",
    subscription_save_paths: list[str] | None = None,
    subscription_records: Any = None,
    host_path: Any = ...,
) -> tuple[DuplicateEpisodeCleaner, FakeQb, FakeRepository]:
    repository = FakeRepository()
    qb = FakeQb(torrents, multi_file=multi_file)
    effective_services: dict[str, Any] = {
        "duplicate_episode_cleanup_enabled": True,
        "duplicate_episode_cleanup_delete_completed": False,
    }
    if services is not None:
        effective_services.update(services)
    if subscription_records is not None:
        records_fn = subscription_records if callable(subscription_records) else (lambda: subscription_records)
    else:
        owned = ["/downloads/Show S2"] if subscription_save_paths is None else list(subscription_save_paths)
        bangumi_rows = [{"id": idx + 1, "save_path": folder} for idx, folder in enumerate(owned)]
        folder_to_id = {folder: idx + 1 for idx, folder in enumerate(owned)}
        torrent_rows = [
            {"bangumi_id": folder_to_id[item["save_path"]], "qb_hash": item["hash"]}
            for item in torrents
            if item.get("save_path") in folder_to_id and item.get("hash")
        ]
        records_fn = lambda: (bangumi_rows, torrent_rows)  # noqa: E731
    if host_path is ...:
        fixture = TemporaryDirectory()
        root = Path(fixture.name)
        for item in torrents:
            if item.get("content_path"):
                (root / Path(item["content_path"]).name).write_bytes(b"video-data")

        def host_path(path):
            return (Path(fixture.name) / Path(path).name) if path.endswith(".mkv") else root

    capabilities = SimpleNamespace(
        qb=qb,
        extract_episode=extract_episode_number,
        configuration=SimpleNamespace(private_payload=lambda: {"services": effective_services}),
        default_downloader_path=lambda: downloader_path,
        subscription_records=records_fn,
        host_path=host_path,
    )
    runtime = SimpleNamespace(duplicate_episodes=capabilities, repository=repository)
    service = DuplicateEpisodeCleaner(runtime, clock=lambda: now)
    return service, qb, repository


def task(
    torrent_hash: str,
    name: str,
    *,
    progress: float = 1.0,
    folder: str = "/downloads/Show S2",
) -> dict[str, Any]:
    return {
        "hash": torrent_hash, "name": name, "progress": progress, "save_path": folder,
        "content_path": f"{folder}/{torrent_hash}.mkv",
    }


def test_release_version_parsing() -> None:
    assert release_version("[Group] Show - 81 [WebRip]") == 1
    assert release_version("[Group] Show - 81 v2 [WebRip]") == 2
    assert release_version("[Group] Show - 81 V3 [WebRip]") == 3
    assert release_version("[Group] Show - 81 Ver.2 [WebRip]") == 2
    assert release_version("[Group] Show - 81 [1080p AVC AAC]") == 1
    assert release_version("[Group] Show S04E81.mkv") == 1


def test_completed_v2_deletes_superseded_v1() -> None:
    service, qb, repository = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip 1080p]", progress=0.79),
            task("v2", "[Group] Show - 81 v2 [WebRip 1080p]", progress=1.0),
            task("other", "[Group] Show - 82 [WebRip 1080p]", progress=1.0),
        ]
    )

    status = service.run_once(owner="worker", force=True)

    assert status["status"] == "deleted"
    assert status["deleted"] == 1
    assert qb.deleted == [("v1", True)]
    assert repository.released == ["duplicate-episode-cleanup"]
    assert len(repository.audits) == 1
    assert repository.records[("duplicate_episode_cleanup", "last")]["deleted"] == 1


def test_incomplete_v2_deletes_nothing() -> None:
    service, qb, _repository = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip 1080p]", progress=1.0),
            task("v2", "[Group] Show - 81 v2 [WebRip 1080p]", progress=0.42),
        ]
    )

    status = service.run_once(owner="worker", force=True)

    assert status["status"] == "idle"
    assert qb.deleted == []


def test_cross_group_and_other_episodes_are_never_touched() -> None:
    service, qb, _repository = cleaner(
        [
            task("loli1", "[LoliHouse] Show - 84 [WebRip]"),
            task("ani2", "[ANi] Show - 84 v2 [WebRip]", ),
        ]
    )

    status = service.run_once(owner="worker", force=True)

    assert status["status"] == "idle"
    assert qb.deleted == []


def test_single_episode_only_guard_skips_season_packs() -> None:
    service, qb, _repository = cleaner(
        [
            task("pack1", "[Group] Show - 81 [WebRip]", progress=1.0),
            task("v2pack", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        multi_file={"pack1"},
    )

    status = service.run_once(owner="worker", force=True)

    assert status["status"] == "idle"
    assert qb.deleted == []


def test_keep_highest_version_chain() -> None:
    service, qb, _repository = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=0.5),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=0.8),
            task("v3", "[Group] Show - 81 v3 [WebRip]", progress=1.0),
        ]
    )

    status = service.run_once(owner="worker", force=True)

    assert status["status"] == "deleted"
    assert sorted(qb.deleted) == [("v1", True), ("v2", True)]


def test_disabled_toggle_is_noop() -> None:
    service, qb, _repository = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=1.0),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        services={"duplicate_episode_cleanup_enabled": False},
    )

    assert service.run_once(owner="worker", force=True)["status"] == "disabled"
    assert qb.deleted == []


def test_folders_are_independent() -> None:
    service, qb, _repository = cleaner(
        [
            task("s1v1", "[Group] Show - 81 [WebRip]", folder="/downloads/Show S1"),
            task("s2v2", "[Group] Show - 81 v2 [WebRip]", folder="/downloads/Show S2"),
        ]
    )

    status = service.run_once(owner="worker", force=True)

    assert status["status"] == "idle"
    assert qb.deleted == []


def test_decimal_special_is_never_deleted_as_an_integer_episode_revision() -> None:
    service, qb, _repository = cleaner([
        task('special', '[Group] Show - 12.5 [WebRip]'),
        task('main-v2', '[Group] Show - 12 v2 [WebRip]'),
    ])
    assert service.run_once(owner='worker', force=True)['status'] == 'idle'
    assert qb.deleted == []


def test_decimal_special_revisions_do_not_delete_integer_main_episode() -> None:
    service, qb, _repository = cleaner([
        task('main', '[Group] Show - 12 [WebRip]', progress=0.5),
        task('special-v1', '[Group] Show - 12.5 [WebRip]', progress=0.5),
        task('special-v2', '[Group] Show - 12.5 v2 [WebRip]', progress=1.0),
    ])
    assert service.run_once(owner='worker', force=True)['deleted'] == 1
    assert qb.deleted == [('special-v1', True)]


def test_same_title_prefix_does_not_authorize_deleting_different_releases():
    service, qb, _repository = cleaner([
        task("v1", "[Same Fansub] Different Cut A - 81 [WebRip]"),
        task("v2", "[Same Fansub] Different Cut B - 81 v2 [WebRip]"),
    ])
    assert service.run_once(owner="worker", force=True)["deleted"] == 0
    assert qb.deleted == []


def test_completion_without_a_usable_keeper_does_not_authorize_cleanup():
    service, qb, _repository = cleaner([
        task("v1", "[Group] Show - 81 [WebRip]"),
        {**task("v2", "[Group] Show - 81 v2 [WebRip]"), "state": "missingFiles"},
    ])
    assert service.run_once(owner="worker", force=True)["deleted"] == 0
    assert qb.deleted == []


def test_shared_file_is_not_deleted_by_revision_cleanup():
    path = "/downloads/Show S2/same.mkv"
    service, qb, _repository = cleaner([
        {**task("v1", "[Group] Show - 81 [WebRip]"), "content_path": path},
        {**task("v2", "[Group] Show - 81 v2 [WebRip]"), "content_path": path},
    ])
    assert service.run_once(owner="worker", force=True)["deleted"] == 0
    assert qb.deleted == []


def test_cleanup_rechecks_lease_before_destructive_call() -> None:
    service, qb, repository = cleaner([
        task("v1", "[Group] Show - 81 [WebRip]", progress=0.5),
        task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
    ])
    repository.renew_lease = lambda *a: False
    assert service.run_once(owner="worker", force=True)["status"] == "lease_lost"
    assert qb.deleted == []


def test_revision_cleanup_keeps_media_when_keeper_changes_during_file_lookup():
    older = task("v1", "[Group] Show - 81 [WebRip]", progress=0.5)
    newer = task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0)
    service, qb, _repository = cleaner([older, newer])
    original = qb.torrent_files

    def moving_during_lookup(value):
        if value == "v1":
            newer["content_path"] = older["content_path"]
        return original(value)

    qb.torrent_files = moving_during_lookup
    assert service.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb.deleted == []


def test_missing_setting_defaults_to_disabled() -> None:
    repository = FakeRepository()
    qb = FakeQb([
        task("v1", "[Group] Show - 81 [WebRip]", progress=0.5),
        task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
    ])
    capabilities = SimpleNamespace(
        qb=qb,
        extract_episode=extract_episode_number,
        configuration=SimpleNamespace(private_payload=lambda: {"services": {}}),
        default_downloader_path=lambda: "/downloads",
        subscription_save_paths=lambda: ["/downloads/Show S2"],
        host_path=None,
    )
    service = DuplicateEpisodeCleaner(SimpleNamespace(duplicate_episodes=capabilities, repository=repository), clock=lambda: 1_000_000.0)
    assert service.run_once(owner="worker", force=True)["status"] == "disabled"
    assert qb.deleted == []


def test_skips_tasks_outside_managed_download_root() -> None:
    service, qb, _repository = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=0.5, folder="/other-nas/Show S2"),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0, folder="/other-nas/Show S2"),
        ],
        subscription_save_paths=["/other-nas/Show S2"],
    )
    assert service.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb.deleted == []


def test_skips_tasks_without_matching_subscription_folder() -> None:
    service, qb, _repository = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=0.5, folder="/downloads/Manual Show"),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0, folder="/downloads/Manual Show"),
        ],
        subscription_save_paths=["/downloads/Show S2"],
    )
    assert service.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb.deleted == []


def test_preserves_completed_and_user_categorized_old_versions_by_default() -> None:
    service, qb, _repository = cleaner([
        {**task("v1", "[Group] Show - 81 [WebRip]", progress=1.0), "state": "uploading"},
        task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
    ])
    assert service.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb.deleted == []

    service_cat, qb_cat, _ = cleaner([
        {**task("v1", "[Group] Show - 81 [WebRip]", progress=0.5), "category": "personal-seed"},
        task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
    ])
    assert service_cat.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb_cat.deleted == []


def test_completed_old_version_can_be_deleted_only_when_explicitly_opted_in(tmp_path) -> None:
    keeper_file = tmp_path / "v2.mkv"
    keeper_file.write_bytes(b"video-data")
    service, qb, _ = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=1.0),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        services={"duplicate_episode_cleanup_delete_completed": True},
        host_path=lambda container_path: keeper_file if container_path.endswith("/v2.mkv") else tmp_path,
    )
    assert service.run_once(owner="worker", force=True)["deleted"] == 1
    assert qb.deleted == [("v1", True)]


def test_skips_when_keeper_file_missing_on_disk(tmp_path) -> None:
    missing = tmp_path / "missing.mkv"
    service, qb, _ = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=0.5),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        host_path=lambda _container_path: missing,
    )
    assert service.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb.deleted == []


def test_skips_unowned_personal_task_in_shared_subscribed_directory() -> None:
    # v2 is owned by sub 1, but v1 in the exact same directory has NO subscription record.
    service, qb, _ = cleaner(
        [
            task("personal-v1", "[Group] Show - 81 [WebRip]", progress=0.5),
            task("sub-v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        subscription_records=(
            [{"id": 1, "save_path": "/downloads/Show S2"}],
            [{"bangumi_id": 1, "qb_hash": "sub-v2"}],
        ),
    )
    assert service.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb.deleted == []


def test_skips_multi_subscription_owned_or_cross_subscription_tasks() -> None:
    # Multi-subscription ownership on v1 -> ambiguous -> must skip.
    service_multi, qb_multi, _ = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=0.5),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        subscription_records=(
            [{"id": 1, "save_path": "/downloads/Show S2"}, {"id": 2, "save_path": "/downloads/Show S2"}],
            [
                {"bangumi_id": 1, "qb_hash": "v1"},
                {"bangumi_id": 2, "qb_hash": "v1"},
                {"bangumi_id": 1, "qb_hash": "v2"},
            ],
        ),
    )
    assert service_multi.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb_multi.deleted == []

    # Different subscriptions sharing a folder -> must skip.
    service_cross, qb_cross, _ = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=0.5),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        subscription_records=(
            [{"id": 1, "save_path": "/downloads/Show S2"}, {"id": 2, "save_path": "/downloads/Show S2"}],
            [{"bangumi_id": 1, "qb_hash": "v1"}, {"bangumi_id": 2, "qb_hash": "v2"}],
        ),
    )
    assert service_cross.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb_cross.deleted == []


def test_string_false_settings_are_never_treated_as_true() -> None:
    service_disabled, qb_disabled, _ = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=0.5),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        services={"duplicate_episode_cleanup_enabled": "false"},
    )
    assert service_disabled.run_once(owner="worker", force=True)["status"] == "disabled"
    assert qb_disabled.deleted == []

    service_completed, qb_completed, _ = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=1.0),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        services={
            "duplicate_episode_cleanup_enabled": True,
            "duplicate_episode_cleanup_delete_completed": "false",
        },
    )
    assert service_completed.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb_completed.deleted == []


def test_skips_when_subscription_ownership_changes_before_delete() -> None:
    calls = 0

    def changing_records():
        nonlocal calls
        calls += 1
        if calls == 1:
            return (
                [{"id": 1, "save_path": "/downloads/Show S2"}],
                [{"bangumi_id": 1, "qb_hash": "v1"}, {"bangumi_id": 1, "qb_hash": "v2"}],
            )
        # Ownership revoked before delete
        return ([{"id": 1, "save_path": "/downloads/Show S2"}], [{"bangumi_id": 1, "qb_hash": "v2"}])

    service, qb, _ = cleaner(
        [
            task("v1", "[Group] Show - 81 [WebRip]", progress=0.5),
            task("v2", "[Group] Show - 81 v2 [WebRip]", progress=1.0),
        ],
        subscription_records=changing_records,
    )
    assert service.run_once(owner="worker", force=True)["status"] == "idle"
    assert qb.deleted == []

@pytest.mark.parametrize("issue", ["short", "unknown", "partial", "category", "recategorized", "changed", "unmounted", "resolver"])
@pytest.mark.parametrize("old_progress", [0.2, 1.0])
def test_keeper_requires_consistent_evidence(tmp_path, issue, old_progress):
    old = task("old", "Show - 05", progress=old_progress)
    new = task("new", "Show - 05 v2")
    keeper = tmp_path / "new.mkv"
    keeper.write_bytes(b"data")
    if issue == "category":
        new["category"] = "private"

    def resolve(path):
        return keeper if path.endswith(".mkv") else tmp_path

    service, qb, _ = cleaner(
        [old, new], host_path=None if issue == "resolver" else resolve,
        services={"duplicate_episode_cleanup_delete_completed": True},
    )
    calls = 0

    def manifest(key):
        nonlocal calls
        row = {"name": key + ".mkv", "size": 4, "progress": 1}
        if key == "new":
            calls += 1
            if issue == "short":
                row["size"] = 100
            if issue == "unknown":
                del row["size"]
            if issue == "partial":
                row["progress"] = 0.5
        elif calls and keeper.exists() and not (tmp_path / "previous").exists():
            if issue == "recategorized":
                new["category"] = "private"
            if issue in ("changed", "unmounted"):
                keeper.rename(tmp_path / "previous")
                if issue == "changed":
                    keeper.write_bytes(b"next")
        return [row]

    qb.torrent_files = manifest
    service.run_once(owner="worker", force=True)
    assert not qb.deleted
