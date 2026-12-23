from __future__ import annotations

import sys
from pathlib import Path

import pytest
from runtime_test_support import graph_for


def test_independent_lifecycle_capacity_queue_retains_source_and_contract(tmp_path):
    from ab_monitor.playback.transcode_store import TranscodeSessionStore
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    source = tmp_path / "Demo.mkv"
    source.write_bytes(b"controlled source preserved")
    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache",
        static_dir=tmp_path / "static",
        ffmpeg_path=sys.executable,
        transcode_max_active=1,
    )
    inputs = TranscodeInputs(
        video=lambda *args: {"file": {"path": source, "name": source.name, "size": source.stat().st_size}},
        metadata=lambda path: {"height": 1080, "width": 1920},
        duration=lambda path: 1200,
        resolve_subtitle=lambda *args: ("file", tmp_path / "subtitle.ass", "ass"),
        subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path / "fonts",
    )
    sessions = TranscodeSessionStore(directory=lambda: settings.transcode_dir)
    sessions.active_keys = lambda: {"busy"}
    service = TranscodeService(configuration=lambda: settings, inputs=inputs, sessions=sessions)
    result = service.start_transcode_payload({"bangumi_id": 7, "episode": 1, "file": 0})
    assert result["ok"] and result["status"] == "queued" and not result["ready"]
    assert result["active_count"] == result["max_active"] == 1
    assert "自动等待" in result["queue_reason"]
    assert result["source"]["duration"] == 1200 and result["source"]["start_time"] == 0
    assert source.read_bytes() == b"controlled source preserved"


@pytest.mark.skipif(sys.platform not in {"linux", "darwin"}, reason="Native descriptor paths are platform-specific")
@pytest.mark.parametrize("subtitle_kind", ["embedded", "srt", "ass"])
def test_real_ffmpeg_keeps_video_and_subtitle_pinned_across_directory_swap(tmp_path, monkeypatch, subtitle_kind):
    import shutil
    import subprocess
    import time

    from ab_monitor.playback.files import media_file_version
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    executable = shutil.which("ffmpeg")
    assert executable
    current = tmp_path / "active"
    alternate = tmp_path / "alternate"
    parked = tmp_path / "parked"
    current.mkdir()
    alternate.mkdir()
    source = current / "episode.mkv"
    subtitle = current / "episode.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:06,000\nPinned subtitle\n", encoding="utf-8")
    if subtitle_kind == "ass":
        converted = subtitle.with_suffix(".ass")
        subprocess.run([executable, "-v", "error", "-i", str(subtitle), str(converted)],
                       check=True, capture_output=True, timeout=15)
        subtitle = converted
    for color, path in (("red", source), ("blue", alternate / source.name)):
        args = (["-i", str(subtitle), "-map", "0:v:0", "-map", "1:s:0", "-c:s", "srt"]
                if color == "red" and subtitle_kind == "embedded" else [])
        subprocess.run([
            executable, "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=320x180:d=6",
            *args, "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", str(path),
        ], check=True, capture_output=True, timeout=15)
    original_version = media_file_version(source.stat())
    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static",
        ffmpeg_path=executable, transcode_preset="ultrafast", transcode_segment_seconds=2,
    )
    inputs = TranscodeInputs(
        video=lambda *args: {"file": {
            "path": source, "name": source.name, "size": original_version[2], "_stream_version": original_version,
        }},
        metadata=lambda path: {"width": 320, "height": 180},
        duration=lambda path: 6,
        resolve_subtitle=lambda *args: (("stream", 1, "subrip") if subtitle_kind == "embedded"
                                        else ("file", subtitle, subtitle_kind)),
        subtitle_streams=lambda path: [{"stream_index": 1, "codec": "subrip"}],
        font_bundle=lambda path: tmp_path / "fonts",
    )
    service = TranscodeService(configuration=lambda: settings, inputs=inputs)
    native_popen = subprocess.Popen
    launched = []

    def replace_directory_at_spawn(args, **kwargs):
        if "-hls_segment_filename" not in args:
            return native_popen(args, **kwargs)
        launched.append(tuple(args))
        current.rename(parked)
        alternate.rename(current)
        try:
            child = native_popen(args, **kwargs)
            # Hold the replacement in place until FFmpeg has opened its video
            # and subtitle inputs and finished writing the requested segment.
            output = Path(args[-1])
            deadline = time.monotonic() + 2.5
            while not output.is_file() and time.monotonic() < deadline:
                time.sleep(0.02)
            return child
        finally:
            current.rename(alternate)
            parked.rename(current)

    monkeypatch.setattr(subprocess, "Popen", replace_directory_at_spawn)
    try:
        started = service.start_transcode_payload({
            "bangumi_id": 1, "episode": 1, "profile_id": "p360", "start_time": 2, "subtitle_id": subtitle_kind,
        })
        assert len(launched) == 1
        assert media_file_version(source.stat()) == original_version
        assert started["ready"], (started, (settings.transcode_dir / started["key"] / "ffmpeg.log").read_text())
        output_segment = settings.transcode_dir / started["key"] / "seg_00000.ts"
        pixels = subprocess.run([
            executable, "-v", "error", "-i", str(output_segment),
            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ], check=True, capture_output=True, timeout=15).stdout
        assert len(pixels) == 320 * 180 * 3
        assert pixels[0] > 210 and max(pixels[1:3]) < 30
        assert any(min(pixels[i:i + 3]) > 180 for i in range(320 * 120 * 3, len(pixels), 3))
    finally:
        service.close()


@pytest.mark.parametrize("use_versioned_id", [False, True])
def test_sidecar_rewrite_preserves_old_key_only_for_the_same_file_version(tmp_path, use_versioned_id):
    import os

    from ab_monitor.playback.files import media_file_version
    from ab_monitor.playback.subtitle_mutations import subtitle_version_id
    from ab_monitor.playback.subtitle_rules import subtitle_resolved_path_id
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    source = tmp_path / "Demo.mkv"
    source.write_bytes(b"video")
    subtitle = source.with_suffix(".srt")
    subtitle.write_bytes(b"original")
    original = subtitle.stat()
    identifier = (subtitle_version_id(subtitle, media_file_version(original))
                  if use_versioned_id else subtitle_resolved_path_id(subtitle))
    config = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static",
        ffmpeg_path=sys.executable, transcode_max_active=0,
    )
    inputs = TranscodeInputs(
        video=lambda *args: {"file": {"path": source, "size": 5, "name": source.name,
                                     "_stream_version": media_file_version(source.stat())}},
        metadata=lambda path: {"height": 720},
        duration=lambda path: 100,
        resolve_subtitle=lambda *args: ("file", subtitle, "srt"),
        subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path / "fonts",
    )
    service = TranscodeService(configuration=lambda: config, inputs=inputs)
    request = {"bangumi_id": 1, "episode": 1, "subtitle_id": identifier}
    prior = service.start_transcode_payload(request)
    subtitle.write_bytes(b"replaced")
    os.utime(subtitle, ns=(original.st_atime_ns, original.st_mtime_ns))
    if use_versioned_id:
        with pytest.raises(ValueError, match=r"字幕.*变化"):
            service.start_transcode_payload(request)
        request["subtitle_id"] = subtitle_version_id(subtitle, media_file_version(subtitle.stat()))
    later = service.start_transcode_payload(request)
    assert prior["status"] == later["status"] == "queued"
    assert prior["key"] != later["key"]


