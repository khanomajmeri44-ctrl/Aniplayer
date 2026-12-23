import hashlib
import inspect
import json
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.jobs import JobActor, JobSubmission
from ab_monitor.jobs.execution import ExecutionCanceled, ExecutionLost
from ab_monitor.playback.embedded import EmbeddedMediaService
from embedded_media_parity_scenarios import observations
from playback_inspection_parity import with_shared_inspection_request
from runtime_test_support import graph_for, jobs_for
from test_metadata_callers import config_for


def test_original_embedded_assets_and_font_bundle_except_declared_shared_probe_request(tmp_path):
    expected = json.loads((Path(__file__).parent / "fixtures/embedded_media_original.json").read_text())
    expected = with_shared_inspection_request(expected,
        "stream=index,codec_name,codec_type,extradata_size:stream_tags=language,title,filename,mimetype"
        ":stream_disposition=default,forced,hearing_impaired,visual_impaired,comment,descriptions")
    assert EmbeddedMediaService.__module__ == "ab_monitor.playback.embedded"
    assert observations(tmp_path) == expected


def test_fixed_font_bundle_driver_rejects_source_or_published_directory(tmp_path):
    import pytest
    from ab_monitor.media_storage import MediaStorageGuard

    source = tmp_path / "source.mkv"
    source.write_bytes(b"source")
    published = tmp_path / "published"
    published.mkdir()
    for invalid in [source, published]:
        with pytest.raises(ValueError):
            MediaStorageGuard().run_font_bundle(
                ["controlled", "-i", str(source), "-"], source, staging=invalid, timeout=0.05
            )
    assert source.read_bytes() == b"source" and published.is_dir()


