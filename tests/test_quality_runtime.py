"""Actual runtime and Worker entry points for the off-click analysis owner."""
import time

import pytest
from ab_monitor.capabilities.external import external_execution
from ab_monitor.runtime.factory import build_runtime
from ab_monitor.worker import Worker
from runtime_test_support import publish_catalog_snapshot

from tests.test_runtime_factory_domain import _config


def test_actual_runtime_direct_stream_retains_foreground_until_response_closes(tmp_path):
    import os

    from ab_monitor.playback.quality_activity import ForegroundPlaybackActivity
    from runtime_test_support import graph_for

    runtime = build_runtime(_config(tmp_path), compatibility=False)
    try:
        graph = graph_for(runtime)
        path = graph.playback_activity.path
        with runtime.playback_sources.streaming_activity():
            os.utime(path, (1, 1))
            assert ForegroundPlaybackActivity(path).active()
        os.utime(path, (1, 1))
        assert not ForegroundPlaybackActivity(path).active()
    finally:
        runtime.close()


def test_runtime_foreground_selection_signals_other_processes_but_background_does_not(tmp_path):
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    try:
        path = tmp_path / "2.mkv"
        path.write_bytes(b"source fixture")
        from runtime_test_support import graph_for
        graph = graph_for(runtime)
        graph.settings.downloads_host = tmp_path
        publish_catalog_snapshot(runtime, {"items": [{"id": 4056,
            "local": {"paths": [str(tmp_path)], "files": [
                {"kind": "video", "completed": True, "episode": 2, "relative": path.name}]}}]})
        assert runtime.quality_jobs is not None
        activity = graph.playback_activity
        assert not activity.path.exists()
        with external_execution(lambda: None):
            assert runtime.web_playback.video(4056, 2.0, 0)["file"]["path"] == path
        assert not activity.path.exists()
        assert runtime.web_playback.video(4056, 2.0, 0)["file"]["path"] == path
        assert activity.path.is_file()
    finally:
        runtime.close()


def test_actual_worker_has_threaded_quality_policy_and_cooldown_predicate(tmp_path):
    worker = Worker(_config(tmp_path))
    try:
        spec = worker.execution_specs.require("quality_analysis")
        assert spec.mode == "threaded" and spec.priority_class == "batch"
        assert spec.admission is not None
        assert spec.admission({})
        assert not spec.admission({"retry_not_before": time.time() + 30})
        assert worker.runtime.quality_jobs is not None
    finally:
        worker.runtime.close()


def test_actual_worker_ticks_keep_one_analysis_and_stop_revokes_publication(tmp_path):
    from dataclasses import replace

    from ab_monitor.playback.quality_analysis import AnalysisRequest
    from ab_monitor.playback.quality_jobs import QualityTarget
    from runtime_test_support import jobs_for

    from tests.test_quality_analysis import ControlledMeasurement
    from tests.test_quality_recipes import identity, recipe

    worker = Worker(replace(_config(tmp_path), worker_concurrency=4))
    domain = worker.runtime.quality_jobs
    assert domain is not None
    path = tmp_path / "source.mkv"
    path.write_bytes(b"source identity fixture")
    request = AnalysisRequest(path, identity(path), recipe(identity(path)).encodings)
    meter = ControlledMeasurement(domain.analyzer.runner)
    meter.block = True
    domain.analyzer.measurement = meter
    domain.analyzer.reference = lambda source: recipe(source).reference
    domain.analyzer.settings = lambda: replace(recipe(request.source).settings, runtime_build='f' * 64)
    domain.prepare = lambda target, execution: request
    try:
        rows = [domain.enqueue(QualityTarget(4056, float(episode))) for episode in (1, 2, 3)]
        before = time.monotonic()
        worker.process_jobs()
        assert time.monotonic() - before < 0.5
        assert meter.started.wait(3)
        for _ in range(5):
            before = time.monotonic()
            worker.process_jobs()
            assert time.monotonic() - before < 0.5
        assert meter.calls == 1
        worker.stop_event.set()
        worker.job_dispatcher.stop()
        worker.job_dispatcher.join_idle(3)
        assert worker.job_dispatcher.inflight() == ()
        assert domain.analyzer.read(request) is None
        assert all(jobs_for(worker.runtime).get(row['id'])['status'] != 'succeeded' for row in rows)
    finally:
        meter.release.set()
        worker.job_dispatcher.stop()
        worker.job_dispatcher.join_idle(3)
        worker.runtime.close()