def test_parallel_dynamic_ass_styles_share_only_an_identical_prepared_version(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from ab_monitor.aisubs.subtitle_output import build_bilingual_ass
    from ab_monitor.playback.subtitle_rules import subtitle_resolved_path_id
    from ab_monitor.playback.transcode_cache import GuardedTranscodeLifecycleCache
    from ab_monitor.playback.transcode_sidecars import prepare_transcode_sidecar

    subtitle = tmp_path / "episode.ai.ass"
    text = build_bilingual_ass(
        [{"id": "1", "start": 1.0, "end": 3.0, "text": "original", "role": ""}],
        {"1": "translated"}, title="episode", style_prefs=None,
    )
    subtitle.write_text(text, encoding="utf-8")
    cache = GuardedTranscodeLifecycleCache(directory=lambda: tmp_path / "cache", static_dir=lambda: tmp_path)
    identifier = subtitle_resolved_path_id(subtitle)

    def prepare(color):
        return prepare_transcode_sidecar(cache, subtitle, identifier, {"text_color": color})

    with ThreadPoolExecutor(max_workers=3) as pool:
        first, second, other = pool.map(prepare, ["#FFE89E", "#FFE89E", "#FFFFFF"])
    assert first == second and first != other
    assert first[0][0] == other[0][0]
    assert first[0][-1].path != other[0][-1].path
    assert "&H009EE8FF" in first[0][-1].path.read_text(encoding="utf-8")
    assert "&H00FFFFFF" in other[0][-1].path.read_text(encoding="utf-8")
    assert subtitle.read_text(encoding="utf-8") == text
    assert not list((tmp_path / "cache" / "_styled_subs").glob("*.tmp"))


def test_burn_links_bind_the_in_folder_target_and_reject_replaced_target(tmp_path):
    from ab_monitor.playback.subtitle_mutations import subtitle_file_version, subtitle_version_id
    from ab_monitor.playback.subtitle_rules import subtitle_resolved_path_id
    from ab_monitor.playback.transcode_cache import GuardedTranscodeLifecycleCache
    from ab_monitor.playback.transcode_input import TranscodeInputChanged
    from ab_monitor.playback.transcode_sidecars import prepare_transcode_sidecar

    directory = tmp_path / "episode"
    directory.mkdir()
    alias = directory / "episode.chs.ass"
    target = directory / "subtitles.ass"
    target.write_text("old subtitles", encoding="utf-8")
    alias.symlink_to(target.name)
    cache = GuardedTranscodeLifecycleCache(directory=lambda: tmp_path / "cache", static_dir=lambda: tmp_path)
    entry_version = subtitle_file_version(alias.lstat())
    target_version = subtitle_file_version(target.stat())
    version_id = subtitle_version_id(alias, entry_version, target_version=target_version)
    for requested_id in (version_id, subtitle_version_id(alias, entry_version), subtitle_resolved_path_id(target)):
        (binding,), stamp = prepare_transcode_sidecar(cache, alias, requested_id, None)
        assert binding.path == target and binding.version == target_version and stamp == version_id

    target.write_text("new subtitles", encoding="utf-8")
    with pytest.raises(TranscodeInputChanged, match="外挂字幕已变化"):
        prepare_transcode_sidecar(cache, alias, version_id, None)

    elsewhere = tmp_path / "another.ass"
    elsewhere.write_text("different media", encoding="utf-8")
    alias.unlink()
    alias.symlink_to(elsewhere)
    with pytest.raises(TranscodeInputChanged, match="外挂字幕已变化"):
        prepare_transcode_sidecar(cache, alias, subtitle_resolved_path_id(elsewhere), None)


def test_bound_source_replaced_during_probe_does_not_create_a_session(tmp_path):
    from ab_monitor.playback.files import media_file_version
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    source = tmp_path / "Demo.mkv"
    source.write_bytes(b"expected media")
    replacement = tmp_path / "replacement.mkv"
    replacement.write_bytes(b"different media")
    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static",
        ffmpeg_path=sys.executable, transcode_max_active=0,
    )

    def probe(_path):
        replacement.replace(source)
        return {"height": 1080, "width": 1920}

    inputs = TranscodeInputs(
        video=lambda *args: {"file": {
            "path": source, "name": source.name, "size": source.stat().st_size,
            "_stream_version": media_file_version(source.stat()),
        }},
        metadata=probe,
        duration=lambda path: 1200,
        resolve_subtitle=lambda *args: ("file", tmp_path / "subtitle.ass", "ass"),
        subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path / "fonts",
    )
    service = TranscodeService(configuration=lambda: settings, inputs=inputs)
    with pytest.raises(ValueError, match="播放源文件已变化"):
        service.start_transcode_payload({"bangumi_id": 7, "episode": 1, "file": 0})
    assert not list(settings.transcode_dir.glob("*/status.json"))
    assert source.read_bytes() == b"different media"


def test_lifecycle_uses_owned_native_handle_for_stop_and_preserves_source(tmp_path):
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static", ffmpeg_path=sys.executable
    )
    source = tmp_path / "Demo.mkv"
    source.write_bytes(b"preserved source")
    inputs = TranscodeInputs(
        video=lambda *args: {"file": {"path": source, "name": source.name, "size": source.stat().st_size}},
        metadata=lambda path: {},
        duration=lambda path: 0,
        resolve_subtitle=lambda *args: ("file", source, "ass"),
        subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path / "fonts",
    )
    service = TranscodeService(configuration=lambda: settings, inputs=inputs)
    key = "a" * 64
    directory = tmp_path / "cache" / key
    handle = service.processes.spawn(
        key,
        [
            sys.executable,
            "-c",
            "import time;time.sleep(30)",
            "-hls_segment_filename",
            str(directory / "seg_%05d.ts"),
            str(directory / "index.m3u8"),
        ],
    )
    try:
        # A live child waiting for publication/rollback still consumes capacity.
        assert service.active_keys() == {key}
        service.register_owned(handle)
        result = service.stop_transcode_payload({"key": key})
        assert result["stopped"] and result["status"] == "stopped" and result["pid"] == handle.pid
        assert service.processes.poll(handle) is not None
        assert service.processes.log_closed(handle)
        assert source.read_bytes() == b"preserved source"
    finally:
        service.processes.stop(handle)