def test_runtime_must_expose_actual_embedded_domain(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for

    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert isinstance(getattr(runtime, "embedded_media", None), EmbeddedMediaService)
    finally:
        runtime.close()


@pytest.mark.parametrize("phase", ["assets", "bundle"])
@pytest.mark.parametrize("interruption", ["cancel", "reclaim"])
@pytest.mark.parametrize("outcome", ["success", "error"])
def test_new_embedded_owner_rejects_actual_sqlite_stale_execution(tmp_path, monkeypatch, phase, interruption, outcome):
    rt = build_runtime(
        replace(config_for(tmp_path), legacy_module=Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py"),
        compatibility=False,
    )
    graph_for(rt).settings.downloads_host = tmp_path / "media"
    graph_for(rt).settings.static_dir = tmp_path / "static"
    graph_for(rt).settings.transcode_dir = tmp_path / "transcodes"
    from legacy_test_support import load_legacy_module
    core = load_legacy_module(Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py")
    owner = rt.embedded_media
    assert Path(core.__file__).resolve() == Path(__file__).resolve().parents[1] / "ab_bangumi_monitor.py"
    assert "self.embedded_media.embedded_subtitle_assets" in inspect.getsource(core.Monitor.embedded_subtitle_assets)
    assert "self.embedded_media.ensure_subtitle_font_bundle" in inspect.getsource(
        core.Monitor.ensure_subtitle_font_bundle
    )
    media = Path(owner.settings.downloads_host) / "video.mkv"
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(b"controlled-media")
    jobs = jobs_for(rt)
    actor = JobActor(user_id="owner")
    identifier = jobs.submit(JobSubmission(job_type="agent_search", title="embedded", actor=actor)).job["id"]
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    entered, release = threading.Event(), threading.Event()
    values = []
    errors = []

    def process(command, *args, **kwargs):
        entered.set()
        assert release.wait(10)
        if outcome == "error":
            raise OSError("late I/O failure")
        if phase == "assets":
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps({"streams": [dict(index=2, codec_type="subtitle", codec_name="ass")]}).encode(),
                b"",
            )
        target = Path(command[command.index("-dump_attachment:2") + 1])
        target.write_bytes(b"font")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    if phase == "assets":
        owner.probe = SimpleNamespace(run_probe=process)
    else:
        owner.ensure_media_file_path = lambda p: p
        owner.embedded_font_attachments = lambda p, **_options: [{"stream_index": 2, "name": "embedded.ttf", "size": 4}]
        monkeypatch.setattr(core.subprocess, "run", process)

    def execute():
        try:
            with external_execution(context.checkpoint, context.commit):
                values.append(
                    owner.embedded_subtitle_assets(media)
                    if phase == "assets"
                    else owner.ensure_subtitle_font_bundle(media)
                )
        except Exception as error:
            errors.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        assert entered.wait(5)
        if interruption == "cancel":
            jobs.job_action({"job_id": identifier, "action": "cancel"}, actor)
        else:
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
    finally:
        release.set()
        worker.join(5)
    try:
        assert not worker.is_alive()
        # This assertion deliberately checks actual original publication/return,
        # after a real SQLite cancel or new claim, not an artificial label.
        assert (
            not values
            and len(errors) == 1
            and isinstance(errors[0], ExecutionCanceled if interruption == "cancel" else ExecutionLost)
        ), {
            "returned": str(values),
            "errors": str(errors),
            "job_status": jobs.get(identifier)["status"],
            "font_markers": len(list(Path(owner.settings.transcode_dir).rglob(".complete.json"))),
        }
        assert media.read_bytes() == b"controlled-media"
        assert list(Path(owner.settings.transcode_dir).rglob(".complete.json")) == []
        assert list(Path(owner.settings.transcode_dir).rglob(".*.tmp")) == []
        assert (
            rt.repository.get_cache_entry("embedded_subtitles", core.video_cache_key(media) + ":subtitle-assets-v4")
            is None
        )
    finally:
        rt.close()


def test_cancellation_after_marker_write_preserves_existing_cache_directory(tmp_path, monkeypatch):
    import hashlib

    import ab_monitor.playback.embedded as module
    from ab_monitor.playback.font_rules import subtitle_font_catalog_stamp
    from ab_monitor.playback.rules import video_cache_key
    from embedded_media_parity_scenarios import make_owner

    media = tmp_path / "media/video.mkv"
    media.parent.mkdir()
    media.write_bytes(b"media")
    settings = SimpleNamespace(
        downloads_host=media.parent,
        static_dir=tmp_path / "static",
        transcode_dir=tmp_path / "transcodes",
        ffmpeg_path="controlled",
        ffprobe_path="controlled",
    )
    fonts = settings.static_dir / "fonts"
    fonts.mkdir(parents=True)
    key = hashlib.sha256(
        f"{video_cache_key(media)}\0{subtitle_font_catalog_stamp(fonts)}\0font-bundle-v3".encode()
    ).hexdigest()
    existing = settings.transcode_dir / "subtitle-fonts" / key
    existing.mkdir(parents=True)
    sentinel = existing / "historical-incomplete"
    sentinel.write_bytes(b"preserve-before-commit")
    owner = make_owner(settings, None)
    owner.embedded_font_attachments = lambda p, **_options: [{"stream_index": 2, "name": "font.ttf", "size": 4}]

    def render(command, **kwargs):
        Path(command[command.index("-dump_attachment:2") + 1]).write_bytes(b"font")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    active = [True]
    original = module.atomic_write_json

    def marker(path, value):
        original(path, value)
        active[0] = False

    def check():
        if not active[0]:
            raise InterruptedError("cancel after marker")

    monkeypatch.setattr(subprocess, "run", render)
    monkeypatch.setattr(module, "atomic_write_json", marker)
    with pytest.raises(InterruptedError), external_execution(check):
        owner.ensure_subtitle_font_bundle(media)
    assert sentinel.read_bytes() == b"preserve-before-commit"
    assert list((settings.transcode_dir / "subtitle-fonts").glob(".*.tmp")) == []


def test_failed_publication_and_failed_rollback_keep_only_old_cache_copy(tmp_path, monkeypatch):
    from embedded_media_parity_scenarios import make_owner

    settings = SimpleNamespace(
        downloads_host=tmp_path,
        static_dir=tmp_path / "static",
        transcode_dir=tmp_path / "transcodes",
        ffmpeg_path="controlled",
        ffprobe_path="controlled",
    )
    owner = make_owner(settings, None)
    directory = tmp_path / "historical"
    directory.mkdir()
    (directory / "keep").write_bytes(b"old-cache")
    staging = tmp_path / ".owned.random.tmp"
    staging.mkdir()
    (staging / ".complete.json").write_bytes(b"{}")
    retired = staging.with_suffix(".retired")
    original = Path.replace

    def replace_path(path, target):
        if path in {staging, retired}:
            raise OSError("injected publish and rollback failure")
        return original(path, target)

    monkeypatch.setattr(Path, "replace", replace_path)
    with pytest.raises(OSError):
        owner._publish(staging, directory)
    assert (retired / "keep").read_bytes() == b"old-cache"
    assert not staging.exists()


def test_canceled_waiter_leaves_process_lock_before_owner_finishes(tmp_path):
    from ab_monitor.services.locks import ProcessFileRLock
    from embedded_media_parity_scenarios import make_owner

    settings = SimpleNamespace(
        downloads_host=tmp_path,
        static_dir=tmp_path / "static",
        transcode_dir=tmp_path / "transcodes",
        ffmpeg_path="controlled",
        ffprobe_path="controlled",
    )
    owner = make_owner(settings, None)
    owner.process_locks = owner._process_lock
    key = "font-bundle:controlled"
    path = settings.transcode_dir / "subtitle-extraction-locks" / (hashlib.sha256(key.encode()).hexdigest() + ".lock")
    holder = ProcessFileRLock(path)
    entered, canceled, finished = threading.Event(), threading.Event(), threading.Event()
    errors = []

    def check():
        entered.set()
        if canceled.is_set():
            raise InterruptedError("waiter canceled")

    def wait():
        try:
            with external_execution(check), owner._hold(key):
                pytest.fail("waiter acquired a lock still owned by another execution")
        except BaseException as error:
            errors.append(error)
        finally:
            finished.set()

    holder.__enter__()
    waiter = threading.Thread(target=wait)
    waiter.start()
    try:
        assert entered.wait(2)
        canceled.set()
        assert finished.wait(0.8), "canceled waiter remained blocked in process lock"
    finally:
        holder.__exit__(None, None, None)
        waiter.join(3)
    assert not waiter.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], InterruptedError)