def test_real_runtime_job_resolves_source_probes_encodes_scores_and_persists(tmp_path):
    import json
    import shutil
    import subprocess

    import pytest
    from ab_monitor.playback.quality_jobs import QualityTarget
    from runtime_test_support import graph_for, jobs_for

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('actual FFmpeg unavailable; run isolated Linux gate')
    version = subprocess.run([ffmpeg, '-version'], capture_output=True, check=True).stdout
    if not version.startswith(b'ffmpeg version 7.1.5'):
        pytest.skip('actual production 7.1.5 required')
    source = tmp_path / '2.mkv'
    subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc2=size=640x360:rate=5:duration=3', '-f', 'lavfi', '-i',
                    'sine=frequency=440:sample_rate=48000:duration=3', '-c:v', 'ffv1',
                    '-pix_fmt', 'yuv420p10le', '-threads', '1', '-c:a', 'flac', str(source)],
                   capture_output=True, check=True, timeout=30)
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    try:
        graph = graph_for(runtime)
        graph.settings.downloads_host = tmp_path
        graph.settings.ffmpeg_path = ffmpeg
        graph.settings.ffprobe_path = shutil.which('ffprobe')
        publish_catalog_snapshot(runtime, {'items': [{'id': 4056,
            'local': {'paths': [str(tmp_path)], 'files': [
                {'kind': 'video', 'completed': True, 'episode': 2, 'relative': source.name}]}}]})
        domain = runtime.quality_jobs
        assert domain is not None
        queued = domain.enqueue(QualityTarget(4056, 2.0))
        domain.run_job(queued['id'])
        result = jobs_for(runtime).get(queued['id'])
        assert result['status'] == 'succeeded', result.get('error')
        assert result['result']['candidates'] > 0
        records = list((tmp_path / 'quality-analysis' / 'evidence').glob('*/evidence.json'))
        assert len(records) == 1
        evidence = json.loads(records[0].read_text())
        assert len(evidence['settings']['runtime_build']) == 64
        assert evidence['source']['bit_depth'] == 10 and evidence['source']['fps'] == '5/1'
        from ab_monitor.playback.quality_ladder import measurement_candidates

        # The coarse pass may prune dominated encodings. Prove the complete
        # cross-product of the surviving renditions and the three clip windows.
        grid = {row.id for row in measurement_candidates(evidence['source']['height'])}
        finalists = set(evidence['selection']['finalists'])
        assert evidence['source']['has_audio'] and evidence['complete']
        assert evidence['selection']['candidates'] == len(grid)
        assert finalists and finalists <= grid
        assert len(evidence['coverage']) == 3
        positions = {position for position, _ in evidence['coverage']}
        assert len(positions) == 3 and len(evidence['clips']) == len(finalists) * len(positions)
        assert {(c['id'], c['position']) for c in evidence['clips']} == {
            (name, start) for name in finalists for start in positions
        }
        for clip in evidence['clips']:
            assert clip['has_audio'] and clip['frames'] == 5 and clip['quality'] > 0
            assert clip['delivery_bytes'] > clip['segment_bytes'] > 0
        assert not graph.playback_activity.path.exists(), 'background analysis signaled itself as foreground'
        assert source.is_file() and not list((tmp_path / 'quality-analysis').glob('work-*'))
        # A separate Web process has no in-memory encoder observation or FPS.
        # It must recover the recipe off startup verification + guarded stat,
        # without re-running FFprobe/measurement on the click path.
        web = build_runtime(_config(tmp_path), compatibility=False)
        try:
            graph_for(web).settings.downloads_host = tmp_path
            assert web.catalog_snapshot.cached_snapshot() == runtime.catalog_snapshot.cached_snapshot()
            assert web.quality_jobs is not None
            def no_native_work(*_args, **_kwargs):
                raise AssertionError('foreground recipe read spawned native work')
            web.quality_jobs.analyzer.runner.run = no_native_work
            recovered = web.quality_jobs.read_recipe(QualityTarget(4056, 2.0))
            assert recovered is not None
            assert recovered.source.fps == '5/1' and recovered.source.bit_depth == 10
            assert recovered.settings.runtime_build == evidence['settings']['runtime_build']
            # Carry the actual Worker measurement into a new Web runtime's
            # native playback owner. Fixtures alone cannot prove this chain.
            status = web.transcode_playback.start_transcode_payload({
                'bangumi_id': 4056, 'episode': 2.0, 'file': 0,
                'profile_id': 'auto', 'client_id': 'measured-entry-check'})
            deadline = time.monotonic() + 15
            while status.get('status') not in {'ready', 'failed'} and time.monotonic() < deadline:
                time.sleep(0.05)
                status = web.transcode_playback.transcode_status_payload(status['key'], 'measured-entry-check')
            assert status['ready'] and status['status'] == 'ready', status
            assert status['quality']['measured']['status'] == 'measured'
            assert status['quality']['measured']['renditions']
            directory = graph_for(web).transcode_service.transcode_paths(status['key'])[0]
            for rendition in status['quality']['measured']['renditions']:
                playlist = directory / rendition['playlist']
                assert playlist.is_file() and '#EXT-X-ENDLIST' in playlist.read_text()
                actual = subprocess.run([shutil.which('ffprobe'), '-v', 'error', '-show_streams',
                    '-of', 'json', str(playlist)], check=True, capture_output=True, timeout=15)
                streams = json.loads(actual.stdout)['streams']
                assert any(s['codec_type'] == 'video' and s['height'] == rendition['height'] for s in streams)
                assert any(s['codec_type'] == 'audio' and s['codec_name'] == 'aac' for s in streams)
            assert web.transcode_playback.stop_transcode_payload({
                'key': status['key'], 'client_id': 'measured-entry-check'})['ok']
        finally:
            web.close()
    finally:
        runtime.close()