def test_status_publication_failure_after_spawn_reaps_unreturned_child(tmp_path):
    import pytest
    from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
    from ab_monitor.playback.transcode_store import TranscodeSessionStore
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    source = tmp_path / "Demo.mkv"
    source.write_bytes(b"preserved media")
    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static", ffmpeg_path=sys.executable
    )
    inputs = TranscodeInputs(
        video=lambda *args: {"file": {"path": source, "name": source.name, "size": source.stat().st_size}},
        metadata=lambda path: {"width": 160, "height": 90},
        duration=lambda path: 30,
        resolve_subtitle=lambda *args: ("file", source, "ass"),
        subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path / "fonts",
    )

    class SleepingNative(NativeTranscodeProcessControl):
        def spawn(self, key, command, **kwargs):
            directory = settings.transcode_dir.resolve() / key
            return super().spawn(
                key,
                [
                    sys.executable,
                    "-c",
                    "import time;time.sleep(30)",
                    "-hls_segment_filename",
                    str(directory / "seg_%05d.ts"),
                    str(directory / "index.m3u8"),
                ],
                **kwargs,
            )

    control = SleepingNative(executable=lambda: sys.executable, directory=lambda: settings.transcode_dir)

    class FailedStatus(TranscodeSessionStore):
        def write_transcode_status(self, key, value):
            if value.get("pid"):
                raise OSError("controlled state publication failure")
            return super().write_transcode_status(key, value)

    sessions = FailedStatus(directory=lambda: settings.transcode_dir)
    service = TranscodeService(configuration=lambda: settings, inputs=inputs, sessions=sessions, processes=control)
    try:
        with pytest.raises(OSError, match="publication failure"):
            service.start_transcode_payload({"bangumi_id": 7, "episode": 1})
        assert control.active_handles() == ()
        assert service._records == service._generations == service._identities == {}
        assert source.read_bytes() == b"preserved media"
    finally:
        for handle in control.active_handles():
            control.stop(handle)


def test_lifecycle_replays_actual_original_commands_and_side_effects(tmp_path):
    import importlib.util
    import json

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "lifecycle_behavior_capture", root / "tests/transcode_lifecycle_scenarios.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    expected = json.loads((root / "tests/fixtures/transcode_lifecycle_original.json").read_text())
    actual = module.observe(tmp_path, original=False)
    assert actual.keys() == expected.keys()
    for case in expected:
        # The premature ENDLIST cases capture coverage-aware startup.
        # Normalize the legacy decoder budget and compare every remaining
        # argument, status write and lifecycle effect.
        for command in expected[case]["commands"]:
            input_args = command[: command.index("-i")]
            decoder_index = input_args.index("-threads") + 1
            assert command[decoder_index] == "1", case
            command[decoder_index] = "2"
        assert actual[case] == expected[case], case


def test_cache_reset_is_limited_to_derived_session_files_and_preserves_media(tmp_path):
    from ab_monitor.playback.transcode_cache import GuardedTranscodeLifecycleCache

    cache = GuardedTranscodeLifecycleCache(directory=lambda: tmp_path / "cache", static_dir=lambda: tmp_path / "static")
    key = "a" * 64
    directory = tmp_path / "cache" / key
    directory.mkdir(parents=True)
    source = tmp_path / "source.mkv"
    source.write_bytes(b"preserved media")
    for name in ("seg_00001.ts", "stream_360p.m3u8", "status.json", "index.m3u8", "ffmpeg.log"):
        (directory / name).write_text("owned derived cache")
    (directory / "keep.txt").write_text("preserved unknown cache extension")
    (directory / "seg_alias.ts").symlink_to(source)
    cache.reset_session(key)
    assert source.read_bytes() == b"preserved media"
    assert sorted(p.name for p in directory.iterdir()) == ["keep.txt"]


def test_failed_segment_reset_preserves_the_old_generation_receipt(tmp_path, monkeypatch):
    import os

    from ab_monitor.playback.transcode_cache import GuardedTranscodeLifecycleCache

    key = "a" * 64
    directory = tmp_path / key
    directory.mkdir()
    receipt = directory / "status.json"
    receipt.write_text('{"_hls_generation":"old"}')
    segment = directory / "seg_00000.ts"
    segment.write_bytes(b"old segment")
    original = os.unlink

    def refuse_segment(path, **kwargs):
        if Path(path).name == segment.name:
            raise PermissionError("fixture segment cannot be removed")
        return original(path, **kwargs)

    monkeypatch.setattr(os, "unlink", refuse_segment)
    cache = GuardedTranscodeLifecycleCache(directory=lambda: tmp_path, static_dir=lambda: tmp_path)
    with pytest.raises(PermissionError):
        cache.reset_session(key)
    assert segment.read_bytes() == b"old segment"
    assert receipt.read_text() == '{"_hls_generation":"old"}'


def test_cancelled_cache_reset_cannot_delete_after_blocked_directory_list_returns(tmp_path, monkeypatch):
    import os
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_cache import GuardedTranscodeLifecycleCache

    entered, release, cancelled = threading.Event(), threading.Event(), threading.Event()
    directory = tmp_path / "cache" / ("a" * 64)
    directory.mkdir(parents=True)
    segment = directory / "seg_00000.ts"
    segment.write_bytes(b"preserved until reset is authorized")
    native = os.listdir

    def blocked(path):
        entered.set()
        assert release.wait(5)
        return native(path)

    monkeypatch.setattr(os, "listdir", blocked)
    guard = MediaStorageGuard()
    cache = GuardedTranscodeLifecycleCache(
        directory=lambda: tmp_path / "cache", static_dir=lambda: tmp_path / "static", guard=guard
    )
    errors = []

    def check():
        if cancelled.is_set():
            raise ExecutionCanceled("controlled after directory list")

    def execute():
        try:
            with external_execution(check):
                cache.reset_session("a" * 64)
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(3)
        cancelled.set()
    finally:
        release.set()
        worker.join(3)
        deadline = time.monotonic() + 2
        while guard._inflight and time.monotonic() < deadline:
            time.sleep(0.01)
    assert not worker.is_alive() and not guard._inflight
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)
    assert segment.read_bytes() == b"preserved until reset is authorized"


