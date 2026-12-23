"""Regression tests for the hardsub job and publication boundaries."""
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.catalog.scanning import scan_files
from ab_monitor.hardsub import service as service_module
from ab_monitor.hardsub.ass_merge import OverlayEvent, external_ass_name
from ab_monitor.hardsub.frames import VideoMeta
from ab_monitor.hardsub.publication import mux_probe_command, parse_mux_streams, publish_translation
from ab_monitor.hardsub.service import HardsubError, HardsubService, output_name
from ab_monitor.hardsub.sidecar import overlay_path, read_sidecar
from ab_monitor.jobs import BackgroundJobService
from ab_monitor.jobs.contracts import JobActor
from ab_monitor.jobs.execution import ExecutionCanceled
from ab_monitor.jobs.store import SqliteJobStore
from ab_monitor.repositories.state import StateRepository


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Path]:
    source = tmp_path / "Example S01E07.mp4"
    source.write_bytes(b"original")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    sources = SimpleNamespace(current=source)
    sources.video_payload = lambda _series, episode, index, kind="tv": {
        "file": {"path": str(sources.current), "name": sources.current.name, "index": index},
        "item": {"title": "Example"},
        "episode": episode,
    }
    sources.ensure_media_file_path = lambda target: target.resolve(strict=True)
    sources.video_candidates_for_item = lambda _item, _episode, _kind="tv": [
        {"path": source, "name": source.name}, {"path": sources.current, "name": sources.current.name}]
    runtime = SimpleNamespace(
        jobs=jobs.capabilities(),
        configuration=SimpleNamespace(private_payload=lambda: {"hardsub": {"enabled": True}}),
        playback_sources=sources,
        web_auth=None,
    )
    service = HardsubService(
        runtime, ffmpeg_path=lambda: "ffmpeg", ffprobe_path=lambda: "ffprobe",
        artifacts_dir=lambda: tmp_path / "artifacts", model_dir=lambda: tmp_path / "models",
        fonts_dir=lambda: tmp_path / "fonts",
    )
    monkeypatch.setattr(service_module, "engine_available", lambda: True)
    return service, jobs, source


def _body(file: int = 0) -> dict[str, Any]:
    return {"bangumi_id": 7, "episode": 7, "file": file}


def test_two_owners_cannot_enqueue_same_output(harness: tuple[Any, Any, Path]) -> None:
    service, jobs, _source = harness
    service.submit_payload(JobActor("u1"), _body())
    with pytest.raises(service_module.SubmissionRejected) as error:
        service.submit_payload(JobActor("u2"), _body())
    assert error.value.code == "active_exists"
    assert error.value.job is None
    assert len(jobs.find(lambda job: job["type"] == "hardsub")) == 1