@pytest.mark.parametrize('fault', ['missing-filter', 'wrong-metric'])
def test_real_metric_failure_never_publishes_a_partial_runtime_recipe(tmp_path, fault, monkeypatch):
    import shutil
    import subprocess
    import sys

    from ab_monitor.playback.quality_jobs import QualityTarget
    from runtime_test_support import graph_for, jobs_for

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('actual FFmpeg unavailable; require isolated Linux metric failure gate')
    version = subprocess.run([ffmpeg, '-version'], capture_output=True, check=True).stdout
    if not version.startswith(b'ffmpeg version 7.1.5'):
        pytest.skip('actual production 7.1.5 required')
    source, wrapper, fault_log = tmp_path / '2.mkv', tmp_path / 'metric-ffmpeg', tmp_path / 'metric-failure.log'
    subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                    'testsrc2=size=640x360:rate=5:duration=3', '-c:v', 'ffv1', '-threads', '1', str(source)],
                   capture_output=True, check=True, timeout=30)
    replacement = 'unavailable_quality_filter=shortest=1' if fault == 'missing-filter' else 'ssim=shortest=1'
    # A transparent exec wrapper changes only the metric filter. Actual FFmpeg
    # still produces the error/alternate metric; the test never invents a score.
    wrapper.write_text('#!' + sys.executable + '\nimport os,sys\n'
        'args=sys.argv[1:]\n'
        'if "lavfi" not in args and any("xpsnr=shortest=1" in arg for arg in args):\n'
        f' args=[arg.replace("xpsnr=shortest=1",{replacement!r}) for arg in args]\n'
        f' fd=os.open({str(fault_log)!r},os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600);os.dup2(fd,2);os.close(fd)\n'
        f'os.execv({ffmpeg!r},[{ffmpeg!r},*args])\n')
    wrapper.chmod(0o700)
    # The measurement owner resolves its binary on assembly, before any
    # per-test graph mutation. Fail only the real clip, not the startup probe.
    monkeypatch.setenv("AB_MONITOR_QUALITY_FFMPEG", str(wrapper))
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    try:
        graph = graph_for(runtime)
        graph.settings.downloads_host = tmp_path
        graph.settings.ffmpeg_path, graph.settings.ffprobe_path = str(wrapper), shutil.which('ffprobe')
        publish_catalog_snapshot(runtime, {'items': [{'id': 4056,
            'local': {'paths': [str(tmp_path)], 'files': [
                {'kind': 'video', 'completed': True, 'episode': 2, 'relative': source.name}]}}]})
        domain = runtime.quality_jobs
        assert domain is not None
        queued = domain.enqueue(QualityTarget(4056, 2.0))
        domain.run_job(queued['id'])
        result = jobs_for(runtime).get(queued['id'])
        assert result['status'] == 'failed', result
        assert 'ValueError' in result['error']
        assert fault_log.is_file(), 'actual metric stage was not reached'
        observed = fault_log.read_text()
        assert ('No such filter' if fault == 'missing-filter' else 'SSIM Y:') in observed
        assert not list((tmp_path / 'quality-analysis').glob('evidence/*/evidence.json'))
        assert not list((tmp_path / 'quality-analysis').glob('work-*'))
        assert source.is_file()
    finally:
        runtime.close()