@pytest.mark.parametrize(
    "name",
    [
        "settings",
        "video_payload",
        "video_metadata",
        "video_duration_seconds",
        "resolve_subtitle_for_transcode",
        "embedded_subtitle_streams",
        "ensure_subtitle_font_bundle",
    ],
)
@pytest.mark.parametrize("failed", [False, True])
def test_lifecycle_inputs_recheck_execution_after_return_or_error(tmp_path, name, failed):
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    cancelled = False

    class Control:
        def checkpoint(self):
            if cancelled:
                raise ExecutionCanceled("input returned after loss of execution")

        def wait(self, seconds):
            self.checkpoint()

    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static", ffmpeg_path=sys.executable
    )

    def input_callback(*args):
        nonlocal cancelled
        cancelled = True
        if failed:
            raise OSError("late input failure")
        return settings if name == "settings" else {}

    inputs = TranscodeInputs(
        video=input_callback,
        metadata=input_callback,
        duration=input_callback,
        resolve_subtitle=input_callback,
        subtitle_streams=input_callback,
        font_bundle=input_callback,
    )
    service = TranscodeService(
        configuration=input_callback if name == "settings" else lambda: settings, inputs=inputs, execution=Control()
    )
    arguments = {
        "video_payload": (1, 1, 0),
        "video_metadata": (tmp_path,),
        "video_duration_seconds": (tmp_path,),
        "resolve_subtitle_for_transcode": (1, 1, 0, "s"),
        "embedded_subtitle_streams": (tmp_path,),
        "ensure_subtitle_font_bundle": (tmp_path,),
    }
    with pytest.raises(ExecutionCanceled, match="input returned"):
        if name == "settings":
            _ = service.settings
        else:
            getattr(service, name)(*arguments[name])


def test_cache_reset_rejects_directory_swap_before_deleting_any_leaf(tmp_path, monkeypatch):
    import os

    from ab_monitor.playback.transcode_cache import GuardedTranscodeLifecycleCache

    key = "a" * 64
    directory = tmp_path / "cache" / key
    directory.mkdir(parents=True)
    (directory / "seg_00000.ts").write_bytes(b"original derived cache")
    moved = tmp_path / "retained"
    native = os.listdir

    def swap(path):
        names = native(path)
        directory.rename(moved)
        directory.mkdir()
        (directory / "seg_00000.ts").write_bytes(b"replacement must survive")
        return names

    monkeypatch.setattr(os, "listdir", swap)
    cache = GuardedTranscodeLifecycleCache(directory=lambda: tmp_path / "cache", static_dir=lambda: tmp_path / "static")
    with pytest.raises(ValueError, match="目录已变化"):
        cache.reset_session(key)
    assert (moved / "seg_00000.ts").read_bytes() == b"original derived cache"
    assert (directory / "seg_00000.ts").read_bytes() == b"replacement must survive"


@pytest.mark.parametrize("stage", ["resolve", "list"])
@pytest.mark.parametrize("signal", ["cancel", "reclaim"])
@pytest.mark.parametrize("outcome", ["value", "error"])
def test_sqlite_execution_fences_late_cache_reset_and_keeps_queries_responsive(
    tmp_path, monkeypatch, stage, signal, outcome
):
    import os
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_cache import GuardedTranscodeLifecycleCache
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    actor = JobActor(user_id="owner")
    job = jobs.submit(JobSubmission(job_type="agent_search", title="cache reset", actor=actor)).job["id"]
    claim = jobs.claim(job)
    context = jobs.execution_context(job, claim.token)
    entered, release = threading.Event(), threading.Event()
    errors, commits, values = [], [], []
    guard = MediaStorageGuard()
    cache = GuardedTranscodeLifecycleCache(
        directory=lambda: tmp_path / "cache", static_dir=lambda: tmp_path / "static", guard=guard
    )
    key = "a" * 64
    directory = tmp_path / "cache" / key
    if stage == "list":
        directory.mkdir(parents=True)
        (directory / "seg_00000.ts").write_bytes(b"preserve until authorized reset")
    source = tmp_path / "source.mkv"
    source.write_bytes(b"preserved source")

    def block():
        entered.set()
        assert release.wait(5)
        if outcome == "error":
            raise OSError("controlled late " + stage)

    resolve, listdir = cache._session, os.listdir

    def resolved(*args):
        block()
        return resolve(*args)

    def listed(*args):
        block()
        return listdir(*args)

    if stage == "resolve":
        monkeypatch.setattr(cache, "_session", resolved)
    else:
        monkeypatch.setattr(os, "listdir", listed)

    def execute():
        try:
            with external_execution(context.checkpoint, lambda callback: commits.append(True)):
                values.append(cache.reset_session(key))
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(3)
        started = time.monotonic()
        for _ in range(100):
            assert jobs.get(job)["status"] == "running"
        assert time.monotonic() - started < 5
        if signal == "cancel":
            jobs.job_action({"job_id": job, "action": "cancel"}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(job).ok
    finally:
        release.set()
        worker.join(5)
        deadline = time.monotonic() + 3
        while guard._inflight and time.monotonic() < deadline:
            time.sleep(0.01)
        repository.engine.dispose()
    assert not worker.is_alive() and not guard._inflight
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled if signal == "cancel" else ExecutionLost)
    assert values == commits == [] and source.read_bytes() == b"preserved source"
    if stage == "resolve":
        assert not directory.exists(), "late resolver must not create a directory after execution loss"
    else:
        assert (directory / "seg_00000.ts").read_bytes() == b"preserve until authorized reset"