@pytest.mark.parametrize("suffix", [["outside.ttf"], ["-dump_attachment:3"], ["-i"]])
def test_fixed_font_driver_rejects_extra_outputs_before_launch(tmp_path, monkeypatch, suffix):
    from ab_monitor.media_storage import MediaStorageGuard

    media, staging = tmp_path / "source.mkv", tmp_path / ".owned.tmp"
    media.write_bytes(b"source")
    staging.mkdir()
    command = [
        "controlled",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-dump_attachment:2",
        str(staging / "att-002-font.ttf"),
        "-i",
        str(media),
        "-t",
        "0",
        "-f",
        "null",
        "-",
        *suffix,
    ]

    def forbidden(*args, **kwargs):
        pytest.fail("invalid output command reached subprocess")

    monkeypatch.setattr(subprocess, "run", forbidden)
    with pytest.raises(ValueError):
        MediaStorageGuard().run_font_bundle(command, media, staging=staging, timeout=0.2)
    assert media.read_bytes() == b"source" and staging.is_dir()


def test_historical_assets_hundred_reads_keep_extensions_and_write_nothing(tmp_path):
    from ab_monitor.playback.rules import video_cache_key

    rt = build_runtime(config_for(tmp_path), compatibility=False)
    graph_for(rt).settings.downloads_host = tmp_path / "media"
    media = graph_for(rt).settings.downloads_host / "video.mkv"
    media.parent.mkdir()
    media.write_bytes(b"media")
    key = video_cache_key(media) + ":subtitle-assets-v4"
    raw = {
        "subtitles": [{"id": "historical", "title": "简体", "codec": "ass", "future": {"v": 3}}],
        "fonts": [{"name": "font.ttf", "future": "keep"}],
        "future": [1, 2],
    }
    graph_for(rt).cache.set("embedded_subtitles", key, raw)
    before = rt.repository.get_cache_entry("embedded_subtitles", key)
    rt.embedded_media.probe = SimpleNamespace(run_probe=lambda *a, **k: pytest.fail("warm cache triggered ffprobe"))
    rt.embedded_media._save = lambda *a: pytest.fail("read wrote historical cache")
    try:
        for _ in range(100):
            value = rt.embedded_media.embedded_subtitle_assets(media)
            assert value["subtitles"][0]["future"] == {"v": 3}
            assert value["fonts"][0]["future"] == "keep"
            value["subtitles"][0]["title"] = "caller-local change"
        assert rt.repository.get_cache_entry("embedded_subtitles", key) == before
        assert media.read_bytes() == b"media"
    finally:
        rt.close()