def test_worker_periodic_quality_schedule_enqueues_bounded_rotation_off_click(tmp_path):
    from runtime_test_support import graph_for, jobs_for

    worker = Worker(_config(tmp_path))
    try:
        graph = graph_for(worker.runtime)
        graph.settings.downloads_host = tmp_path
        worker.runtime.quality_jobs.analyzer.require_verified_runtime = False
        source = tmp_path / '2.mkv'
        source.write_bytes(b'catalogue scheduling fixture')
        worker.runtime.catalog_snapshot.latest_status = {'items': [{'id': 4056,
            'local': {'paths': [str(tmp_path)], 'files': [
                {'kind': 'video', 'completed': True, 'episode': 2, 'relative': source.name,
                 'mtime_ns': source.stat().st_mtime_ns}]}}]}
        worker.runtime.catalog_snapshot.latest_status_ts = time.time()
        worker.schedule_quality_analysis()
        rows = jobs_for(worker.runtime).find(lambda row: row.get('type') == 'quality_analysis')
        assert len(rows) == 1
        assert not graph.playback_activity.path.exists(), "background scheduling must never simulate a viewer"
        from ab_monitor.file_identity import media_file_version
        from ab_monitor.playback.files import media_version_token
        version = media_version_token(media_file_version(source.stat()))
        assert rows[0]['payload'] == {
            'bangumi_id': 4056, 'episode': 2.0, 'file_index': 0, 'source_version': version,
        }
        assert rows[0]['owner_id'] == 'system' and rows[0]['system_task']
        assert 'path' not in str(rows[0]['payload'])
        # The maintenance cadence is bounded: an immediate next tick cannot
        # create another persistent job or probe the media.
        worker.schedule_quality_analysis()
        assert len(jobs_for(worker.runtime).find(lambda row: row.get('type') == 'quality_analysis')) == 1
    finally:
        worker.runtime.close()


def test_worker_quality_and_ai_subtitle_domains_coexist_without_cross_type_submission(tmp_path):
    from ab_monitor.jobs import JobActor, JobSubmission
    worker = Worker(_config(tmp_path))
    try:
        assert worker.runtime.ai_subtitles is not None
        assert worker.runtime.quality_jobs is not None
        assert worker.runtime.jobs is not None
        assert worker.execution_specs.require('ai_subtitle').mode == 'threaded'
        assert worker.execution_specs.require('quality_analysis').mode == 'threaded'
        with pytest.raises(ValueError):
            worker.runtime.jobs.aisubs.submission.submit(
                JobSubmission('quality_analysis', 'wrong domain', JobActor.system()))
        with pytest.raises(ValueError):
            worker.runtime.quality_jobs.jobs.submission.submit(
                JobSubmission('ai_subtitle', 'wrong domain', JobActor.system()))
    finally:
        worker.runtime.close()


