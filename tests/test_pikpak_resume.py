"""CDN stream interruption, offset checks, cancellation, and stale submission barriers."""
from __future__ import annotations

import hashlib
import urllib.error
from pathlib import Path

import pytest
from ab_monitor.services.netdisk_files import NetdiskFile
from ab_monitor.services.pikpak_verification import KeepOriginal
from test_pikpak import HASH_A, HASH_B, NOW, RawResponse, complete_item, http_error, refresh_response, service, torrent

DATA = b"abcdefghijk"
GCID = hashlib.sha1(hashlib.sha1(DATA).digest()).hexdigest()
SRC = "pikpak:download"
URL = "https://fixture.invalid/media"
CFG = {"pikpak_enabled": True, "pikpak_refresh_token": "token"}


class Broken(RawResponse):
    def read(self, amount=None):
        if self.offset == len(self.body):
            raise urllib.error.URLError("stream interrupted")
        return super().read(amount)


def partial(start: int, data: bytes) -> RawResponse:
    return RawResponse(data, status=206, headers={"Content-Range": f"bytes {start}-10/11"})


@pytest.mark.parametrize("initial", [RawResponse(DATA[:3]), Broken(DATA[:3])])
def test_interrupted_stream_without_validator_requires_final_provider_checksum(tmp_path, initial) -> None:
    built, _, _, _, client = service(responses=[initial, partial(3, DATA[3:])])
    target = tmp_path / "media.bin"
    assert built._download_to_file(URL, target, expected_size=11, source_key=SRC, digest=GCID) == 11
    assert target.read_bytes() == DATA
    assert client.requests[1].headers["Range"] == "bytes=3-"
    assert "If-range" not in client.requests[1].headers


@pytest.mark.parametrize("reason", ["short", "wrong_start", "changed", "oversized"])
def test_changed_or_truncated_stream_never_becomes_a_published_file(tmp_path, reason) -> None:
    rest = {
        "short": [partial(3, DATA[3:5]), partial(5, b"")],
        "wrong_start": [partial(5, DATA[3:])],
        "changed": [partial(3, b"01234567")],
        "oversized": [partial(3, DATA[3:] + b"!")],
    }
    built, *_ = service(responses=[Broken(DATA[:3]), *rest[reason]])
    target = tmp_path / "media.bin"
    from ab_monitor.services.pikpak import PikPakError
    with pytest.raises((KeepOriginal, ValueError, urllib.error.URLError, PikPakError)):
        built._download_to_file(URL, target, expected_size=11, source_key=SRC, digest=GCID)
    assert not target.exists()


def test_unverified_partial_without_etag_does_not_resume(tmp_path) -> None:
    built, _, _, _, client = service(responses=[Broken(DATA[:3])])
    with pytest.raises(urllib.error.URLError):
        built._download_to_file(URL, tmp_path / "media.bin", expected_size=11, source_key=SRC)
    assert len(client.requests) == 1
    assert not (tmp_path / "media.bin").exists()


def test_prior_part_and_receipt_kept_when_recorded_digest_becomes_available(tmp_path) -> None:
    target = tmp_path / "media.bin"
    old = NetdiskFile(target, SRC, 11)
    with old.open_part(0, {}) as part:
        part.write(DATA[:3])
    snapshot = old.receipt.read_bytes()
    built, *_ = service(responses=[RawResponse(DATA)])
    built._download_to_file(URL, target, expected_size=11, source_key=SRC, digest=GCID)
    assert target.read_bytes() == DATA
    assert old.part.read_bytes() == DATA[:3] and old.receipt.read_bytes() == snapshot


def test_stale_retrieval_flags_never_cross_cloud_task_generations() -> None:
    built, *_ = service()
    complete_item(built, extra={"task_id": "old", "phase": "retrieved", "retrieved_at": NOW, "cleanup": "done",
                                "verified_sources": [{"name": "old"}], "output_dir": "/old", "retrieve_failed": True})
    fresh = {"version": 1, "items": {HASH_A: {"task_id": "new", "phase": "submitted", "submitted_at": NOW}}}
    built._save_state(fresh, status="active", now=NOW)
    assert built._load_state() == fresh
    assert set(fresh["items"][HASH_A]) == {"task_id", "phase", "submitted_at"}


def test_late_queued_job_cannot_overwrite_new_task_state() -> None:
    built, *_, client = service(services=CFG)
    complete_item(built, extra={"task_id": "new"})
    job = built.submit_retrieve_job(torrent_hash=HASH_A, task_id="before", name="test")
    before = built._load_state()
    built.run_retrieve_job(job["id"])
    assert not client.requests and built._load_state() == before


def test_first_storage_full_stops_new_submissions_but_not_retrieval() -> None:
    built, *_, client = service(
        services=CFG,
        torrents=[torrent(HASH_B, "stalledDL", last_activity=1), torrent("c" * 40, "stalledDL", last_activity=2)],
        responses=[refresh_response(), http_error(400, {"error": "storage_full"})],
    )
    complete_item(built)
    summary = built.run_offload_cycle()
    assert summary["failure_counts"] == {"storage_full": 1}
    assert len(client.requests) == 2
    assert built._load_state()["items"][HASH_A]["retrieve"] == "queued"
    assert built._load_state()["items"][HASH_B]["phase"] == "error"


def test_two_busy_slots_leave_later_stalled_downloads_in_qb_until_a_video_lands() -> None:
    built, qb, repo, _, client = service(
        services=CFG, torrents=[torrent("c" * 40, "stalledDL", last_activity=1)],
        responses=[refresh_response(), {"task": {"id": "new"}}],
    )
    complete_item(built)
    state = built._load_state()
    state["items"][HASH_B] = {"task_id": "second", "phase": "complete", "submitted_at": NOW}
    repo.set_cache(built.namespace, built.state_key, state)
    assert built.run_offload_cycle()["submitted_now"] == 0
    assert not client.requests
    built._update_item(HASH_A, phase="retrieved", retrieve="", cleanup="done")
    assert built.run_offload_cycle()["submitted_now"] == 1
    assert len(qb.items) == 1


@pytest.mark.parametrize("path", ["file:///entry", "http://localhost/test", "http://127.0.0.1/path"])
def test_every_cdn_link_uses_the_same_validation_as_file_details(tmp_path: Path, path: str) -> None:
    built, *_, client = service()
    with pytest.raises(ValueError):
        built._retrieve_one_file({"name": "movie.mkv", "web_link": path, "id": "one"}, tmp_path)
    assert not client.requests
