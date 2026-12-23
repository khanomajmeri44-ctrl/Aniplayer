from __future__ import annotations

import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any, cast

import pytest
from ab_monitor.media_storage import MediaStorageGuard
from ab_monitor.services.seeded_media import SeededMediaOptimizer


class FakeRepository:
    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], dict[str, Any]] = {}

    def set_cache(self, namespace: str, key: str, value: Any, **_kwargs: Any) -> None:
        self.entries[(namespace, key)] = {"ts": 1.0, "value": value}

    def get_cache_entry(self, namespace: str, key: str) -> dict[str, Any] | None:
        return self.entries.get((namespace, key))


class FakeQb:
    def __init__(self) -> None:
        self.deleted = False
        self.paused = False
        self.fail_delete = False
        self.rechecked = False

    def endpoint(self) -> str:
        return "http://qb.example.test"

    def pause(self, _torrent_hash: str) -> None:
        self.paused = True

    def torrents(self) -> list[dict[str, Any]]:
        return [{"hash": "abc", "ratio": 1.3, "upspeed": 0, "state": "pausedUP"}]

    def delete(self, _torrent_hash: str, delete_files: bool = False) -> None:
        assert delete_files is False
        if self.fail_delete:
            raise RuntimeError("qB delete failed")
        self.deleted = True

    def recheck(self, _torrent_hash: str) -> None:
        self.rechecked = True

    def resume(self, _torrent_hash: str) -> None:
        self.paused = False


def optimizer(tmp_path: Path) -> SeededMediaOptimizer:
    repository = FakeRepository()
    capabilities = SimpleNamespace(
        storage=MediaStorageGuard(),
        paths=SimpleNamespace(
            transcode_dir=tmp_path / "transcode",
            downloads_host=tmp_path,
            ffprobe_path="ffprobe",
            ffmpeg_path="ffmpeg",
            host_path=lambda value: Path(value),
        ),
        configuration=SimpleNamespace(
            private_payload=lambda: {
                "services": {
                    "post_seed_transcode_enabled": True,
                    "post_seed_transcode_ratio": 1.2,
                }
            }
        ),
        qb=FakeQb(),
    )
    runtime = SimpleNamespace(seeded_media=capabilities, repository=repository)
    return SeededMediaOptimizer(cast(Any, runtime), Event())


def probe(codec: str = "hevc", pix_fmt: str = "yuv420p10le") -> dict[str, Any]:
    return {
        "format": {"duration": "1440.0"},
        "streams": [
            {"index": 0, "codec_type": "video", "codec_name": codec, "pix_fmt": pix_fmt},
            {"index": 1, "codec_type": "audio", "codec_name": "aac"},
            {"index": 2, "codec_type": "subtitle", "codec_name": "ass"},
            {"index": 3, "codec_type": "attachment", "codec_name": "ttf"},
        ],
    }