def test_runtime_stat_recipe_read_uses_authorized_selection_without_preparation(tmp_path):
    from dataclasses import replace

    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.playback.quality_analysis import AnalysisRequest
    from ab_monitor.playback.quality_jobs import QualityTarget
    from runtime_test_support import graph_for

    from tests.test_quality_recipes import identity, recipe

    runtime = build_runtime(_config(tmp_path), compatibility=False)
    domain = runtime.quality_jobs
    assert domain is not None
    path = tmp_path / '2.mkv'
    path.write_bytes(b'actual source identity fixture')
    graph = graph_for(runtime)
    graph.settings.downloads_host = tmp_path
    publish_catalog_snapshot(runtime, {'items': [{'id': 4056,
        'local': {'paths': [str(tmp_path)], 'files': [
            {'kind': 'video', 'completed': True, 'episode': 2, 'relative': path.name}]}}]})
    settings = replace(recipe(identity(path)).settings, runtime_build='f' * 64)
    row = recipe(identity(path), settings)
    request = AnalysisRequest(path, row.source, row.encodings)
    try:
        index = domain.analyzer.recipe_index
        assert index is not None
        domain.analyzer.settings = index.settings = lambda: settings
        domain.analyzer.reference = index.reference = lambda source: recipe(source, settings).reference
        domain.analyzer._recipe_store(request).publish(row, ContextExternalExecution())
        index.publish(path, row, ContextExternalExecution())
        def no_prepare(*_): raise AssertionError('foreground started native preparation')
        domain.prepare = no_prepare
        assert domain.read_recipe(QualityTarget(4056, 2.0)) == row
        assert runtime.transcode_playback.lifecycle.inputs.quality_recipe(path) == row
        from ab_monitor.playback.adaptive_playback import public_recipe
        from ab_monitor.runtime.compatibility import bind_compatibility
        from runtime_test_support import identity_for
        graph.media_probe.video_metadata = lambda path: {'duration': row.source.duration,
                                                        'height': row.source.height, 'width': row.source.width}
        presentation = bind_compatibility(graph, runtime.web_auth, identity_for(runtime), runtime.jobs.web)
        meta = presentation.video_meta(4056, 2.0, 0)
        assert meta['playback_profiles']['measured_recipe'] == public_recipe(row)
        assert meta['playback_profiles']['multi_variant_available'] is True
        with pytest.raises(ValueError):
            domain.read_recipe(QualityTarget(9999, 2.0))
        runtime.close()
        assert domain.read_recipe(QualityTarget(4056, 2.0)) is None
    finally:
        runtime.close()


def test_runtime_schedules_each_real_source_and_never_measures_the_replacement_by_index(tmp_path):
    from ab_monitor.file_identity import media_file_version
    from ab_monitor.playback.files import PlaybackSourceChanged, media_version_token
    from ab_monitor.playback.quality_jobs import QualityTarget
    from runtime_test_support import graph_for, jobs_for

    worker = Worker(_config(tmp_path))
    try:
        graph = graph_for(worker.runtime)
        graph.settings.downloads_host = tmp_path
        domain = worker.runtime.quality_jobs
        domain.analyzer.require_verified_runtime = False
        files = []
        for name in ("b.mkv", "a.mp4", "special.mkv"):
            path = tmp_path / name
            path.write_bytes(b"local synthetic file")
            files.append({"kind": "video", "completed": True, "episode": 2,
                          "relative": name, "name": name,
                          "episode_kind": "sp" if name.startswith("special") else "tv"})
        snapshot = {"items": [{"id": 4056, "local": {"paths": [str(tmp_path)], "files": files}}]}
        worker.runtime.catalog_snapshot.latest_status = snapshot
        worker.runtime.catalog_snapshot.latest_status_ts = time.time()
        jobs = jobs_for(worker.runtime)

        def queued():
            return [row for row in jobs.find(lambda j: j.get("type") == "quality_analysis") if row["status"] == "queued"]

        def token(name):
            return media_version_token(media_file_version((tmp_path / name).stat()))

        assert domain.schedule(snapshot, enqueue_limit=10)["enqueued"] == 2
        assert domain.schedule(snapshot)["status"] == "backlog"
        first = queued()
        versions = {j["payload"]["source_version"] for j in first}
        assert versions == {token("a.mp4"), token("b.mkv")}
        assert all("mkv" not in str(j["payload"]) and "path" not in j["payload"] for j in first)
        # Resolving the same version still works when a higher-priority file appears.
        pinned = QualityTarget.from_payload(next(j["payload"] for j in first if j["payload"]["file_index"] == 0))
        original = domain.resolve(pinned)
        new = tmp_path / "0.mkv"
        new.write_bytes(b"new entry in the same episode")
        files.append({"kind": "video", "completed": True, "episode": 2, "relative": new.name,
                      "name": new.name, "media_info": {"height": 2160}})
        # The catalogue owns immutable views keyed by publication timestamp.
        worker.runtime.catalog_snapshot.latest_status_ts += 1
        assert domain.resolve(QualityTarget(4056, 2)) == new
        assert domain.resolve(pinned) == original
        assert not graph.playback_activity.path.exists()
        original.write_bytes(b"replaced at the old path")
        with pytest.raises(PlaybackSourceChanged):
            domain.resolve(pinned)
        domain.prepare = lambda *_: (_ for _ in ()).throw(ValueError("bad source"))
        for job in first:
            domain.run_job(job["id"])
            assert jobs.get(job["id"])["status"] == "failed"
        assert domain.schedule(snapshot)["enqueued"] == 2
        pending = [QualityTarget.from_payload(row["payload"]) for row in queued()]
        assert all(t.source_version not in versions for t in pending)
        assert {t.episode_kind for t in pending} == {"sp", "tv"}
        assert not graph.playback_activity.path.exists()
        assert worker.runtime.web_playback.video(4056, 2.0, 0)["file"]["path"] == new
        assert graph.playback_activity.path.is_file()
    finally:
        worker.runtime.close()