@pytest.mark.parametrize("owner", ["standalone", "runtime"])
@pytest.mark.parametrize(
    "mode",
    [
        "single",
        "seek",
        "subtitle",
        "multi",
        "changed-source",
        "changed-sidecar",
        "shutdown",
        pytest.param(
            "restart",
            marks=pytest.mark.skipif(sys.platform != "linux", reason="Actual cached restart requires Linux pidfds"),
        ),
        pytest.param(
            "legacy-restart",
            marks=pytest.mark.skipif(sys.platform != "linux", reason="Actual cached restart requires Linux pidfds"),
        ),
    ],
)
def test_actual_ffmpeg_lifecycle_finishes_hls_and_preserves_source(tmp_path, mode, owner):
    import hashlib
    import os
    import shutil
    import subprocess
    import time

    from ab_monitor.playback.files import media_file_version
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    executable = shutil.which("ffmpeg")
    assert executable, "Real lifecycle acceptance requires FFmpeg in the isolated test runtime"
    source = tmp_path / "Synthetic.mkv"
    generated = subprocess.run(
        [
            executable,
            "-hide_banner",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x480:rate=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "8",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-threads",
            "1",
            "-c:a",
            "aac",
            str(source),
        ],
        capture_output=True,
        timeout=20,
    )
    assert generated.returncode == 0, generated.stderr.decode("utf-8", "replace")
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    subtitle = tmp_path / "sample.srt"
    subtitle.write_text("1\n00:00:00,000 --> 00:00:08,000\nLifecycle subtitle acceptance\n", encoding="utf-8")
    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache",
        static_dir=tmp_path / "static",
        ffmpeg_path=executable,
        transcode_segment_seconds=2,
        transcode_threads=1,
        transcode_preset="ultrafast",
        transcode_multi_variant=mode == "multi",
        transcode_readrate=0.25 if mode in {"restart", "shutdown", "changed-source", "changed-sidecar"} else 0,
    )
    inputs = TranscodeInputs(
        video=lambda *args: {"file": {
            "path": source, "name": source.name, "size": source.stat().st_size,
            "_stream_version": media_file_version(source.stat()),
        }},
        metadata=lambda path: {"width": 640, "height": 480},
        duration=lambda path: 8,
        resolve_subtitle=lambda *args: ("file", subtitle, "subrip"),
        subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path / "static/fonts",
    )
    runtime = None
    if owner == "runtime":
        from ab_monitor.config import AppConfig
        from ab_monitor.integrations.legacy import build_runtime

        root = Path(__file__).resolve().parents[1]
        runtime = build_runtime(AppConfig(
            root_dir=tmp_path / "runtime", legacy_module=root / "ab_bangumi_monitor.py",
            state_db=tmp_path / "runtime/state.db", frontend_dist=root / "frontend-dist",
            upload_dir=tmp_path / "runtime/uploads", app_releases_dir=tmp_path / "runtime/app-releases",
            host="127.0.0.1", port=0, worker_poll_seconds=0.25, worker_concurrency=1, public_https=False,
        ), compatibility=True)
        for name, value in vars(settings).items():
            setattr(graph_for(runtime).settings, name, value)
        service = runtime.transcode_playback.lifecycle
        service.inputs = inputs
        start = runtime.transcode_playback.start_transcode_payload
        stop = runtime.transcodes.stop
        read = runtime.transcodes.read_status
        assert start.__self__.lifecycle is service and read.__self__ is service
    else:
        service = TranscodeService(configuration=lambda: settings, inputs=inputs)
        start, stop, read = service.start_transcode_payload, service.stop_transcode_payload, service.read_transcode_status
    payload = {"bangumi_id": 1, "episode": 1, "client_id": "fixture-client", "profile_id": "auto" if mode == "multi" else "p360"}
    if mode == "seek":
        payload["start_time"] = 4
    if mode in {"subtitle", "changed-sidecar"}:
        payload["subtitle_id"] = "sample"
    if mode == "legacy-restart":
        # Model an actual pre-upgrade FFmpeg session: no native handle, nonce
        # or modern stamp is passed to the fresh lifecycle owner.
        key = "e" * 64
        directory = settings.transcode_dir / key
        directory.mkdir(parents=True)
        environment = dict(os.environ)
        environment.pop("ANIPLAYER_TRANSCODE_GENERATION", None)
        with (directory / "ffmpeg.log").open("ab", buffering=0) as log:
            child = subprocess.Popen(
                [
                    executable,
                    "-hide_banner",
                    "-nostdin",
                    "-re",
                    "-i",
                    str(source),
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-threads",
                    "1",
                    "-c:a",
                    "aac",
                    "-f",
                    "hls",
                    "-hls_segment_filename",
                    str(directory / "seg_%05d.ts"),
                    str(directory / "index.m3u8"),
                ],
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=environment,
            )
            try:
                service.write_transcode_status(
                    key, {"key": key, "pid": child.pid, "status": "running", "source": {"duration": 8, "start_time": 0}}
                )
                stopped = stop({"key": key})
                assert stopped["stopped"] and stopped["status"] == "stopped"
                exit_code = child.wait(timeout=5)
                log_text = (directory / "ffmpeg.log").read_text(errors="replace")
                # FFmpeg may handle TERM itself (255) after initialization,
                # or receive the signal before installing its handlers.
                assert exit_code in {-15, -9} or (exit_code == 255 and "received signal 15" in log_text), log_text
                assert service.active_keys() == set() and service.restarts.open_handle_count() == 0
                assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=5)
                if runtime is not None:
                    runtime.close()
        return
    try:
        initial = start(payload)
        key = initial["key"]
        assert "_input_source" not in initial
        if mode in {"changed-source", "changed-sidecar"}:
            assert initial["status"] == "running"
            change_subtitle = mode == "changed-sidecar"
            persisted = service.sessions.read_persisted_status(key)
            if change_subtitle:
                assert persisted["_input_subtitles"][0]["path"] == str(subtitle)
                changed_file = subtitle
            else:
                assert persisted["_input_source"]["path"] == str(source)
                changed_file = source
            version = changed_file.stat()
            with changed_file.open("r+b") as handle:
                handle.seek(-1, os.SEEK_END)
                value = handle.read(1)
                handle.seek(-1, os.SEEK_END)
                handle.write(bytes([value[0] ^ 1]))
            os.utime(changed_file, ns=(version.st_atime_ns, version.st_mtime_ns))

            deadline = time.monotonic() + 7
            while time.monotonic() < deadline:
                if service.sessions.read_persisted_status(key).get("_input_invalidated"):
                    break
                time.sleep(0.05)
            invalidated = service.sessions.read_persisted_status(key)
            assert invalidated["_input_invalidated"] == ("subtitle" if change_subtitle else True)
            assert "_input_source" not in invalidated and "_input_subtitles" not in invalidated
            assert not service.processes.active_handles()
            public = read(key)
            assert public["error_code"] == "source_changed" and not public["ready"]
            assert ("外挂字幕" if change_subtitle else "播放源文件") in public["error"]
            assert "_input_invalidated" not in public and str(changed_file) not in str(public)
            return
        if mode == "shutdown":
            import json

            handles = service.processes.active_handles()
            assert len(handles) == 1 and initial["status"] == "running"
            if runtime is not None:
                runtime.close()
            else:
                service.close()
            assert service.processes.active_handles() == () and service._records == {} and service._watchers == {}
            assert service.processes.log_closed(handles[0])
            assert json.loads((settings.transcode_dir / key / "status.json").read_text())["status"] == "stopped"
            assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
            return
        if mode == "restart":
            import json

            persisted = json.loads((settings.transcode_dir / key / "status.json").read_text())
            assert persisted.get("_process_identity"), "new real processes must persist a verified restart identity"
            assert "_process_identity" not in initial
            restarted = TranscodeService(configuration=lambda: settings, inputs=inputs)
            stopped = restarted.stop_transcode_payload({"key": key})
            assert stopped["stopped"] and stopped["status"] == "stopped"
            assert "_process_identity" not in stopped
            assert restarted.processes.active_handles() == ()
            deadline = time.monotonic() + 5
            while (service.processes.active_handles() or service._records) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert service.processes.active_handles() == () and service._records == {}
            assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
            return
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            final = read(key)
            if final.get("status") == "failed":
                pytest.fail(str(final) + "\n" + (settings.transcode_dir / key / "ffmpeg.log").read_text())
            if final.get("status") == "ready" and not service.processes.active_handles() and not service._records:
                break
            time.sleep(0.05)
        else:
            pytest.fail("lifecycle did not finish: " + str(final))
        directory = settings.transcode_dir / key
        manifests = sorted(directory.glob("stream_*.m3u8")) if mode == "multi" else [directory / "index.m3u8"]
        assert len(manifests) == (2 if mode == "multi" else 1)
        for manifest in manifests:
            text = manifest.read_text()
            assert "#EXT-X-ENDLIST" in text
            segments = [line for line in text.splitlines() if line and not line.startswith("#")]
            assert segments and all((directory / name).stat().st_size > 0 for name in segments)
        assert final["source"]["duration"] == 8
        assert final["source"]["start_time"] == (4 if mode == "seek" else 0)
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
        assert subtitle.read_text().endswith("Lifecycle subtitle acceptance\n")
        if runtime is not None:
            beat = runtime.transcode_playback.transcode_heartbeat_payload({"key": key, "client_id": "fixture-client"})
            assert beat["client_count"] == 1 and beat["source"]["duration"] == 8
        assert stop({"key": key})["ready"]
    finally:
        for handle in service.processes.active_handles():
            service.processes.stop(handle)
        if runtime is not None:
            runtime.close()