def test_queued_job_uses_original_after_sort_change(
    harness: tuple[Any, Any, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, _jobs, source = harness
    job = service.submit_payload(JobActor("u1"), {**_body(), "mode": "regenerate"})["job"]
    derivative = source.with_name(output_name(source.name))
    derivative.write_bytes(b"translation")
    # Reordering can also happen when a different translation enters the list.
    alternate = derivative.with_name("Alternate S01E07.mkv")
    alternate.write_bytes(b"alternate")
    sources = service._runtime.playback_sources
    sources.current = alternate
    derivative.unlink()
    seen = []

    def stop_after_probe(path: Path) -> None:
        seen.append(path)
        raise HardsubError("audit stop", kind="probe")

    monkeypatch.setattr(service, "_video_meta", stop_after_probe)
    service.run_job(job["id"])
    assert seen == [source]


def test_changed_source_fails_before_probe(harness: tuple[Any, Any, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    service, jobs, source = harness
    job = service.submit_payload(JobActor("u1"), _body())["job"]
    source.write_bytes(b"media replaced while queued")
    monkeypatch.setattr(service, "_video_meta", lambda _path: pytest.fail("changed source was probed"))
    service.run_job(job["id"])
    assert jobs.get(job["id"])["status"] == "failed"


def test_save_commits_terminal_state_and_never_publishes_video(
    harness: tuple[Any, Any, Path],
) -> None:
    """Only the versioned ASS may be published. Keep existing video bytes intact."""
    service, jobs, source = harness
    output = source.with_name(output_name(source.name))
    output.write_bytes(b"existing valid translation")
    published_job = service.submit_payload(JobActor("u1"), {**_body(), "mode": "regenerate"})["job"]
    claim = service._jobs().execution.claim(published_job["id"], "hardsub")
    context = service._jobs().execution.execution_context(published_job["id"], claim.token)
    service._save(published_job["id"], claim.token, {}, source, VideoMeta(160, 90, 24, 2, 48),
                  context, claim.job["payload"], events=[OverlayEvent(0, 1, 10, 10, 30, 10, "画面")])
    assert "画面" in overlay_path(source).read_text()
    assert source.read_bytes() == b"original"
    assert jobs.get(published_job["id"])["status"] == "succeeded"
    # 核心安全性质: 既有翻译视频不被任何 save 侧路径触碰/替换。
    assert output.read_bytes() == b"existing valid translation"


def test_regenerate_from_playing_derivative_uses_original(harness: tuple[Any, Any, Path]) -> None:
    service, jobs, source = harness
    derivative = source.with_name(output_name(source.name))
    derivative.write_bytes(b"translation")
    service._runtime.playback_sources.current = derivative
    assert service.status_payload(JobActor("u1"), 7, 7, 0)["existing_output"]
    submitted = service.submit_payload(JobActor("u1"), {**_body(), "mode": "regenerate"})
    assert jobs.get(submitted["job"]["id"])["payload"]["video"]["path"] == str(source.resolve())
    assert derivative.read_bytes() == b"translation"


def test_chain_checks_current_permission(harness: tuple[Any, Any, Path]) -> None:
    service, jobs, source = harness
    actor = JobActor("u1")
    stored = service._fingerprint(source.resolve())
    auth = SimpleNamespace(
        user_by_id=lambda user_id: {"id": user_id, "username": "User"},
        has_permission=lambda _user, _permission: False,
        is_admin=lambda _user: False,
    )
    service._runtime.web_auth = auth
    assert "无画面翻译权限" in service.chain_after_subtitle(actor, 7, 7, 0, video=stored)
    assert not jobs.find(lambda job: job["type"] == "hardsub")
    auth.has_permission = lambda _user, permission: permission == "subtitle.hardsub_generate"
    assert service.chain_after_subtitle(actor, 7, 7, 0, video=stored) == "画面文字翻译已提交"


def test_legacy_partial_cannot_enter_catalog(tmp_path: Path) -> None:
    legacy = tmp_path / "[aniplayer硬翻]Example S01E07.mkv.part.mkv"
    legacy.write_bytes(b"p" * 2_100_000)
    assert not scan_files(tmp_path, {})["files"]
    assert legacy.exists()


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires FFmpeg and FFprobe")
def test_real_publish_preserves_audio_and_converts_mov_text(
    harness: tuple[Any, Any, Path], monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, jobs, source = harness
    actor = JobActor("u1")
    srt = source.with_suffix(".srt")
    srt.write_text("1\n00:00:00,250 --> 00:00:01,500\nA source caption\n", encoding="utf-8")
    command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]
    subprocess.run([
        *command, "-f", "lavfi", "-i", "testsrc2=s=160x90:r=24:d=2",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-i", str(srt),
        "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
        "-c:v", "libx264", "-c:a", "aac", "-c:s", "mov_text", str(source),
    ], check=True, capture_output=True, timeout=30)
    temp_video = source.with_name("encoded.mp4")
    subprocess.run([*command, "-i", str(source), "-map", "0:v:0", "-c", "copy", str(temp_video)],
                   check=True, capture_output=True, timeout=30)
    def streams(path):
        return parse_mux_streams(subprocess.run(mux_probe_command("ffprobe", path), check=True,
                                                timeout=10, capture_output=True).stdout)

    before = source.read_bytes()
    meta = service._video_meta(source)
    job_id = service.submit_payload(actor, _body())["job"]["id"]
    claim = service._jobs().execution.claim(job_id, "hardsub")
    context = service._jobs().execution.execution_context(job_id, claim.token)
    service._save(job_id, claim.token, {}, source, meta, context, claim.job["payload"],
                  events=[OverlayEvent(.25, 1.5, 12, 20, 50, 15, "画面文字")])
    output = source.with_name(output_name(source.name))
    assert "画面文字" in overlay_path(source).read_text()
    assert source.read_bytes() == before
    assert not output.exists()
    assert streams(source) == {"audio": ("aac",), "subtitle": ("mov_text",), "attachment": ()}

    # Preserve separate coverage of the historical mux helper. It is no longer
    # part of HardsubService._save and must never run when publishing an ASS.
    publish_translation("ffmpeg", temp_video, source, output, meta, checkpoint=lambda: None,
                        probe=service._video_meta, probe_streams=streams, progress=lambda: None,
                        commit=lambda stage: stage.rename(output))
    assert streams(output) == {"audio": ("aac",), "subtitle": ("subrip",), "attachment": ()}
    assert jobs.get(job_id)["status"] == "succeeded"
    assert not list(source.parent.glob(".aniplayer-translation-*.tmp"))


def test_same_stem_sources_use_separate_generated_ass_paths(harness):
    from ab_monitor.playback.subtitle_rules import generated_subtitle_names

    service, jobs, first = harness
    second = first.with_suffix(".mkv")
    second.write_bytes(b"alternate")
    generic = first.with_name(external_ass_name(first.name))
    generic.write_text("original, no reliable owner")
    destinations = set()
    for video in (first, second):
        service._runtime.playback_sources.current = video
        assert not service.status_payload(JobActor("u1"), 7, 7, 0)["existing_output"]
        job_id = service.submit_payload(JobActor("u1"), _body())["job"]["id"]
        claim = service._jobs().execution.claim(job_id, "hardsub")
        context = service._jobs().execution.execution_context(job_id, claim.token)
        service._save(job_id, claim.token, {}, video, VideoMeta(160, 90, 24, 2, 48), context,
                      claim.job["payload"], events=[OverlayEvent(0, 1, 1, 2, 3, 4, video.name)])
        assert jobs.get(job_id)["status"] == "succeeded"
        target = video.with_name(generated_subtitle_names(video, [first, second])[0])
        assert video.name in target.read_text()
        destinations.add(target)
        assert service.status_payload(JobActor("u1"), 7, 7, 0)["existing_output"]
    assert len(destinations) == 2
    assert generic.read_text() == "original, no reliable owner"


def test_versioned_source_replacement_with_preserved_mtime_is_rejected(harness):
    service, _jobs, source = harness
    snapshot = service._fingerprint(source)
    historical = {k: v for k, v in snapshot.items() if k != "version"}
    assert service._bound_source({"video": historical}) == source
    assert service._bound_source({"video": snapshot}) == source
    replacement = source.with_suffix(".new")
    replacement.write_bytes(b"replaced")
    assert source.stat().st_size == replacement.stat().st_size
    os.utime(replacement, ns=(snapshot["mtime_ns"], snapshot["mtime_ns"]))
    replacement.replace(source)
    with pytest.raises(HardsubError, match="原片已变化"):
        service._bound_source({"video": snapshot})


@pytest.mark.parametrize("action", ["cancel", "video", "subtitle", "sibling"])
def test_save_rechecks_job_video_and_subtitle_at_publication(harness, monkeypatch, action):
    from ab_monitor.playback.subtitle_mutations import GuardedSubtitleWrites

    service, jobs, source = harness
    actor = JobActor("u1")
    before = "[Script Info]\n[Events]\nDialogue: 0,0,1,CN,,0,0,0,,原有对白\n"
    target = overlay_path(source)
    target.write_text(before)
    job_id = service.submit_payload(actor, _body())["job"]["id"]
    claim = service._jobs().execution.claim(job_id, "hardsub")
    context = service._jobs().execution.execution_context(job_id, claim.token)
    publish = GuardedSubtitleWrites.publish_new

    def interleave(writer, *args, **kwargs):
        if action == "cancel":
            jobs.job_action({"job_id": job_id, "action": "cancel"}, actor)
        elif action == "video":
            source.write_bytes(b"changed late")
        elif action == "sibling":
            source.with_suffix(".mkv").write_bytes(b"sibling")
        else:
            target.write_text("another writer")
        return publish(writer, *args, **kwargs)

    monkeypatch.setattr(GuardedSubtitleWrites, "publish_new", interleave)
    with pytest.raises(ExecutionCanceled if action == "cancel" else (ValueError, HardsubError)):
        service._save(job_id, claim.token, {}, source, VideoMeta(160, 90, 24, 2, 48), context,
                      claim.job["payload"], events=[OverlayEvent(0, 1, 10, 10, 30, 10, "新翻译")])
    assert target.read_text() == ("another writer" if action == "subtitle" else before)
    assert not list(source.parent.glob(".subtitle-*.stage"))
    assert jobs.get(job_id)["status"] != "succeeded"


def test_sidecar_disallows_symlinks_and_exclusive_create_conflicts(tmp_path):
    path = tmp_path / "subtitle.ass"
    first = read_sidecar(path)
    path.write_text("different owner")
    with pytest.raises(FileExistsError):
        first.publish("new")
    alias = tmp_path / "alias.ass"
    alias.symlink_to(path)
    with pytest.raises(ValueError):
        read_sidecar(alias)
    assert path.read_text() == "different owner"
    assert not list(tmp_path.glob(".subtitle-*.stage"))


def test_special_derivative_resolves_only_same_kind_unique_source(harness):
    service, jobs, source = harness
    derivative = source.with_name(output_name(source.name))
    derivative.write_bytes(b"old video")
    sources = service._runtime.playback_sources
    sources.current = derivative
    requested = []

    def candidates(item, episode, kind="tv"):
        requested.append(kind)
        original = {"path": source, "name": source.name}
        return [original, dict(original)] if kind == "sp" else []

    sources.video_candidates_for_item = candidates
    job = service.submit_payload(JobActor("viewer"), {**_body(), "episode_kind": "sp", "mode": "regenerate"})["job"]
    assert jobs.get(job["id"])["payload"]["video"]["path"] == str(source)
    status = service.status_payload(JobActor("viewer"), 7, 7, 0, "sp")
    assert status["existing_output"] and status["active_job"]["id"] == job["id"]
    assert requested == ["sp", "sp"]


def test_chained_submission_cannot_rebind_on_catalog_read(harness):
    service, jobs, source = harness
    snapshot = service._fingerprint(source)
    sources = service._runtime.playback_sources
    original_video = sources.video_payload

    def replace_media(*args):
        source.write_bytes(b"new upload since AI subtitle job")
        return original_video(*args)

    sources.video_payload = replace_media
    with pytest.raises(service_module.SubmissionRejected) as error:
        service._submit(JobActor("viewer"), _body(), chained=True, expected_source=snapshot)
    assert error.value.code == "source_changed"
    assert not jobs.find(lambda job: job["type"] == "hardsub")
