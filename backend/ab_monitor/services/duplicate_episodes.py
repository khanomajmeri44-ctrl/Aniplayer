"""Delete superseded v1 episode torrents once a v2 of the same episode is complete.

Fansub releases often ship a fixed ``v2``; both copies then sit in the same
download folder and the show lists two playable files for one episode (or a
dead partial v1 keeps occupying disk). This pass removes the superseded
versions at the qB-task level with ``deleteFiles`` so no orphan files or
missingFiles tasks are left behind.

A task is only deleted when ALL of the following hold:
- it lives in the same ``save_path`` folder as a ``vN`` (N>=2) task of the
  same release name after removing the revision marker;
- the keeper has completed and qB reports a usable, distinct single video;
- the candidate owns one video that is not also referenced by another task;
- the candidate itself is still selected by name (it never deletes the
  highest version present).

Nothing is paused, resumed, rechecked or moved, and files outside qB are
never touched.
"""

from __future__ import annotations

import logging
import re
import stat
import time
from collections.abc import Callable
from typing import Any

from ..capabilities.download_maintenance import DuplicateRuntime
from ..rules.episodes import is_collection_title
from ..rules.sources import torrent_hash_from_url
from ..rules.torrent_deletion import (
    has_unstable_paths,
    other_tasks_may_use_path,
    qb_media_path,
    qb_progress,
    same_torrent_in,
    sole_video_path,
)

LOG = logging.getLogger("ab_monitor.duplicate_episodes")

STATE_VERSION = 1
NAMESPACE = "duplicate_episode_cleanup"
LEASE_KEY = "duplicate-episode-cleanup"
THROTTLE_SECONDS = 30 * 60.0
COMPLETED_PROGRESS = 0.999999
MANAGED_QB_CATEGORIES = frozenset({"", "bangumi", "bangumicollection"})

_VERSION_RE = re.compile(r"(?:^|[^a-z0-9])v(?:er(?:sion)?)?[\s._-]*(\d{1,2})(?=[^0-9]|$)", re.IGNORECASE)
# The legacy episode extractor handles "E81v2" but not "- 81 v2 [" (space
# before the version token); strip version tokens before asking it.
_VERSION_TOKEN_RE = re.compile(r"(?:^|[\s._\-\[(])v(?:er(?:sion)?)?[\s._-]*\d{1,2}(?=$|[\s._\-\]\)])", re.IGNORECASE)


def release_version(name: str) -> int:
    """Version number encoded in a release name; unmarked releases count as v1."""
    text = str(name or "")
    last = 1
    for match in _VERSION_RE.finditer(text):
        try:
            value = int(match.group(1))
        except ValueError:
            continue
        if 2 <= value <= 99:
            last = value
    return last


def _usable_keeper(task: dict[str, Any], progress: float | None) -> bool:
    return (
        progress is not None
        and progress == 1.0
        and not has_unstable_paths(task)
        and str(task.get("state") or "").lower() not in {"error", "missingfiles", "unknown"}
    )


def _is_managed_category(task: dict[str, Any]) -> bool:
    category = str(task.get("category") or "").strip().lower()
    return category in MANAGED_QB_CATEGORIES


def _eligible_candidate_progress(progress: float | None, *, delete_completed: bool) -> bool:
    if progress is None:
        return False
    return delete_completed or progress < COMPLETED_PROGRESS


def _strict_bool_setting(services: dict[str, Any], key: str) -> bool:
    return services.get(key) is True


def _extract_record_hashes(row: dict[str, Any]) -> set[str]:
    hashes: set[str] = set()
    for field in ("qb_hash", "hash"):
        raw = str(row.get(field) or "").strip().lower()
        if raw:
            hashes.add(raw)
    for field in ("url", "magnet"):
        raw = str(row.get(field) or "").strip()
        if raw:
            parsed = torrent_hash_from_url(raw)
            if parsed:
                hashes.add(parsed.lower())
    return hashes