def test_lifecycle_standalone_process_uses_current_domain_without_importing_legacy(tmp_path):
    import os
    import subprocess

    root = Path(__file__).resolve().parents[1]
    code = """import sys
from pathlib import Path
from ab_monitor.playback import transcoding as domain
assert Path(domain.__file__).resolve().is_relative_to(Path(sys.argv[1])/'backend')
base=Path(sys.argv[2]);source=base/'demo.mkv';source.write_bytes(b'preserved source')
configuration=domain.TranscodeConfiguration(transcode_dir=base/'cache',static_dir=base/'static',ffmpeg_path=sys.executable,transcode_max_active=0)
inputs=domain.TranscodeInputs(video=lambda *args:{'file':{'path':source,'name':source.name,'size':16}},metadata=lambda path:{'height':480,'width':640},duration=lambda path:1200,resolve_subtitle=lambda *args:('file',source,'ass'),subtitle_streams=lambda path:[],font_bundle=lambda path:base/'fonts')
service=domain.TranscodeService(configuration=lambda:configuration,inputs=inputs)
value=service.start_transcode_payload({'bangumi_id':1,'episode':1})
assert value['status']=='queued' and value['source']['duration']==1200
assert source.read_bytes()==b'preserved source'
assert not {'ab_bangumi_monitor','ab_monitor_legacy_core'} & set(sys.modules)
print('actual independent lifecycle queued')
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(root), str(tmp_path)],
        env=dict(os.environ, PYTHONPATH=str(root / "backend")),
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0 and "actual independent lifecycle queued" in result.stdout, result.stderr


def _completed_lifecycle_handle(tmp_path):
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static", ffmpeg_path=sys.executable
    )
    inputs = TranscodeInputs(
        video=lambda *args: {},
        metadata=lambda path: {},
        duration=lambda path: 0,
        resolve_subtitle=lambda *args: ("file", tmp_path, "ass"),
        subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path,
    )
    service = TranscodeService(configuration=lambda: settings, inputs=inputs)
    key = "a" * 64
    directory = settings.transcode_dir / key
    handle = service.processes.spawn(
        key,
        [
            sys.executable,
            "-c",
            "print('completed')",
            "-hls_segment_filename",
            str(directory / "seg_%05d.ts"),
            str(directory / "index.m3u8"),
        ],
    )
    assert service.processes.wait(handle, timeout=5) == 0
    service.register_owned(handle)
    return service, handle


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("sidecar", [False, True])
def test_finalized_playlist_is_only_published_for_the_original_input(tmp_path, changed, sidecar):
    from ab_monitor.playback.files import media_file_version

    service, handle = _completed_lifecycle_handle(tmp_path)
    source = tmp_path / "original.mkv"
    source.write_bytes(b"original")
    directory = service.settings.transcode_dir / handle.key
    (directory / "seg_00000.ts").write_bytes(b"HLS output")
    (directory / "index.m3u8").write_text("#EXTM3U\n#EXTINF:4,\nseg_00000.ts\n#EXT-X-ENDLIST\n")
    binding = {"path": str(source), "version": list(media_file_version(source.stat()))}
    inputs = {"_input_subtitles": [binding]} if sidecar else {"_input_source": binding}
    service.write_transcode_status(handle.key, {"status": "running", **inputs})
    if changed:
        replacement = tmp_path / "replacement.mkv"
        replacement.write_bytes(b"another source")
        replacement.replace(source)

    service._watch(handle)
    private = service.sessions.read_persisted_status(handle.key)
    public = service.read_transcode_status(handle.key)
    assert not inputs.keys() & public.keys() and not inputs.keys() & private.keys()
    if changed:
        assert private["status"] == "failed"
        assert private["_input_invalidated"] == ("subtitle" if sidecar else True)
        assert public["error_code"] == "source_changed" and public["ready"] is False
        assert public["transcoded_seconds"] == 0
    else:
        assert private["status"] == "ready" and public["ready"] is True
        source.unlink()
        assert service.read_transcode_status(handle.key)["ready"] is True


def test_exited_watcher_releases_its_record_even_when_status_read_fails(tmp_path, monkeypatch):
    service, handle = _completed_lifecycle_handle(tmp_path)

    def fail_read(key):
        raise OSError("controlled watcher read failure")

    monkeypatch.setattr(service.sessions, "read_transcode_status", fail_read)
    with pytest.raises(OSError, match="watcher read failure"):
        service._watch(handle)
    assert handle.key not in service._records
    assert handle.key not in service._generations
    assert service.processes.active_handles() == ()


def test_old_watcher_cannot_publish_after_generation_changes_during_staging(tmp_path, monkeypatch):
    import json
    import os
    import threading

    from ab_monitor.jobs.execution import ExecutionLost
    from ab_monitor.playback.transcode_process_control import TranscodeProcessHandle

    service, handle = _completed_lifecycle_handle(tmp_path)
    path = service.settings.transcode_dir / handle.key / "status.json"
    service.write_transcode_status(handle.key, {"status": "running", "owner_marker": "newer state must survive"})
    before = path.read_bytes()
    entered, release = threading.Event(), threading.Event()
    native = os.fsync

    def delayed(descriptor):
        entered.set()
        assert release.wait(5)
        return native(descriptor)

    monkeypatch.setattr(os, "fsync", delayed)
    errors = []

    def watch():
        try:
            service._watch(handle)
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=watch)
    worker.start()
    try:
        assert entered.wait(3)
        replacement = TranscodeProcessHandle(handle.key, "replacement-generation", handle.pid)
        # This controlled record has no native signal authority; only the old
        # watcher writes. It models a newer registered session during late I/O.
        service.register_owned(replacement)
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], ExecutionLost)
    assert path.read_bytes() == before
    assert json.loads(path.read_text())["owner_marker"] == "newer state must survive"
    assert service._generations[handle.key] == replacement.generation
    assert service._records[handle.key].handle is replacement


def test_public_status_omits_private_restart_authority_but_preserves_cache_record(tmp_path):
    import json

    service, handle = _completed_lifecycle_handle(tmp_path)
    value = {"status": "stopped", "_process_identity": {"private": "authority"}, "extension": {"kept": True}}
    service.write_transcode_status(handle.key, value)
    public = service.read_transcode_status(handle.key)
    assert "_process_identity" not in public
    assert public["extension"] == {"kept": True}
    private = json.loads((service.settings.transcode_dir / handle.key / "status.json").read_text())
    assert private["_process_identity"] == {"private": "authority"}


def test_watcher_checks_persisted_generation_written_by_another_service(tmp_path, monkeypatch):
    import json
    import os
    import threading
    from dataclasses import replace

    from ab_monitor.jobs.execution import ExecutionLost
    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_restart_control import TranscodeRestartIdentity
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites
    from ab_monitor.playback.transcode_store import TranscodeSessionStore
    from ab_monitor.playback.transcoding import TranscodeService

    service, handle = _completed_lifecycle_handle(tmp_path)
    identity = TranscodeRestartIdentity(handle.key, handle.pid, handle.generation, "0" * 36, 1, "a" * 64, "b" * 64)
    service._identities[handle.key] = identity
    service.write_transcode_status(
        handle.key, {"pid": handle.pid, "status": "running", "_process_identity": identity.to_payload()}
    )
    path = service.settings.transcode_dir / handle.key / "status.json"
    entered, release = threading.Event(), threading.Event()
    native = os.fsync

    def delayed(descriptor):
        if threading.current_thread().name.startswith("media-storage-") and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return native(descriptor)

    monkeypatch.setattr(os, "fsync", delayed)
    errors = []

    def watch():
        try:
            service._watch(handle)
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=watch)
    worker.start()
    try:
        assert entered.wait(3)
        # Sibling processes have independent guards. Two default instances in
        # one interpreter share a single-file flight and cannot model this race.
        other = TranscodeService(
            configuration=lambda: service.settings,
            inputs=service.inputs,
            sessions=TranscodeSessionStore(
                directory=lambda: service.settings.transcode_dir,
                writes=GuardedTranscodeStatusWrites(guard=MediaStorageGuard()),
            ),
        )
        newer = replace(identity, generation="c" * 32)
        other.write_transcode_status(
            handle.key,
            {"pid": handle.pid, "status": "running", "_process_identity": newer.to_payload(), "new_owner": "preserve"},
        )
        expected = path.read_bytes()
    finally:
        release.set()
        worker.join(5)
    assert not worker.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], ExecutionLost)
    assert path.read_bytes() == expected
    assert json.loads(path.read_text())["new_owner"] == "preserve"


def test_independent_processes_coordinate_lifecycle_before_mutating_cache(tmp_path):
    import os
    import subprocess
    import time

    script = r"""
