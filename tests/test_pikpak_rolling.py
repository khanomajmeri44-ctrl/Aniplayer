"""End-to-end worker simulation. No production account or network access."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.jobs import JobActor
from ab_monitor.services import pikpak_verification
from ab_monitor.services.pikpak_cleanup import JOB_TYPE, queue_cleanup
from ab_monitor.services.pikpak_drive import inventory
from ab_monitor.services.pikpak_verification import KeepOriginal, gcid_block_size
from job_domain_test_support import read_job_rows
from test_pikpak import (
    HASH_A,
    HASH_B,
    NOW,
    FakeResponse,
    RawResponse,
    http_error,
    refresh_response,
    service,
    torrent,
)

START = datetime.fromtimestamp(NOW, UTC).isoformat()
END = datetime.fromtimestamp(NOW + 1200, UTC).isoformat()
CREATED = datetime.fromtimestamp(NOW + 720, UTC).isoformat()


def gcid(data: bytes) -> str:
    # Independent reference for the synthetic fixtures (< 128 MiB).
    chunks = [hashlib.sha1(data[i:i + 262144]).digest() for i in range(0, len(data), 262144)]
    return hashlib.sha1(b"".join(chunks)).hexdigest().upper()


class Drive:
    """Stateful fake with a separate, unrelated private file and a real job board."""

    def __init__(self, root: Path, *, multiple: bool = False, media: bytes = b"fictional video"):
        self.service, self.qb, self.repo, self.settings, _ = service(
            services={"pikpak_enabled": True, "pikpak_refresh_token": "token"},
            torrents=[torrent(HASH_A, "stalledDL", name="Show", last_activity=1)], downloader_root=str(root),
        )
        self.service.capabilities = replace(self.service.capabilities, open_response=self.open)
        self.payloads = {"private": b"other", "video": media}
        self.names = {"video": "episode.mkv", "private": "mine.mp4"}
        self.root = root
        self.root_id = "folder" if multiple else "video"
        if multiple:
            self.payloads.update(video2=b"second", sub=b"subtitles", cover=b"picture")
            self.names.update(video2="second.mp4", sub="episode.ass", cover="cover.jpg")
        self.entries = {k: {
            "kind": "drive#file", "name": self.names[k], "id": k, "size": str(len(data)),
            "hash": gcid(data), "parent_id": "folder" if multiple and k != "private" else "downloads",
            "created_time": CREATED, "web_content_link": "https://cdn.example/" + k,
        } for k, data in self.payloads.items()}
        if multiple:
            self.entries["folder"] = {"kind": "drive#folder", "id": "folder", "name": "Show"}
        self.calls: list[tuple[str, str]] = []
        self.released: list[str] = []
        self.mode = "normal"
        self.subject = "account"
        self.task = {
            "phase": "PHASE_TYPE_COMPLETE", "id": "T", "name": "Show", "file_id": self.root_id,
            "created_time": START, "updated_time": END, "params": {"url": "magnet:?xt=urn:btih:" + HASH_A},
        }

    def open(self, request, timeout):
        url = urllib.parse.urlsplit(request.full_url)
        path = url.path
        method = request.get_method()
        self.calls.append((method, path))
        if path.endswith("/auth/token"):
            return FakeResponse({**refresh_response(), "sub": self.subject})
        if url.hostname == "cdn.example":
            return RawResponse(self.payloads[path[1:]])
        if path.endswith("/tasks/T"):
            return FakeResponse({"task": self.task})
        if path.endswith("/files") and method == "POST":
            return FakeResponse({"task": {"id": "T"}})
        if path.endswith("/files"):
            return FakeResponse({"files": [x for x in self.entries.values() if x.get("parent_id") == "folder"]})
        if "/files/" in path:
            item = self.entries.get(path.split("/")[-1])
            if item is None:
                raise http_error(404, {})
            return FakeResponse(item)
        if method == "POST" and path == "/drive/v1/files:batchDelete":
            body = json.loads(request.data)
            assert set(body) == {"ids"} and len(body["ids"]) == 1
            key = body["ids"][0]
            self.released.append(key)
            assert key in {"video", "video2"}
            if self.mode != "delayed":
                del self.entries[key]
            if self.mode == "disconnect":
                raise urllib.error.URLError("lost after write")
            return FakeResponse({"task_id": "delete-job"})
        raise AssertionError(f"Unexpected network call {method} {path}")

    @property
    def item(self):
        return self.service._load_state()["items"][HASH_A]

    def job(self, kind: str, status: str = "queued"):
        jobs = read_job_rows(self.service.jobs)
        rows = [job for job in jobs.values() if job["type"] == kind and job["status"] == status]
        assert len(rows) == 1, [(j["type"], j["status"], j.get("error")) for j in jobs.values()]
        return rows[0]["id"]

    def retrieve(self):
        assert self.service.run_offload_cycle()["submitted_now"] == 1
        self.service.run_offload_cycle()
        job = self.job("pikpak_retrieve")
        self.service.run_retrieve_job(job)
        return read_job_rows(self.service.jobs)[job]

    def cleanup(self):
        self.service.run_offload_cycle()
        queue_cleanup(self.service)
        job = self.job(JOB_TYPE)
        self.service.run_cleanup_job(job)
        return read_job_rows(self.service.jobs)[job]


@pytest.fixture(autouse=True)
def isolated_dns(monkeypatch):
    monkeypatch.setattr("ab_monitor.agents.network.pinned_public_target", lambda url: ("cdn.example", "93.184.216.34"))


@pytest.fixture
def machine(tmp_path, monkeypatch):
    monkeypatch.setattr(pikpak_verification, "decode_frame", lambda fd: None)
    drive = Drive(tmp_path)
    assert drive.retrieve()["status"] == "succeeded"
    assert not drive.released
    return drive


def test_default_on_round_trip_keeps_local_and_all_other_files(machine) -> None:
    assert machine.service.settings().rolling_enabled
    assert machine.item["cleanup"] == "pending"
    assert machine.cleanup()["status"] == "succeeded"
    assert machine.item["cleanup"] == "done"
    assert machine.released == ["video"]
    assert set(machine.entries) == {"private"}
    assert (machine.root / "Show" / "episode.mkv").read_bytes() == machine.payloads["video"]
    for _ in range(4):
        machine.service.run_offload_cycle()
    assert machine.released == ["video"]
    assert len(machine.qb.items) == 1
    assert machine.service.rescue_tasks()["released_videos"] == 1
    assert not machine.service.rescue_tasks()["failures"]
    assert not any("trash" in path.lower() for _, path in machine.calls)


def test_multi_video_release_keeps_folder_subtitles_cover_and_unrelated_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(pikpak_verification, "decode_frame", lambda fd: None)
    machine = Drive(tmp_path, multiple=True)
    assert machine.retrieve()["status"] == "succeeded"
    result = machine.cleanup()
    assert result["status"] == "succeeded" and machine.item["cleanup"] == "done"
    assert machine.released == ["video", "video2"]
    assert set(machine.entries) == {"sub", "cover", "folder", "private"}
    assert len(list((tmp_path / "Show").iterdir())) == 4
    assert machine.service.rescue_tasks()["released_videos"] == 2


@pytest.mark.parametrize("reason", ["later_upload", "moved", "corrupt_second", "user_added_file", "new_owner"])
def test_folder_preflight_is_all_or_nothing(tmp_path, monkeypatch, reason) -> None:
    monkeypatch.setattr(pikpak_verification, "decode_frame", lambda fd: None)
    drive = Drive(tmp_path, multiple=True)
    if reason == "later_upload":
        drive.entries["video2"]["created_time"] = "2026-11-01T11:00:00Z"
    assert drive.retrieve()["status"] == "succeeded"
    if reason == "corrupt_second":
        (tmp_path / "Show" / "second.mp4").write_bytes(b"broken")
    if reason == "moved":
        drive.entries["video2"]["parent_id"] = "mine"
    if reason == "user_added_file":
        drive.entries["video2"]["hash"] = gcid(b"foreign")
    if reason == "new_owner":
        drive.service._update_item(HASH_A, account_ref="another")
    assert drive.cleanup()["status"] == "failed"
    assert not drive.released
    assert drive.item["phase"] == "retrieved"
    assert drive.service.rescue_tasks()["failures"][0]["failure"]["stage"] == "cleanup"


@pytest.mark.parametrize("reason", [
    "wrong_hash", "missing_hash", "same_size_fake", "replaced", "symlink", "hardlink",
    "folder", "moved", "renamed", "different_task", "changed_magnet", "new_root",
    "duplicate", "starred", "in_trash", "missing_local", "lost_receipt", "missing_subject",
])
def test_never_release_unverified_or_different_content(machine, reason) -> None:
    entry = machine.entries["video"]
    path = machine.root / "Show" / "episode.mkv"
    other = machine.root / "new.mkv"
    other.write_bytes(path.read_bytes())
    if reason == "wrong_hash":
        entry["hash"] = gcid(b"different")
    elif reason == "missing_hash":
        entry.pop("hash")
    elif reason == "same_size_fake":
        info = path.stat()
        path.write_bytes(b"x" * info.st_size)
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    elif reason == "replaced":
        other.replace(path)
    elif reason == "symlink":
        path.unlink()
        path.symlink_to(other)
    elif reason == "hardlink":
        os.link(path, machine.root / "shared")
    elif reason == "folder":
        entry["kind"] = "drive#folder"
    elif reason == "moved":
        entry["parent_id"] = "another"
    elif reason == "renamed":
        entry["name"] = "new.mkv"
    elif reason == "different_task":
        machine.task["id"] = "someone"
    elif reason == "changed_magnet":
        machine.task["params"]["url"] = "magnet:?xt=urn:btih:" + HASH_B
    elif reason == "new_root":
        machine.task["file_id"] = "other"
    elif reason == "duplicate":
        machine.repo.entries[("pikpak_offload", "state")]["value"]["items"][HASH_B] = {
            "file_id": "video", "phase": "exists",
        }
    elif reason == "starred":
        entry["starred"] = True
    elif reason == "in_trash":
        entry["trashed"] = True
    elif reason == "missing_local":
        path.unlink()
    elif reason == "lost_receipt":
        for receipt in (machine.root / ".aniplayer-fetch-state").glob("*.json"):
            receipt.rename(receipt.with_suffix(".moved"))
    elif reason == "missing_subject":
        machine.service._user_id = ""
    assert machine.cleanup()["status"] == "failed"
    assert not machine.released
    assert machine.item["cleanup"] == "blocked"
    assert machine.item["phase"] == "retrieved"


@pytest.mark.parametrize("reason", ["disabled", "disabled_during", "changed_account", "superseded", "revoked"])
def test_settings_and_live_ownership_rechecked_at_commit(machine, monkeypatch, reason) -> None:
    drive = machine
    queue_cleanup(drive.service)
    job = drive.job(JOB_TYPE)
    if reason == "disabled":
        drive.settings.services["pikpak_rolling_enabled"] = False

    def change(_fd):
        if reason == "disabled_during":
            drive.settings.services["pikpak_rolling_enabled"] = False
        if reason == "changed_account":
            drive.subject = "different"
            drive.settings.services["pikpak_refresh_token"] = "rebound"
        if reason == "superseded":
            drive.service._update_item(HASH_A, task_id="replacement")
        if reason == "revoked":
            drive.service.runtime.job_board.service.recover_after_restart(requeue=True)

    monkeypatch.setattr(pikpak_verification, "decode_frame", change)
    drive.service.run_cleanup_job(job)
    assert not drive.released
    if reason == "revoked":
        assert read_job_rows(drive.service.jobs)[job]["status"] == "queued"
    if reason == "superseded":
        assert drive.item["task_id"] == "replacement" and not drive.item.get("cleanup_intent")


def test_canceled_before_first_post_keeps_cloud_original(machine, monkeypatch) -> None:
    queue_cleanup(machine.service)
    job = machine.job(JOB_TYPE)

    def cancel(_fd):
        machine.service.runtime.job_board.service.job_action({"job_id": job, "action": "cancel"}, JobActor.system())

    monkeypatch.setattr(pikpak_verification, "decode_frame", cancel)
    machine.service.run_cleanup_job(job)
    assert not machine.released
    assert read_job_rows(machine.service.jobs)[job]["status"] == "canceled"
    assert machine.item["cleanup"] == "retained"


@pytest.mark.parametrize("mode", ["disconnect", "delayed"])
def test_unconfirmed_post_is_reconciled_by_reads_without_replaying(machine, mode) -> None:
    machine.mode = mode
    machine.cleanup()
    assert machine.released == ["video"] and machine.item["cleanup"] == "confirm"
    assert machine.service.rescue_tasks()["released_videos"] == 0
    machine.entries.pop("video", None)
    machine.service.clock = lambda: NOW + 600
    assert machine.cleanup()["status"] == "succeeded"
    assert machine.item["cleanup"] == "done"
    assert machine.released == ["video"]


def test_disabling_at_submission_does_not_retroactively_opt_in(tmp_path) -> None:
    machine = Drive(tmp_path)
    machine.settings.services["pikpak_rolling_enabled"] = False
    assert machine.retrieve()["status"] == "succeeded"
    machine.settings.services["pikpak_rolling_enabled"] = True
    machine.service.run_offload_cycle()
    assert not any(row["type"] == JOB_TYPE for row in read_job_rows(machine.service.jobs).values())
    assert not machine.released and machine.item["cleanup"] == "retained"


@pytest.mark.parametrize("missing", [
    ("rolling",), ("rolling_epoch",), ("created_by_project",), ("verified_sources",),
    ("verified_sources", "rolling", "rolling_epoch", "created_by_project", "account_ref", "cleanup"),
])
def test_even_a_perfect_local_copy_never_opts_older_records_into_deletion(machine, missing) -> None:
    item = machine.repo.entries[("pikpak_offload", "state")]["value"]["items"][HASH_A]
    for key in missing:
        item.pop(key, None)
    for _ in range(3):
        machine.service.run_offload_cycle()
    assert not any(row["type"] == JOB_TYPE for row in read_job_rows(machine.service.jobs).values())
    assert not machine.released
    assert (machine.root / "Show" / "episode.mkv").read_bytes() == machine.payloads["video"]


@pytest.mark.parametrize("phase", ["submitted", "running", "complete", "failed", "error"])
def test_old_or_retried_tasks_retrieve_normally_but_never_gain_cleanup_on_upgrade(tmp_path, phase):
    drive = Drive(tmp_path)
    app = drive.service
    assert app.run_offload_cycle()["submitted_now"] == 1
    item = drive.repo.entries[(app.namespace, app.state_key)]["value"]["items"][HASH_A]
    for key in ("rolling", "rolling_epoch", "created_by_project", "account_ref"):
        item.pop(key, None)
    item.update(phase=phase, file_id="video", updated_at=NOW - 7 * 3600)
    if phase in {"error", "failed"}:
        item.update(task_id="", error="Insufficient storage")
        app.run_offload_cycle()
    app.run_offload_cycle()
    app.run_retrieve_job(drive.job("pikpak_retrieve"))
    assert drive.item["phase"] == "retrieved"
    assert drive.item["cleanup"] == "retained"
    app.run_offload_cycle()
    assert not any(j["type"] == JOB_TYPE for j in read_job_rows(app.jobs).values())
    assert not drive.released


@pytest.mark.parametrize("change", ["earlier_task", "later_task", "missing", "untrusted_time", "preexisting_video"])
def test_reused_outputs_even_with_complete_local_copy_are_retained(tmp_path, monkeypatch, change):
    monkeypatch.setattr(pikpak_verification, "decode_frame", lambda fd: None)
    drive = Drive(tmp_path)
    if change == "preexisting_video":
        drive.entries["video"]["created_time"] = datetime.fromtimestamp(NOW - 60, UTC).isoformat()
    elif change == "missing":
        drive.task.pop("created_time")
    elif change == "untrusted_time":
        drive.task["created_time"] = "invalid"
    else:
        when = NOW + (-3600 if change == "earlier_task" else 120)
        drive.task["created_time"] = datetime.fromtimestamp(when, UTC).isoformat()
    assert drive.retrieve()["status"] == "succeeded"
    assert drive.cleanup()["status"] == "failed"
    assert not drive.released


@pytest.mark.parametrize("point", ["submitted", "pending", "queued", "verified"])
def test_new_rolling_window_invalidates_previously_enrolled_tasks(tmp_path, monkeypatch, point):
    drive = Drive(tmp_path)
    app = drive.service
    def toggle(*_):
        drive.settings.services["pikpak_rolling_epoch"] = "new-window"
    monkeypatch.setattr(pikpak_verification, "decode_frame", toggle if point == "verified" else lambda _: None)
    app.run_offload_cycle()
    if point == "submitted":
        toggle()
    app.run_offload_cycle()
    app.run_retrieve_job(drive.job("pikpak_retrieve"))
    if point == "pending":
        toggle()
    queue_cleanup(app)
    if point == "queued":
        toggle()
    if point in {"queued", "verified"}:
        app.run_cleanup_job(drive.job(JOB_TYPE))
    app.run_offload_cycle()
    assert not drive.released
    assert drive.item["cleanup"] in {"blocked", "retained"}
    assert not any(row["type"] == JOB_TYPE and row["status"] == "queued" for row in read_job_rows(app.jobs).values())


def test_settled_hash_does_not_download_again_after_display_retention(machine) -> None:
    machine.cleanup()
    machine.service.clock = lambda: NOW + 40 * 86400
    assert machine.service.run_offload_cycle()["submitted_now"] == 0
    assert machine.released == ["video"]


@pytest.mark.parametrize("suffix", ["mkv", "mp4", "ts"])
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="real video decoding needs FFmpeg")
def test_actual_download_and_frame_decode_then_release(tmp_path, suffix) -> None:
    path = tmp_path / ("source." + suffix)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=80x64:r=5:d=1",
                    "-c:v", "mpeg2video", str(path)], check=True)
    machine = Drive(tmp_path, media=path.read_bytes())
    machine.entries["video"]["name"] = "episode." + suffix
    assert machine.retrieve()["status"] == "succeeded"
    assert machine.cleanup()["status"] == "succeeded"
    assert machine.released == ["video"]
    assert (tmp_path / "Show" / ("episode." + suffix)).read_bytes() == path.read_bytes()


def test_corrupt_file_is_never_deleted_even_if_hash_matches(tmp_path) -> None:
    drive = Drive(tmp_path)
    drive.retrieve()
    assert drive.cleanup()["status"] == "failed"
    assert not drive.released


def test_pagination_and_cycle_are_never_mistaken_for_complete_inventory() -> None:
    root = {"id": "folder", "kind": "drive#folder"}
    pages: dict[str, Any] = {
        "": {"files": [{"id": "a", "name": "video.mp4"}], "next_page_token": "next"},
        "next": {"files": [{"id": "b", "name": "video2.mp4"}]},
    }
    report = inventory("folder", root, lambda _, token: pages[token])
    assert len(report) == 2 and not report.truncated
    pages["next"]["next_page_token"] = "next"
    assert inventory("folder", root, lambda _, token: pages[token]).truncated
    pages["next"] = {"files": [root]}
    assert inventory("folder", root, lambda _, token: pages[token]).truncated
    with pytest.raises(KeepOriginal):
        inventory("different", root, lambda *_: {})


@pytest.mark.parametrize("size,expected", [(1, 1), (128 << 20, 1), ((128 << 20) + 1, 2),
                                          (256 << 20, 2), ((256 << 20) + 1, 4), (10 << 30, 8)])
def test_provider_checksum_block_boundaries(size: int, expected: int) -> None:
    assert gcid_block_size(size) == expected * 262144