class DuplicateEpisodeCleaner:
    def __init__(self, runtime: DuplicateRuntime, *, clock: Callable[[], float] = time.time):
        self.capabilities = runtime.duplicate_episodes
        self.repository = runtime.repository
        self.clock = clock
        self._last_run = 0.0

    def settings(self) -> bool:
        services = self.capabilities.configuration.private_payload().get("services") or {}
        return _strict_bool_setting(services, "duplicate_episode_cleanup_enabled")

    def _delete_completed_enabled(self) -> bool:
        services = self.capabilities.configuration.private_payload().get("services") or {}
        return _strict_bool_setting(services, "duplicate_episode_cleanup_delete_completed")

    def _managed_download_root(self) -> Any:
        services = self.capabilities.configuration.private_payload().get("services") or {}
        raw = str(services.get("downloader_path") or "").strip()
        if not raw:
            default_fn = getattr(self.capabilities, "default_downloader_path", None)
            if callable(default_fn):
                raw = str(default_fn() or "").strip()
        root = qb_media_path(raw)
        if root is None or len(root.parts) < 2:
            return None
        return root

    def _subscription_ownership(self, managed_root: Any) -> tuple[dict[int, str], dict[str, set[int]]]:
        fetcher = getattr(self.capabilities, "subscription_records", None)
        if not callable(fetcher):
            return {}, {}
        try:
            bangumi_rows, torrent_rows = fetcher()
        except Exception:
            LOG.exception("duplicate episode cleanup failed to read subscription records; skipping")
            return {}, {}
        active_subs: dict[int, str] = {}
        for row in bangumi_rows or ():
            if not isinstance(row, dict) or row.get("deleted"):
                continue
            try:
                sub_id = int(row.get("id") or 0)
            except (TypeError, ValueError):
                continue
            path = qb_media_path(str(row.get("save_path") or "").strip())
            if sub_id > 0 and path is not None and managed_root in path.parents:
                active_subs[sub_id] = str(path)
        if not active_subs:
            return {}, {}
        hash_owners: dict[str, set[int]] = {}
        for row in torrent_rows or ():
            if not isinstance(row, dict) or row.get("deleted"):
                continue
            try:
                sub_id = int(row.get("bangumi_id") or 0)
            except (TypeError, ValueError):
                continue
            if sub_id <= 0:
                continue
            for digest in _extract_record_hashes(row):
                hash_owners.setdefault(digest, set()).add(sub_id)
        return active_subs, hash_owners

    @staticmethod
    def _unique_owner(
        task: dict[str, Any],
        folder: Any,
        active_subs: dict[int, str],
        hash_owners: dict[str, set[int]],
    ) -> int | None:
        digest = str(task.get("hash") or "").strip().lower()
        if not digest or folder is None:
            return None
        owners = hash_owners.get(digest)
        if not owners or len(owners) != 1:
            return None
        sub_id = next(iter(owners))
        expected_folder = active_subs.get(sub_id)
        if not expected_folder or str(folder) != expected_folder:
            return None
        return sub_id

    def _keeper_evidence(self, task: dict[str, Any]) -> tuple[Any, ...] | None:
        resolve = getattr(self.capabilities, "host_path", None)
        if not callable(resolve) or not _is_managed_category(task) or not _usable_keeper(task, qb_progress(task)):
            return None
        try:
            files = self.capabilities.qb.torrent_files(str(task["hash"]))
            path = sole_video_path(task, files)
            if path is None:
                return None
            entry = files[0]
            size = entry.get("size")
            if (type(size) is not int or size <= 0 or task.get("size", size) != size
                    or type(entry.get("progress")) not in (float, int) or entry["progress"] != 1
                    or entry.get("priority", 1) <= 0):
                return None
            host = resolve(str(path))
            managed = self._managed_download_root()
            if managed is None or managed not in path.parents:
                return None
            root = resolve(str(managed))
            if host is None or root is None or root.resolve(strict=True) not in host.resolve(strict=True).parents:
                return None
            st = host.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_size != size:
                return None
            return path, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns
        except Exception:
            return None

    def run_once(self, *, owner: str, force: bool = False) -> dict[str, Any]:
        now = float(self.clock())
        if not force and now - self._last_run < THROTTLE_SECONDS:
            return {"status": "throttled"}
        self._last_run = now
        if not self.settings():
            return {"status": "disabled", "deleted": 0}
        if not self.repository.acquire_lease(LEASE_KEY, owner, 120):
            return {"status": "lease_busy", "deleted": 0}
        try:
            return self._run_locked(now, owner)
        finally:
            self.repository.release_lease(LEASE_KEY, owner)

    def _run_locked(self, now: float, owner: str) -> dict[str, Any]:
        qb = self.capabilities.qb
        extract_episode_number = self.capabilities.extract_episode
        managed_root = self._managed_download_root()
        if managed_root is None:
            return self._finish_status(now, [], 0, False)
        active_subs, hash_owners = self._subscription_ownership(managed_root)
        if not active_subs or not hash_owners:
            return self._finish_status(now, [], 0, False)
        delete_completed = self._delete_completed_enabled()

        def episode_of(name: str) -> float | None:
            probe = _VERSION_TOKEN_RE.sub(" ", str(name or ""))
            value = extract_episode_number(probe)
            try:
                return float(value) if value is not None else None
            except (TypeError, ValueError):
                return None

        inventory = qb.torrents()
        groups: dict[tuple[int, str, float, str], list[dict[str, Any]]] = {}
        for task in inventory:
            name = str(task.get("name") or "")
            folder = qb_media_path(task.get("save_path"))
            episode = episode_of(name)
            if episode is None or not name or folder is None or not task.get("hash") or is_collection_title(name):
                continue
            if managed_root not in folder.parents:
                continue
            sub_id = self._unique_owner(task, folder, active_subs, hash_owners)
            if sub_id is None:
                continue
            # A short title prefix can match a different work, season or SP.
            # Group only identical releases uniquely owned by the same subscription.
            family = " ".join(_VERSION_TOKEN_RE.sub(" ", name).split())
            groups.setdefault((sub_id, str(folder), episode, family), []).append(task)

        deleted: list[str] = []
        errors = 0
        lease_lost = False
        for (sub_id, _folder_str, _ep, _family), members in groups.items():
            top = max(release_version(str(task.get("name") or "")) for task in members)
            if len(members) < 2 or top < 2:
                continue
            keepers = [task for task in members if release_version(str(task.get("name") or "")) == top]
            keeper = None
            keeper_path = None
            for task in keepers:
                evidence = self._keeper_evidence(task)
                if evidence is not None:
                    keeper = task
                    keeper_path = evidence[0]
                    break
            if keeper is None or keeper_path is None:
                continue
            for task in members:
                if task in keepers:
                    continue
                if has_unstable_paths(task) or not _is_managed_category(task):
                    continue
                if not _eligible_candidate_progress(qb_progress(task), delete_completed=delete_completed):
                    continue
                try:
                    path = sole_video_path(task, qb.torrent_files(str(task["hash"])))
                    if path is None or path == keeper_path or other_tasks_may_use_path(path, task, inventory):
                        continue
                    fresh_inventory = qb.torrents()
                    fresh_subs, fresh_owners = self._subscription_ownership(managed_root)
                except Exception:
                    continue
                current = same_torrent_in(task, fresh_inventory)
                current_keeper = same_torrent_in(keeper, fresh_inventory)
                if current is None or current_keeper is None or has_unstable_paths(current):
                    continue
                if (not _is_managed_category(current) or current.get("category") != task.get("category")
                        or current_keeper.get("category") != keeper.get("category")):
                    continue
                if not self.settings() or self._managed_download_root() != managed_root:
                    continue
                if not _eligible_candidate_progress(
                    qb_progress(current), delete_completed=delete_completed and self._delete_completed_enabled(),
                ):
                    continue
                try:
                    if sole_video_path(current, qb.torrent_files(str(current["hash"]))) != path:
                        continue
                except Exception:
                    continue
                current_folder = qb_media_path(current.get("save_path"))
                keeper_folder = qb_media_path(current_keeper.get("save_path"))
                if (
                    self._unique_owner(current, current_folder, fresh_subs, fresh_owners) != sub_id
                    or self._unique_owner(current_keeper, keeper_folder, fresh_subs, fresh_owners) != sub_id
                ):
                    continue
                if (
                    self._keeper_evidence(current_keeper) != evidence
                    or other_tasks_may_use_path(path, current, fresh_inventory)
                ):
                    continue
                if not self.repository.renew_lease(LEASE_KEY, owner, 120):
                    LOG.warning("duplicate episode cleanup lost its lease; no further tasks will be deleted")
                    lease_lost = True
                    break
                try:
                    qb.delete(str(task["hash"]), delete_files=True)
                except Exception:
                    errors += 1
                    LOG.exception("failed to delete superseded episode task hash=%s", str(task["hash"])[:12])
                    continue
                deleted.append(str(task.get("name") or ""))
            if lease_lost:
                break
        return self._finish_status(now, deleted, errors, lease_lost)

    def _finish_status(self, now: float, deleted: list[str], errors: int, lease_lost: bool) -> dict[str, Any]:
        status = {
            "version": STATE_VERSION,
            "status": "lease_lost" if lease_lost else "errors" if errors else "deleted" if deleted else "idle",
            "updated_at": now,
            "deleted": len(deleted),
            "errors": errors,
            "names": deleted[:20],
        }
        self.repository.set_cache(NAMESPACE, "last", {key: value for key, value in status.items() if key != "names"}, ts=now)
        if deleted:
            try:
                self.repository.record_audit(
                    f"duplicate-cleanup:{int(now)}",
                    None,
                    "qb.duplicate_cleanup.delete",
                    "qb:torrents",
                    {"count": len(deleted), "names": deleted},
                )
            except Exception:
                LOG.exception("failed to record duplicate cleanup audit")
        return status