def test_periodic_scheduler_does_not_build_a_queue_behind_the_single_encoder(tmp_path, monkeypatch):
    from runtime_test_support import graph_for, jobs_for

    worker = Worker(_config(tmp_path))
    try:
        graph = graph_for(worker.runtime)
        graph.settings.downloads_host = tmp_path
        domain = worker.runtime.quality_jobs
        domain.analyzer.require_verified_runtime = False
        files = []
        for index in (1, 2, 3, 4):
            path = tmp_path / f"clip{index}.mkv"
            path.write_bytes(b"catalogue scheduling fixture")
            files.append({"kind": "video", "completed": True, "episode": index, "relative": path.name,
                          "mtime_ns": path.stat().st_mtime_ns})
        snapshot = {"items": [{"id": 144, "local": {"paths": [str(tmp_path)], "files": files}}]}
        worker.runtime.catalog_snapshot.latest_status = snapshot
        worker.runtime.catalog_snapshot.latest_status_ts = time.time()
        calls = []
        def catalog():
            calls.append(True)
            return snapshot
        monkeypatch.setattr(worker.runtime.catalog_snapshot, "enriched_cached_snapshot", catalog)
        clock = [time.time()]
        monkeypatch.setattr("ab_monitor.worker.time", type("Clock", (), {"time": staticmethod(lambda: clock[0])}))
        def tick(seconds):
            clock[0] += seconds
            worker.schedule_quality_analysis()
            return jobs_for(worker.runtime).find(lambda row: row.get("type") == "quality_analysis",
                                                statuses=frozenset({"queued", "running"}))
        first = tick(0)
        assert len(first) == 1
        assert len(tick(149)) == 1
        assert len(tick(2)) == 1
        assert len(calls) == 1, "waiting for a busy slot should not traverse the catalog"
        claim = domain.jobs.execution.claim(first[0]["id"], "quality_analysis")
        assert claim.ok
        assert len(tick(301)) == 1
        assert len(calls) == 1
        domain.jobs.execution.complete(first[0]["id"], token=claim.token, message="finished")
        monkeypatch.setattr(domain.analyzer, "playback_active", lambda: True)
        assert not tick(20)
        assert len(calls) == 1
        monkeypatch.setattr(domain.analyzer, "playback_active", lambda: False)
        second = tick(20)
        assert len(second) == 1
        assert second[0]["payload"]["episode"] != first[0]["payload"]["episode"]
        assert len(calls) == 2
    finally:
        worker.runtime.close()