def test_distinct_instances_share_font_generation_without_replacing_marker(tmp_path):
    from embedded_media_parity_scenarios import make_owner

    media = tmp_path / "media/video.mkv"
    media.parent.mkdir()
    media.write_bytes(b"media")
    settings = SimpleNamespace(
        downloads_host=media.parent,
        static_dir=tmp_path / "static",
        transcode_dir=tmp_path / "transcodes",
        ffmpeg_path="controlled",
        ffprobe_path="controlled",
    )
    entered, release = threading.Event(), threading.Event()
    calls, values, errors = [], [], []

    def render(command, source, *, staging, **kwargs):
        assert source == media
        calls.append(command)
        entered.set()
        assert release.wait(5)
        (staging / "att-002-font.ttf").write_bytes(b"font")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    owners = [make_owner(settings, None) for _ in range(2)]
    for owner in owners:
        owner.process_locks = owner._process_lock
        owner.commands = SimpleNamespace(run_font_bundle=render)
        owner.embedded_font_attachments = lambda p, **_options: [{"stream_index": 2, "name": "font.ttf", "size": 4}]

    def execute(owner):
        try:
            values.append(owner.ensure_subtitle_font_bundle(media))
        except BaseException as error:
            errors.append(error)

    first = threading.Thread(target=execute, args=(owners[0],))
    second = threading.Thread(target=execute, args=(owners[1],))
    first.start()
    try:
        assert entered.wait(3)
        second.start()
    finally:
        release.set()
        first.join(5)
        if second.ident is not None:
            second.join(5)
    assert not first.is_alive() and not second.is_alive() and not errors
    assert len(values) == 2 and values[0] == values[1] and len(calls) == 1
    directory = values[0]
    assert (directory / "att-002-font.ttf").read_bytes() == b"font"
    marker = directory / ".complete.json"
    historical = {"future": {"unknown": "preserve"}}
    marker.write_text(json.dumps(historical))
    assert owners[1].ensure_subtitle_font_bundle(media) == directory
    assert json.loads(marker.read_text()) == historical and len(calls) == 1
    assert list(directory.parent.glob(".*.tmp")) == []