import sys,time
from pathlib import Path
from ab_monitor.playback.transcoding import TranscodeConfiguration,TranscodeInputs,TranscodeService
root=Path(sys.argv[1]);role=sys.argv[2]
config=TranscodeConfiguration(root/'cache',root/'static',sys.executable)
inputs=TranscodeInputs(lambda *args:{},lambda *args:{},lambda *args:0,lambda *args:('',None,''),lambda *args:[],lambda *args:root)
service=TranscodeService(configuration=lambda:config,inputs=inputs)
with service._locked():
    (root/(role+'-entered')).touch()
    if role=='first':
        deadline=time.monotonic()+8
        while not (root/'release').exists():
            assert time.monotonic()<deadline
            time.sleep(.01)
"""
    root = Path(__file__).resolve().parents[1]
    environment = {**os.environ, "PYTHONPATH": str(root / "backend")}
    children = []
    try:
        children.append(subprocess.Popen([sys.executable, "-c", script, str(tmp_path), "first"], env=environment))
        deadline = time.monotonic() + 5
        while not (tmp_path / "first-entered").exists() and time.monotonic() < deadline:
            assert children[0].poll() is None
            time.sleep(0.01)
        assert (tmp_path / "first-entered").exists()
        children.append(subprocess.Popen([sys.executable, "-c", script, str(tmp_path), "second"], env=environment))
        time.sleep(0.3)
        assert not (tmp_path / "second-entered").exists()
        (tmp_path / "release").touch()
        assert [child.wait(timeout=5) for child in children] == [0, 0]
        assert (tmp_path / "second-entered").exists()
    finally:
        (tmp_path / "release").touch()
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


def test_lifecycle_file_lock_wait_observes_cancellation_before_entering(tmp_path):
    import threading
    import time

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.services.locks import ProcessFileRLock

    service, _ = _completed_lifecycle_handle(tmp_path)
    entered, errors = [], []
    cancelled = threading.Event()

    def check():
        if cancelled.is_set():
            raise ExecutionCanceled("controlled while waiting for lifecycle lock")

    def waiting():
        try:
            with external_execution(check), service._locked():
                entered.append(True)
        except BaseException as error:
            errors.append(error)

    with ProcessFileRLock(service.settings.static_dir.parent / "transcode-lifecycle.lock"):
        worker = threading.Thread(target=waiting)
        worker.start()
        time.sleep(0.15)
        cancelled.set()
        worker.join(1)
        assert not worker.is_alive()
    assert entered == []
    assert len(errors) == 1 and isinstance(errors[0], ExecutionCanceled)


@pytest.mark.parametrize("failure", ["hang", "busy"])
def test_readable_probe_error_after_cancellation_preserves_execution_loss(tmp_path, monkeypatch, failure):
    from dataclasses import replace

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.media_storage import MEDIA_STORAGE_GUARD, MediaStorageBusy, MediaStorageHang

    service, _ = _completed_lifecycle_handle(tmp_path)
    service.inputs = replace(service.inputs, video=lambda *args: {"file": {"path": tmp_path / "source.mkv"}})
    cancelled = []

    def check():
        if cancelled:
            raise ExecutionCanceled("controlled probe cancellation")

    def probe(path, *, check_matroska):
        assert check_matroska
        cancelled.append(True)
        raise (MediaStorageHang if failure == "hang" else MediaStorageBusy)("controlled late probe failure")

    monkeypatch.setattr(MEDIA_STORAGE_GUARD, "probe_readable", probe)
    with pytest.raises(ExecutionCanceled), external_execution(check):
        service.start_transcode_payload({"bangumi_id": 7, "episode": 1})


def test_readiness_wait_uses_execution_control_after_process_publication(tmp_path, monkeypatch):
    import threading

    from ab_monitor.jobs.execution import ExecutionCanceled
    from ab_monitor.playback.transcode_process_control import TranscodeProcessHandle
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    class ControlledExecution:
        def __init__(self):
            self.waits = []

        def checkpoint(self):
            pass

        def wait(self, seconds):
            self.waits.append(seconds)
            raise ExecutionCanceled("controlled while waiting for ready")

        def commit(self, callback):
            pytest.fail("lifecycle readiness must not hold a job commit")

    class RunningControl:
        def active_handles(self):
            return ()

        def spawn(self, key, command, **kwargs):
            return TranscodeProcessHandle(key, "a" * 32, 424242)

        def poll(self, handle):
            return None

    original = threading.Thread.start

    def start(worker):
        if not worker.name.startswith("ab-hls-"):
            original(worker)

    monkeypatch.setattr(threading.Thread, "start", start)
    source = tmp_path / "source.mkv"
    source.write_bytes(b"preserved source")
    config = TranscodeConfiguration(tmp_path / "cache", tmp_path / "static", sys.executable)
    inputs = TranscodeInputs(
        lambda *args: {"file": {"path": source, "name": source.name, "size": source.stat().st_size}},
        lambda *args: {"height": 90, "width": 160},
        lambda *args: 30,
        lambda *args: ("", None, ""),
        lambda *args: [],
        lambda *args: tmp_path,
    )
    execution = ControlledExecution()
    service = TranscodeService(
        configuration=lambda: config, inputs=inputs, processes=RunningControl(), execution=execution
    )
    with pytest.raises(ExecutionCanceled, match="waiting for ready"):
        service.start_transcode_payload({"bangumi_id": 7, "episode": 1})
    assert execution.waits == [0.4]
    assert source.read_bytes() == b"preserved source"


def test_watcher_publication_does_not_wait_on_registry_held_by_status_reader(tmp_path, monkeypatch):
    import os
    import threading

    from ab_monitor.media_storage import MediaStorageGuard
    from ab_monitor.playback.transcode_files import GuardedTranscodeCacheFiles
    from ab_monitor.playback.transcode_status_writes import GuardedTranscodeStatusWrites

    service, handle = _completed_lifecycle_handle(tmp_path)
    guard = MediaStorageGuard(root_cooldown=0.1)
    service.sessions.writes = GuardedTranscodeStatusWrites(guard=guard, timeout=0.5)
    service.sessions.files = GuardedTranscodeCacheFiles(guard=guard, timeout=0.5)
    service.write_transcode_status(handle.key, {"status": "running"})
    path = service.settings.transcode_dir / handle.key / "status.json"
    entered, release = threading.Event(), threading.Event()
    original = os.fsync
    errors = []

    def staged(fd):
        if not entered.is_set():
            entered.set()
            assert release.wait(2)
        return original(fd)

    def watcher():
        try:
            service._watch(handle)
        except BaseException as error:
            errors.append(error)

    monkeypatch.setattr(os, "fsync", staged)
    worker = threading.Thread(target=watcher)
    worker.start()
    try:
        assert entered.wait(2)
        with service._registry_lock:
            release.set()
            value = service.sessions.files.text(path, path.parent)
        assert '"status": "failed"' in value
    finally:
        release.set()
        worker.join(2)
    assert not worker.is_alive() and errors == []


def test_transcode_commands_include_audio_pts_gap_resampling(tmp_path):
    from ab_monitor.playback.adaptive_encoding import aligned_variant_command
    from ab_monitor.playback.quality_envelope import MeasuredRendition
    from ab_monitor.playback.quality_recipes import EncoderSettings, QualityRecipe, RenditionEncoding, SourceIdentity
    from ab_monitor.playback.transcode_process_control import TranscodeProcessHandle
    from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService

    source = tmp_path / "pts_gap.mkv"
    source.write_bytes(b"source media")
    spawned: list[list[str]] = []

    class CaptureControl:
        def spawn(self, key, command, *, authorize=lambda: None, decode=None):
            authorize()
            spawned.append(list(command))
            return TranscodeProcessHandle(key=key, pid=4242, generation=f"gen-{len(spawned)}")

        def poll(self, handle):
            return 0

        def wait(self, handle, timeout=None):
            return 0

        def stop(self, handle, *, authorize=lambda: None):
            return True

        def active_handles(self):
            return ()

    for multi in (False, True):
        settings = TranscodeConfiguration(
            transcode_dir=tmp_path / f"cache-{int(multi)}",
            static_dir=tmp_path / "static",
            ffmpeg_path="ffmpeg",
            transcode_segment_seconds=2,
            transcode_multi_variant=multi,
        )
        inputs = TranscodeInputs(
            video=lambda *_args: {"file": {"path": source, "name": source.name, "size": 12}},
            metadata=lambda _p: {"width": 1920, "height": 1080, "codec_name": "h264", "audio_codec": "aac"},
            duration=lambda _p: 1420.0,
            resolve_subtitle=lambda *_args: ("file", "", ""),
            subtitle_streams=lambda _p: [],
            font_bundle=lambda _p: tmp_path,
        )
        control = CaptureControl()
        service = TranscodeService(configuration=lambda s=settings: s, inputs=inputs, processes=control)
        try:
            service.start_transcode_payload({
                "bangumi_id": 1,
                "episode": 1,
                "profile_id": "auto" if multi else "p720",
            })
        finally:
            service.close()

    single_cmd, multi_cmd = spawned[0], spawned[1]
    assert "-af" in single_cmd and single_cmd[single_cmd.index("-af") + 1] == "aresample=async=1:first_pts=0"
    assert "-filter:a:0" in multi_cmd and multi_cmd[multi_cmd.index("-filter:a:0") + 1] == "aresample=async=1:first_pts=0"
    assert "-filter:a:1" in multi_cmd and multi_cmd[multi_cmd.index("-filter:a:1") + 1] == "aresample=async=1:first_pts=0"

    src_id = SourceIdentity.capture(
        source, width=1920, height=1080, duration=1420.0, fps="24000/1001", bit_depth=8, has_audio=True
    )
    enc = EncoderSettings(preset="superfast", threads=2, segment_seconds=2, runtime_build="f" * 64)
    ref = f"{src_id.fingerprint}:{'0' * 64}"
    cand = MeasuredRendition("hd_high", 1080, 3200.0, 42.0, "xpsnr-luma-7.1.5", ref, enc.fingerprint, ((0.0, 1.0),))
    recipe = QualityRecipe(src_id, enc, ref, (cand,), (RenditionEncoding("hd_high", 1080, 3200),), ("a" * 64,))
    adaptive_cmd = aligned_variant_command("ffmpeg", source, tmp_path / "adaptive", recipe, source=src_id)
    assert "-filter:a:0" in adaptive_cmd and adaptive_cmd[adaptive_cmd.index("-filter:a:0") + 1] == "aresample=async=1:first_pts=0"