def test_default_threshold_and_eligibility(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    assert service.settings() == (True, 1.2)
    assert service._eligible_torrent(
        {"hash": "abc", "ratio": 1.2, "progress": 1.0, "upspeed": 0, "state": "stalledUP"},
        1.2,
    )
    assert not service._eligible_torrent(
        {"hash": "abc", "ratio": 1.19, "progress": 1.0, "upspeed": 0, "state": "stalledUP"},
        1.2,
    )
    assert service._eligible_torrent(
        {"hash": "abc", "ratio": 2.0, "progress": 1.0, "upspeed": 1, "state": "uploading"},
        1.2,
    )
    # qB 正在恢复断点/校验或取元数据时不能动文件, 否则会干扰校验后落盘。
    for state in ("checkingResumeData", "forcedMetaDL", "metaDL", "checkingDL"):
        assert not service._eligible_torrent(
            {"hash": "abc", "ratio": 2.0, "progress": 1.0, "upspeed": 0, "state": state},
            1.2,
        )


def test_only_incompatible_mkv_is_optimized(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    assert service._requires_optimization(tmp_path / "episode.mkv", probe())
    assert not service._requires_optimization(tmp_path / "episode.mkv", probe("h264", "yuv420p"))
    with pytest.raises(ValueError, match="non-MKV"):
        service._requires_optimization(tmp_path / "episode.mp4", probe())


def test_output_validation_requires_all_stream_types(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = optimizer(tmp_path)
    output = tmp_path / "out.mkv"
    output.write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    valid = probe("h264", "yuv420p")
    monkeypatch.setattr(service, "_probe", lambda _path: valid)
    service._validate_output(probe(), output)
    missing_subtitle = {
        **valid,
        "streams": [stream for stream in valid["streams"] if stream["codec_type"] != "subtitle"],
    }
    monkeypatch.setattr(service, "_probe", lambda _path: missing_subtitle)
    with pytest.raises(RuntimeError, match="subtitle"):
        service._validate_output(probe(), output)


def test_qb_delete_failure_restores_original(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    source.write_text("original", encoding="utf-8")
    temporary.write_text("optimized", encoding="utf-8")
    service.capabilities.qb.fail_delete = True
    with pytest.raises(RuntimeError, match="qB delete failed"):
        service._install("abc", [(source, temporary)])
    assert source.read_text(encoding="utf-8") == "original"
    assert not temporary.exists()
    assert not list(tmp_path.glob("*.abopt-backup-*"))
    assert service.capabilities.qb.paused is False
    assert not list((tmp_path / ".abopt-journals").glob("*.json"))


def test_recovery_restores_original_after_crash_between_renames(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    backup = tmp_path / ".episode.mkv.abopt-backup-deadbeef"
    source.write_text("original", encoding="utf-8")
    temporary.write_text("optimized", encoding="utf-8")
    os.replace(source, backup)
    journal = service._journal_dir / "abc.json"
    service._write_journal(
        journal,
        {
            "version": 1,
            "phase": "prepared",
            "torrent_hash": "abc",
            "entries": [
                {
                    "source": str(source), "temporary": str(temporary), "backup": str(backup),
                    "source_identity": list(service._file_identity(backup)),
                    "temporary_identity": list(service._file_identity(temporary)),
                }
            ],
        },
    )
    assert service.recover_interrupted_installs() == 1
    assert source.read_text(encoding="utf-8") == "original"
    assert not temporary.exists()
    assert not backup.exists()
    assert not journal.exists()
    assert service.capabilities.qb.rechecked is False
    assert service.capabilities.qb.paused is False


def test_recovery_restores_original_after_optimized_file_was_installed(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    backup = tmp_path / ".episode.mkv.abopt-backup-deadbeef"
    source.write_text("optimized", encoding="utf-8")
    backup.write_text("original", encoding="utf-8")
    journal = service._journal_dir / "abc.json"
    service._write_journal(
        journal,
        {
            "version": 1,
            "phase": "prepared",
            "torrent_hash": "abc",
            "entries": [
                {
                    "source": str(source), "temporary": str(temporary), "backup": str(backup),
                    "source_identity": list(service._file_identity(backup)),
                    "temporary_identity": list(service._file_identity(source)),
                }
            ],
        },
    )
    assert service.recover_interrupted_installs() == 1
    assert source.read_text(encoding="utf-8") == "original"
    assert not backup.exists()


def test_committed_recovery_keeps_optimized_file_and_removes_backup(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    backup = tmp_path / ".episode.mkv.abopt-backup-deadbeef"
    source.write_text("optimized", encoding="utf-8")
    backup.write_text("original", encoding="utf-8")
    journal = service._journal_dir / "abc.json"
    service._write_journal(
        journal,
        {
            "version": 1,
            "phase": "committed",
            "torrent_hash": "abc",
            "entries": [
                {
                    "source": str(source), "temporary": str(temporary), "backup": str(backup),
                    "source_identity": list(service._file_identity(backup)),
                    "temporary_identity": list(service._file_identity(source)),
                }
            ],
        },
    )
    assert service.recover_interrupted_installs() == 0
    assert source.read_text(encoding="utf-8") == "optimized"
    assert not backup.exists()


def test_recovery_never_overwrites_a_manually_replaced_source(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    backup = tmp_path / ".episode.mkv.abopt-backup-deadbeef"
    source.write_text("optimized", encoding="utf-8")
    temporary_identity = service._file_identity(source)
    source.write_text("manual replacement with another size", encoding="utf-8")
    backup.write_text("original", encoding="utf-8")
    journal = service._journal_dir / "abc.json"
    service._write_journal(
        journal,
        {
            "version": 1,
            "phase": "prepared",
            "torrent_hash": "abc",
            "entries": [
                {
                    "source": str(source),
                    "temporary": str(temporary),
                    "backup": str(backup),
                    "temporary_identity": list(temporary_identity),
                }
            ],
        },
    )
    assert service.recover_interrupted_installs() == 0
    assert source.read_text(encoding="utf-8") == "manual replacement with another size"
    assert backup.read_text(encoding="utf-8") == "original"
    assert journal.exists()


def test_install_refuses_to_overwrite_source_changed_during_transcode(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    source.write_text("original", encoding="utf-8")
    identity = service._file_identity(source)
    temporary.write_text("optimized", encoding="utf-8")
    source.write_text("manually replaced", encoding="utf-8")
    with pytest.raises(RuntimeError, match="source changed"):
        service._install("abc", [(source, temporary)], {source: identity})
    assert source.read_text(encoding="utf-8") == "manually replaced"
    assert temporary.read_text(encoding="utf-8") == "optimized"
    assert service.capabilities.qb.deleted is False


def test_multifile_rollback_never_deletes_not_yet_processed_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = optimizer(tmp_path)
    first = tmp_path / "first.mkv"
    second = tmp_path / "second.mkv"
    first_temp = tmp_path / ".first.abopt.mkv"
    second_temp = tmp_path / ".second.abopt.mkv"
    first.write_text("first-original", encoding="utf-8")
    second.write_text("second-original", encoding="utf-8")
    first_temp.write_text("first-optimized", encoding="utf-8")
    second_temp.write_text("second-optimized", encoding="utf-8")
    from ab_monitor.services import seeded_media

    original_rename = seeded_media.rename_exclusive

    def fail_during_first_install(source: Path, target: Path, *, allow_link: bool = False) -> None:
        if source == first_temp and target == first:
            raise OSError("injected replacement failure")
        original_rename(source, target, allow_link=allow_link)

    monkeypatch.setattr(seeded_media, "rename_exclusive", fail_during_first_install)
    with pytest.raises(OSError, match="injected"):
        service._install("abc", [(first, first_temp), (second, second_temp)])
    assert first.read_text(encoding="utf-8") == "first-original"
    assert second.read_text(encoding="utf-8") == "second-original"


def test_unselected_qb_files_are_not_touched(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    selected = tmp_path / "selected.mkv"
    ignored = tmp_path / "ignored.mkv"
    selected.write_text("selected", encoding="utf-8")
    ignored.write_text("partial", encoding="utf-8")
    service.capabilities.paths.host_path = lambda value: Path(value)
    service.capabilities.qb.torrent_files = lambda _hash: [
        {"name": selected.name, "priority": 1, "progress": 1.0},
        {"name": ignored.name, "priority": 0, "progress": 0.2},
    ]
    paths = service._torrent_video_paths(
        {"hash": "abc", "save_path": str(tmp_path), "content_path": str(tmp_path)}
    )
    assert paths == [selected]


def test_pause_confirmation_failure_resumes_qb(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    torrent = {
        "hash": "abc", "ratio": 1.3, "upspeed": 1, "state": "uploading", "added_on": 7,
        "content_path": str(tmp_path / "episode.mkv"),
    }
    service.capabilities.qb.torrents = lambda: [{
        **torrent, "state": "pausedUP" if service.capabilities.qb.paused else "uploading",
    }]
    service.stop_event.set()
    with pytest.raises(InterruptedError):
        service._pause_and_confirm(torrent, 1.2, [tmp_path / "episode.mkv"])
    assert service.capabilities.qb.paused is False


def test_active_playback_defers_background_work(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    status = tmp_path / "transcode" / "active" / "status.json"
    status.parent.mkdir(parents=True)
    status.write_text(json.dumps({"status": "running", "pid": os.getpid()}), encoding="utf-8")
    result = service.run_once()
    assert result["status"] == "deferred"


def test_permanent_results_are_skipped_but_failures_retry_after_cooldown(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    repository = service.repository
    repository.entries[(service.namespace, "done")] = {
        "ts": 0,
        "value": {"status": "not_needed"},
    }
    repository.entries[(service.namespace, "unsupported")] = {
        "ts": 0,
        "value": {"status": "skipped"},
    }
    repository.entries[(service.namespace, "failed")] = {
        "ts": 0,
        "value": {"status": "failed"},
    }
    assert service._should_skip("done")
    assert service._should_skip("unsupported")
    assert not service._should_skip("failed")


def test_unreadable_recovery_journal_blocks_new_optimization(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    journal = service._journal_dir / "broken.json"
    journal.parent.mkdir(parents=True)
    journal.write_text("{not-json", encoding="utf-8")
    result = service.run_once()
    assert result["status"] == "blocked"
    assert result["journals"] == 1


def test_unresolved_upload_journal_blocks_new_optimization(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    journal = tmp_path / ".ab-upload-journals" / "pending.json"
    journal.parent.mkdir(parents=True)
    journal.write_text("{}", encoding="utf-8")

    result = service.run_once()

    assert result["status"] == "blocked"
    assert "upload" in result["reason"]
    assert service.capabilities.qb.deleted is False


@pytest.mark.parametrize("shared", ["never", "before", "during"])
def test_post_seed_transcode_checks_files_used_by_another_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shared: str,
) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"original")
    task = {
        "hash": "abc", "ratio": 1.3, "progress": 1.0, "upspeed": 0, "state": "pausedUP",
        "save_path": str(tmp_path), "content_path": str(source),
    }
    other_task = {**task, "hash": "def"}
    inventory = [task, other_task] if shared == "before" else [task]
    service.capabilities.qb.torrents = lambda: [dict(row) for row in inventory]
    service.capabilities.qb.torrent_files = lambda _hash: [
        {"name": source.name, "priority": 1, "progress": 1.0},
    ]
    monkeypatch.setattr(service, "_probe", lambda _source: probe())
    monkeypatch.setattr(service, "_validate_output", lambda _probe, _temporary: None)
    monkeypatch.setattr("ab_monitor.services.seeded_media.shutil.disk_usage", lambda _path: SimpleNamespace(free=1024**3))

    def transcode(_source, temporary, _lease):
        temporary.write(b"optimized")
        if shared == "during":
            inventory.append(other_task)

    monkeypatch.setattr(service, "_transcode", transcode)
    result = service.run_once()
    if shared == "never":
        assert result["status"] == "completed"
        assert source.read_bytes() == b"optimized"
        assert service.capabilities.qb.deleted is True
        return
    assert result["status"] != "completed"
    assert source.read_bytes() == b"original"
    assert service.capabilities.qb.deleted is False
    assert service.capabilities.qb.paused is False
    assert not list(tmp_path.glob("*.abopt-*.mkv"))


def test_optimizer_rollback_preserves_concurrent_manual_replacement(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    source.write_bytes(b"original")
    temporary.write_bytes(b"optimized")

    def fail_after_external_replace(torrent_hash: str, delete_files: bool = False) -> None:
        other = tmp_path / "manual.tmp"
        other.write_bytes(b"manual replacement")
        other.replace(source)
        raise RuntimeError("qB delete failed")

    service.capabilities.qb.delete = fail_after_external_replace
    with pytest.raises(RuntimeError, match="qB delete failed"):
        service._install("abc", [(source, temporary)])
    assert source.read_bytes() == b"manual replacement"
    assert next(tmp_path.glob(".*.abopt-backup-*")).read_bytes() == b"original"
    assert list(service._journal_dir.glob("*.json"))


@pytest.mark.parametrize("verified", [False, True])
def test_committed_recovery_retains_backup_when_ownership_cannot_be_proved(tmp_path: Path, verified: bool) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    backup = tmp_path / ".episode.mkv.abopt-backup-deadbeef"
    temporary.write_bytes(b"optimized")
    backup.write_bytes(b"original")
    source.write_bytes(b"manual")
    journal = service._journal_dir / "abc.json"
    entry = {"source": str(source), "temporary": str(temporary), "backup": str(backup)}
    if verified:
        entry.update(
            source_identity=list(service._file_identity(backup)),
            temporary_identity=list(service._file_identity(temporary)),
        )
    service._write_journal(journal, {"version": 1, "phase": "committed", "entries": [entry]})

    assert service.recover_interrupted_installs() == 0
    assert journal.exists()
    assert source.read_bytes() == b"manual"
    assert backup.read_bytes() == b"original"
    assert temporary.read_bytes() == b"optimized"


def test_recovery_accepts_legacy_stage_identity_recorded_before_metadata_copy(tmp_path: Path) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    backup = tmp_path / ".episode.mkv.abopt-backup-deadbeef"
    backup.write_bytes(b"original")
    temporary.write_bytes(b"optimized")
    os.utime(temporary, ns=(1_000_000_000, 1_000_000_000))
    stage_identity = service._file_identity(temporary)
    temporary.rename(source)
    os.utime(source, ns=(backup.stat().st_atime_ns, backup.stat().st_mtime_ns))
    journal = service._journal_dir / "abc.json"
    service._write_journal(journal, {"version": 1, "phase": "prepared", "entries": [{
        "source": str(source), "temporary": str(temporary), "backup": str(backup),
        "source_identity": list(service._file_identity(backup)),
        "temporary_identity": list(stage_identity),
    }]})

    assert service.recover_interrupted_installs() == 1
    assert source.read_bytes() == b"original"
    assert not backup.exists() and not temporary.exists() and not journal.exists()


@pytest.mark.parametrize("state", ["uploading", "pausedUP"])
def test_optimizer_install_preflight_failure_restores_only_its_own_pause(tmp_path, monkeypatch, state):
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"original")
    torrent = {
        "hash": "abc", "ratio": 1.3, "progress": 1.0, "upspeed": 0, "state": state,
        "save_path": str(tmp_path), "content_path": str(source), "added_on": 7,
    }
    calls = []

    def qb_pause(digest):
        calls.append(("pause", digest))
        torrent["state"] = "pausedUP"

    def qb_resume(digest):
        calls.append(("resume", digest))
        torrent["state"] = "uploading"

    service.capabilities.qb.pause = qb_pause
    service.capabilities.qb.resume = qb_resume
    service.capabilities.qb.torrents = lambda: [dict(torrent)]
    service.capabilities.qb.torrent_files = lambda _: [{"name": source.name, "priority": 1, "progress": 1.0}]
    monkeypatch.setattr(service, "_probe", lambda _: probe())
    monkeypatch.setattr(service, "_transcode", lambda _, out, _lease: out.write(b"optimized"))
    monkeypatch.setattr(service, "_validate_output", lambda *_: None)
    monkeypatch.setattr("ab_monitor.services.seeded_media.shutil.disk_usage", lambda _: SimpleNamespace(free=1024**3))

    def fail_preflight(*_args, **_kwargs):
        raise RuntimeError("install preflight failed")

    monkeypatch.setattr(service, "_install", fail_preflight)
    with pytest.raises(RuntimeError, match="install preflight"):
        service.optimize_torrent(dict(torrent), 1.2)
    assert source.read_bytes() == b"original"
    assert calls == ([("pause", "abc"), ("resume", "abc")] if state == "uploading" else [])
    assert torrent["state"] == state


def test_optimizer_install_preserves_a_same_hash_task_replaced_during_file_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ab_monitor.services import seeded_media

    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    source.write_bytes(b"original")
    temporary.write_bytes(b"optimized")
    current = {
        "hash": "abc", "added_on": 7, "state": "pausedUP",
        "save_path": str(tmp_path), "content_path": str(source),
    }
    expected = dict(current)
    service.capabilities.qb.torrents = lambda: [dict(current)]
    service.capabilities.qb.paused = True
    original_rename = seeded_media.rename_exclusive

    def replace_task(stage: Path, target: Path, *, allow_link: bool = False) -> None:
        original_rename(stage, target, allow_link=allow_link)
        if stage == temporary and target == source:
            current["added_on"] = 8

    monkeypatch.setattr(seeded_media, "rename_exclusive", replace_task)
    with pytest.raises(ValueError, match="qB task changed"):
        service._install("abc", [(source, temporary)], pause_owner=expected, expected_task=expected)
    assert source.read_bytes() == b"original"
    assert service.capabilities.qb.paused and not service.capabilities.qb.deleted
    assert not service.capabilities.qb.rechecked


@pytest.mark.parametrize("same_generation", [True, False])
def test_optimizer_recovery_releases_only_the_recorded_pause(tmp_path: Path, same_generation: bool) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt.mkv"
    backup = tmp_path / ".episode.mkv.abopt-backup-deadbeef"
    temporary.write_bytes(b"optimized")
    backup.write_bytes(b"original")
    task = {
        "hash": "abc", "added_on": 7, "state": "pausedUP",
        "save_path": str(tmp_path), "content_path": str(source),
    }
    service.capabilities.qb.torrents = lambda: [{**task, "added_on": 7 if same_generation else 8}]
    service.capabilities.qb.paused = True
    journal = service._journal_dir / "abc.json"
    service._write_journal(journal, {
        "version": 1, "phase": "prepared", "torrent_hash": "abc", "pause_owner": task,
        "entries": [{
            "source": str(source), "temporary": str(temporary), "backup": str(backup),
            "source_identity": list(service._file_identity(backup)),
            "temporary_identity": list(service._file_identity(temporary)),
        }],
    })

    assert service.recover_interrupted_installs() == 1
    assert source.read_bytes() == b"original"
    assert service.capabilities.qb.paused is not same_generation
    assert service.capabilities.qb.rechecked is same_generation
    assert not journal.exists()


@pytest.mark.parametrize("interrupted_at", ["before_request", "after_request", "after_acknowledgement"])
def test_optimizer_recovers_durable_pause_record(tmp_path: Path, interrupted_at: str) -> None:
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"original")
    task = {
        "hash": "abc", "added_on": 7, "ratio": 1.5, "upspeed": 0,
        "save_path": str(tmp_path), "content_path": str(source),
    }
    journal = service._journal_path("abc")
    qb = service.capabilities.qb

    def list_tasks():
        if interrupted_at == "after_acknowledgement" and qb.paused:
            raise KeyboardInterrupt
        return [{**task, "state": "pausedUP" if qb.paused else "uploading"}]

    def pause(_digest):
        assert json.loads(journal.read_text())["phase"] == "pause_requested"
        if interrupted_at == "before_request":
            raise KeyboardInterrupt
        qb.paused = True
        if interrupted_at == "after_request":
            raise KeyboardInterrupt

    qb.torrents = list_tasks
    qb.pause = pause
    with pytest.raises(KeyboardInterrupt):
        service._pause_and_confirm(task, 1.2, [source])

    assert json.loads(journal.read_text())["phase"] == (
        "pause_acknowledged" if interrupted_at == "after_acknowledgement" else "pause_requested"
    )
    qb.torrents = lambda: [{**task, "state": "pausedUP" if qb.paused else "uploading"}]
    service.recover_interrupted_installs()

    assert source.read_bytes() == b"original"
    assert qb.paused is (interrupted_at == "after_request")
    assert journal.exists() is (interrupted_at == "after_request")
    if journal.exists():
        assert service.run_once()["status"] == "blocked"
        qb.torrents = lambda: [{**task, "added_on": 8, "state": "pausedUP"}]
        service.recover_interrupted_installs()
        assert not journal.exists()
        assert qb.paused


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, TimeoutError])
@pytest.mark.parametrize("inventory_after", ["missing", "still_present", "replaced", "shared", "unavailable", "endpoint_changed"])
def test_optimizer_recovers_uncertain_qb_removal(tmp_path, interruption, inventory_after):
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt-test.mkv"
    source.write_bytes(b"original")
    temporary.write_bytes(b"optimized")
    task = {
        "hash": "abc", "added_on": 7, "state": "pausedUP",
        "save_path": str(tmp_path), "content_path": str(source),
    }
    qb = service.capabilities.qb
    qb.torrents = lambda: [task]
    journal = service._journal_path("abc")

    def delete(_digest, *, delete_files):
        assert not delete_files
        qb.torrents = list_after
        if inventory_after == "endpoint_changed":
            qb.endpoint = lambda: "http://another-qb.example.test"
        raise interruption("qB confirmation did not reach the worker")

    def list_after():
        if inventory_after == "unavailable":
            raise ConnectionError("qB unavailable")
        return {
            "missing": [],
            "endpoint_changed": [],
            "still_present": [task],
            "replaced": [{**task, "added_on": 8}],
            "shared": [{**task, "hash": "def"}],
        }[inventory_after]

    qb.delete = delete
    with pytest.raises(interruption):
        service._install("abc", [(source, temporary)], expected_task=task)
    assert json.loads(journal.read_text())["phase"] == "delete_requested"

    service.recover_interrupted_installs()

    assert source.read_bytes() == b"optimized"
    assert journal.exists() is (inventory_after != "missing")
    assert bool(list(tmp_path.glob(".*.abopt-backup-*"))) is (inventory_after != "missing")
    assert not qb.rechecked


def test_failed_transcode_reclaims_partial_output(tmp_path, monkeypatch):
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"original")
    task = {"hash": "abc", "content_path": str(source)}
    monkeypatch.setattr(service, "_torrent_video_paths", lambda _: [source])
    monkeypatch.setattr(service, "_probe", lambda _: probe())
    monkeypatch.setattr("ab_monitor.services.seeded_media.shutil.disk_usage", lambda _: SimpleNamespace(free=1024**3))

    def fail_after_writing(_source, output, *_args):
        if isinstance(output, Path):
            output.write_bytes(b"partial")
        else:
            output.write(b"partial")
        raise RuntimeError("encoding failed")

    monkeypatch.setattr(service, "_transcode", fail_after_writing)
    with pytest.raises(RuntimeError, match="encoding failed"):
        service.optimize_torrent(task, 1.2)

    assert source.read_bytes() == b"original"
    assert list(tmp_path.glob(".*.abopt-*")) == []


@pytest.mark.skipif(os.name != "posix", reason="requires inherited flock")
def test_stage_recovery_waits_for_encoder_that_outlives_worker(tmp_path):
    import subprocess
    import sys

    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"original")
    with service._allocate_stage("abc", source) as (stage, record, output, lease):
        output.write(b"partial")
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            pass_fds=(lease,),
        )
    try:
        assert service.run_once()["status"] == "deferred"
        assert stage.read_bytes() == b"partial"
        assert record.exists()
    finally:
        child.communicate(timeout=5)
    service._recover_stages()
    assert not stage.exists()
    assert not record.exists()
    assert not record.with_suffix(".lease").exists()
    assert source.read_bytes() == b"original"


@pytest.mark.parametrize("blocked_by", ["installation", "different_inode"])
def test_stage_recovery_retains_output_when_ownership_is_unresolved(tmp_path, blocked_by):
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    source.write_bytes(b"original")
    with service._allocate_stage("abc", source) as (stage, record, output, _lease):
        output.write(b"partial")
        if blocked_by == "different_inode":
            stage.rename(stage.with_suffix(".old"))
            stage.write_bytes(b"external replacement")
    if blocked_by == "installation":
        service._write_journal(service._journal_path("abc"), {"phase": "prepared"})
    service._recover_stages()
    assert stage.read_bytes() == (b"partial" if blocked_by == "installation" else b"external replacement")
    assert record.exists()


def test_real_ffmpeg_staged_matroska_preserves_duration_and_seeks(tmp_path):
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        pytest.skip("requires ffmpeg")
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=128x96:rate=12",
         "-t", "3", "-c:v", "libx264", "-g", "12", str(source)],
        check=True,
        timeout=10,
    )
    with service._allocate_stage("abc", source) as (stage, _record, output, lease):
        service._transcode(source, output, lease)
        seek = subprocess.run(
            ["ffmpeg", "-hide_banner", "-ss", "2", "-i", str(stage),
             "-frames:v", "1", "-f", "framemd5", "-"],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert "Duration: 00:00:03.00" in seek.stderr
        assert "Video: h264" in seek.stderr
        assert any(line.startswith("0,") for line in seek.stdout.splitlines())
    service._recover_stages()
    assert not stage.exists()
    assert source.is_file()


@pytest.mark.parametrize("cache_failure", [False, True])
def test_committed_optimizer_carries_verified_upload_binding_to_new_file(tmp_path, monkeypatch, cache_failure):
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt-stage.mkv"
    source.write_bytes(b"original")
    temporary.write_bytes(b"larger optimized")
    original_identity = list(service._file_identity(source))
    records = {
        str(source): {
            "size": len(b"original"), "torrent_hash": "fixture",
            "binding": {"subscription_id": 7, "episode": 1.5, "episode_kind": "sp", "identity": original_identity},
        },
        "unrelated": {"binding": {"subscription_id": 9}},
    }
    service.repository.set_cache("manual_uploads", "files", records)

    def update(section, key, mutate):
        entry = service.repository.get_cache_entry(section, key)
        assert entry is not None
        value = mutate(entry["value"])
        service.repository.set_cache(section, key, value)
        return value

    def fail_update(*_args, **_kwargs):
        raise OSError("cache write interrupted")

    service.capabilities.upload_records = SimpleNamespace(update=fail_update if cache_failure else update)
    if cache_failure:
        with pytest.raises(OSError, match="cache write interrupted"):
            service._install("abc", [(source, temporary)])
        journal = service._journal_path("abc")
        assert json.loads(journal.read_text())["phase"] == "committed"
        assert list(tmp_path.glob(".*.abopt-backup-*"))
        monkeypatch.setattr(service.capabilities.upload_records, "update", update)
        service.recover_interrupted_installs()
        assert not journal.exists()
    else:
        service._install("abc", [(source, temporary)])

    entry = service.repository.get_cache_entry("manual_uploads", "files")
    assert entry is not None
    bound = entry["value"][str(source)]
    assert bound["binding"]["identity"] == list(service._file_identity(source))
    assert (bound["binding"]["subscription_id"], bound["binding"]["episode"], bound["binding"]["episode_kind"]) == (7, 1.5, "sp")
    assert bound["size"] == source.stat().st_size
    assert entry["value"]["unrelated"] == records["unrelated"]
    assert not list(tmp_path.glob(".*.abopt-backup-*"))


def test_optimizer_binding_transfer_preserves_a_newer_record(tmp_path):
    service = optimizer(tmp_path)
    source = tmp_path / "episode.mkv"
    temporary = tmp_path / ".episode.abopt-stage.mkv"
    source.write_bytes(b"original")
    temporary.write_bytes(b"optimized")
    previous = service._file_identity(source)
    service.repository.set_cache("manual_uploads", "files", {
        str(source): {"binding": {"subscription_id": 7, "identity": list(previous)}},
    })
    newer = {"binding": {"subscription_id": 8, "identity": [1, 2, 3, 4]}, "size": 3}

    def update(section, key, mutate):
        value = mutate({str(source): newer, "another-upload": {"size": 10}})
        service.repository.set_cache(section, key, value)
        return value

    service.capabilities.upload_records = SimpleNamespace(update=update)
    service._install("abc", [(source, temporary)])

    entry = service.repository.get_cache_entry("manual_uploads", "files")
    assert entry is not None
    assert entry["value"] == {str(source): newer, "another-upload": {"size": 10}}
    assert source.read_bytes() == b"optimized"