def test_expired_font_driver_skips_late_launch_and_cleans_only_owned_stage(tmp_path, monkeypatch):
    from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang

    media, staging, sibling = tmp_path / "video.mkv", tmp_path / ".owned.tmp", tmp_path / ".sibling.tmp"
    media.write_bytes(b"source")
    staging.mkdir()
    sibling.mkdir()
    (sibling / "keep").write_bytes(b"other-execution")
    command = [
        "controlled",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-dump_attachment:2",
        str(staging / "att-002-font.ttf"),
        "-i",
        str(media),
        "-t",
        "0",
        "-f",
        "null",
        "-",
    ]
    release, finished = threading.Event(), threading.Event()
    original = threading.Thread
    calls = []

    class DelayedThread(original):
        def run(self):
            try:
                assert release.wait(3)
                super().run()
            finally:
                finished.set()

    def render(*args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(threading, "Thread", DelayedThread)
    monkeypatch.setattr(subprocess, "run", render)
    guard = MediaStorageGuard()
    try:
        with pytest.raises(MediaStorageHang):
            guard.run_font_bundle(command, media, staging=staging, timeout=0.03)
    finally:
        release.set()
        assert finished.wait(3)
    assert calls == [], "expired execution still launched FFmpeg"
    assert not staging.exists()
    assert media.read_bytes() == b"source"
    assert (sibling / "keep").read_bytes() == b"other-execution"


def test_standalone_embedded_domain_loads_current_source_without_old_core(tmp_path):
    import sys

    source = Path(__file__).resolve().parents[1]
    script = """
import json,sys
from pathlib import Path
from types import SimpleNamespace
import subprocess
from ab_monitor.playback import embedded
root=Path(sys.argv[1]); media=root/"video.mkv"; media.write_bytes(b"media")
assert Path(embedded.__file__).resolve()==Path(sys.argv[2])/"backend/ab_monitor/playback/embedded.py"
settings=embedded.EmbeddedMediaConfiguration(root,root/"static",root/"transcodes","controlled","controlled")
probe=SimpleNamespace(run_probe=lambda *a,**k: subprocess.CompletedProcess(a[0],0,b'{"streams":[{"index":2,"codec_type":"subtitle","codec_name":"ass"}]}',b""))
service=embedded.EmbeddedMediaService(configuration=lambda:settings,cache=None,ensure_media_file_path=lambda p:p,timestamp=lambda:"fixed",probe=probe)
value=service.embedded_subtitle_assets(media)
assert value["subtitles"][0]["codec"]=="ass" and value["fonts"]==[]
assert not {"ab_bangumi_monitor","ab_monitor_legacy_core"}.intersection(sys.modules)
print(json.dumps({"source":str(Path(embedded.__file__).resolve()),"subtitles":len(value["subtitles"])}))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), str(source)], capture_output=True, timeout=10, check=True
    )
    assert json.loads(result.stdout)["subtitles"] == 1


@pytest.mark.parametrize(
    "addition",
    [
        "class Monitor:\n    def embedded_subtitle_assets(self,path): return {'subtitles': [], 'fonts': []}\n",
        "Monitor.ensure_subtitle_font_bundle = unsafe\n",
        "def subtitle_language_label(value): return 'unknown'\n",
        "MAX_EMBEDDED_FONT_BYTES = 999999999999\n",
        "setattr(Monitor, 'embedded_font_attachments', unsafe)\n",
    ],
)
def test_embedded_gate_rejects_second_owner_or_replaced_rule(tmp_path, addition):
    import runpy

    root = Path(__file__).resolve().parents[1]
    gate = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    original = (root / "ab_bangumi_monitor.py").read_text()
    (tmp_path / "ab_bangumi_monitor.py").write_text(original + "\n" + addition)
    assert gate["embedded_ownership_violations"](tmp_path)


def test_embedded_capture_refuses_migrated_facade(tmp_path):
    import sys

    source = Path(__file__).resolve().parents[1]
    output = tmp_path / "must-not-exist.json"
    child = subprocess.run(
        [
            sys.executable,
            str(source / "tools/embedded_media_parity_capture.py"),
            "--source-root",
            str(source),
            "--output",
            str(output),
        ],
        capture_output=True,
        timeout=15,
    )
    assert child.returncode != 0 and b"Refuse migrated embedded" in child.stderr
    assert not output.exists()


def test_runtime_embedded_calls_bypass_old_facades_and_read_replaced_configuration(tmp_path, monkeypatch):
    import copy

    rt = build_runtime(config_for(tmp_path), compatibility=False)
    monitor = graph_for(rt)
    original = monitor.settings
    first = copy.copy(original)
    first.downloads_host = tmp_path / "first"
    first.ffprobe_path = "first-probe"
    second = copy.copy(original)
    second.downloads_host = tmp_path / "second"
    second.ffprobe_path = "second-probe"
    requests = []

    assert not hasattr(rt, "_monitor")
    assert rt.embedded_media is monitor.embedded_media
    assert type(rt.embedded_media).__module__ == "ab_monitor.playback.embedded"

    def probe(command, path, *, timeout):
        requests.append((command[0], path.parent.name, timeout))
        return subprocess.CompletedProcess(
            command, 0, b'{"streams":[{"index":2,"codec_type":"subtitle","codec_name":"ass"}]}', b""
        )

    rt.embedded_media.probe = SimpleNamespace(run_probe=probe)
    try:
        for config in (first, second):
            monitor.settings = config
            media = config.downloads_host / "video.mkv"
            media.parent.mkdir()
            media.write_bytes(b"media")
            result = rt.embedded_media.embedded_subtitle_streams(media)
            assert result[0]["codec"] == "ass" and result[0]["source"] == "embedded"
        assert requests == [("first-probe", "first", 15), ("second-probe", "second", 15)]
    finally:
        monitor.settings = original
        rt.close()


def test_real_synthetic_mkv_subtitles_and_font_attachment_are_preserved(tmp_path):
    import shutil

    from ab_monitor.playback.embedded import EmbeddedMediaConfiguration

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if ffmpeg is None or ffprobe is None:
        pytest.skip("real FFmpeg/ffprobe not installed")
    candidates = [
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
    ]
    font = next((path for path in candidates if path.is_file()), None)
    if font is None:
        pytest.skip("controlled system TrueType font unavailable")
    media = tmp_path / "synthetic.mkv"
    srt = tmp_path / "synthetic.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\ncontrolled subtitle\n")
    ass = tmp_path / "synthetic.ass"
    ass.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 64\nPlayResY: 64\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Default,Arial,14,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,1,1,1,1\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,controlled ASS\n"
    )
    subprocess.run(
        [
            ffmpeg,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=64x64:r=1:d=2",
            "-i",
            str(srt),
            "-i",
            str(ass),
            "-map",
            "0:v",
            "-map",
            "1:s",
            "-map",
            "2:s",
            "-c:v",
            "ffv1",
            "-c:s",
            "copy",
            "-attach",
            str(font),
            "-metadata:s:t:0",
            "mimetype=application/x-truetype-font",
            "-metadata:s:t:0",
            "filename=controlled.ttf",
            str(media),
        ],
        capture_output=True,
        timeout=20,
        check=True,
    )
    before = hashlib.sha256(media.read_bytes()).hexdigest()
    config = EmbeddedMediaConfiguration(tmp_path, tmp_path / "static", tmp_path / "transcodes", ffprobe, ffmpeg)
    owner = EmbeddedMediaService(
        configuration=lambda: config, cache=None, ensure_media_file_path=lambda p: p, timestamp=lambda: "controlled"
    )
    assets = owner.embedded_subtitle_assets(media)
    assert {row["codec"] for row in assets["subtitles"]} == {"ass", "subrip"}
    assert len(assets["fonts"]) == 1 and assets["fonts"][0]["size"] == font.stat().st_size
    bundle = owner.ensure_subtitle_font_bundle(media)
    extracted = list(bundle.glob("att-*-controlled.ttf"))
    assert len(extracted) == 1 and extracted[0].read_bytes() == font.read_bytes()
    assert (bundle / ".complete.json").is_file()
    assert hashlib.sha256(media.read_bytes()).hexdigest() == before
    proof = {
        "synthetic_only": True,
        "source_sha256": before,
        "font_sha256": hashlib.sha256(extracted[0].read_bytes()).hexdigest(),
        "codecs": sorted(row["codec"] for row in assets["subtitles"]),
    }
    root = Path(__file__).resolve().parents[1] / ".codex-test-results"
    root.mkdir(exist_ok=True)
    (root / "b32-real-mkv-proof.json").write_text(json.dumps(proof, indent=2) + "\n")


@pytest.mark.parametrize("expression", ["old.embedded_subtitle_assets", "getattr(old,'embedded_font_attachments')",
                                        "alias.ensure_subtitle_font_bundle"])
def test_composition_root_cannot_rebind_embedded_facade(tmp_path, expression):
    import runpy

    root = Path(__file__).resolve().parents[1]
    gate = runpy.run_path(str(root / "tools/check_legacy_boundaries.py"))
    source = ("def build_runtime():\n    legacy = load_legacy_module()\n    old = legacy.Monitor\n"
              "    alias = old\n    return " + expression + "\n")
    path = tmp_path / "backend/ab_monitor/integrations/legacy.py"
    violations = gate["find_violations"](path, tmp_path, source)
    assert any("old embedded binding" in message for message in violations), violations


def test_running_late_font_producer_removes_only_its_unpublished_outputs(tmp_path, monkeypatch):
    from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang

    media, staging, published = tmp_path / "video.mkv", tmp_path / ".owned.tmp", tmp_path / "published"
    media.write_bytes(b"source")
    staging.mkdir()
    published.mkdir()
    marker = published / ".complete.json"
    marker.write_bytes(b'{"historical":true}')
    target = staging / "att-002-font.ttf"
    command = ["controlled", "-nostdin", "-hide_banner", "-loglevel", "error",
               "-dump_attachment:2", str(target), "-i", str(media), "-t", "0", "-f", "null", "-"]
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = threading.Thread

    class ObservedThread(original):
        def run(self):
            try:
                super().run()
            finally:
                finished.set()

    def render(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        target.write_bytes(b"late-font")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(threading, "Thread", ObservedThread)
    monkeypatch.setattr(subprocess, "run", render)
    guard = MediaStorageGuard()
    try:
        with pytest.raises(MediaStorageHang):
            guard.run_font_bundle(command, media, staging=staging, timeout=0.05)
        assert entered.is_set()
        assert guard.check_blocked(media)
    finally:
        release.set()
        assert finished.wait(3)
    assert not staging.exists() and not guard.check_blocked(media)
    assert media.read_bytes() == b"source"
    assert marker.read_bytes() == b'{"historical":true}'
