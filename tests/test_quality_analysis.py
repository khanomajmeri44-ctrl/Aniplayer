"""Analysis admission, source/lease fencing and actual process cleanup."""
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.persistence.cache import SqliteCacheAdapter
from ab_monitor.playback.quality_analysis import AnalysisRequest, QualityAnalysisDeferred, QualityAnalysisService
from ab_monitor.playback.quality_envelope import MeasuredRendition
from ab_monitor.playback.quality_index import QualityRecipeIndex
from ab_monitor.playback.quality_jobs import QualityAnalysisJobs, QualityTarget
from ab_monitor.playback.quality_ladder import (
    MAX_LADDER_LOSS_DB,
    LadderPoint,
    LadderQualityLossError,
    measurement_candidates,
    select_ladder,
    select_ladder_audit,
)
from ab_monitor.playback.quality_process import QualityAnalysisBusy, QualityProcessRunner
from ab_monitor.playback.quality_recipes import EncoderSettings, QualityRecipeStore, RenditionEncoding, V2QualityRecipe
from ab_monitor.repositories.state import StateRepository

from tests.test_quality_recipes import identity, recipe


class ControlledMeasurement:
    """Boundary fixture: runs an actual owned process; scores are test fixtures."""
    def __init__(self, runner):
        self.runner = runner
        self.started = threading.Event()
        self.release = threading.Event()
        self.block = False
        self.after = lambda: None
        self.calls = 0
        self.command = [sys.executable, "-c", "print('actual process exited')"]

    def measure(self, path, source, settings, encodings, *, directory, execution):
        self.calls += 1
        self.started.set()
        if self.block:
            while not self.release.is_set():
                execution.checkpoint()
                execution.wait(0.01)
        result = self.runner.run(self.command,
                                 cwd=directory, execution=execution, timeout=2)
        assert result.returncode == 0
        self.after()
        (directory / "evidence.json").write_text(json.dumps({"test_fixture": True}))
        (directory / "metric.log").write_bytes(result.stdout)
        (directory / "temporary-media.ts").write_bytes(b"owned test media")
        return recipe(source, settings)


@pytest.fixture
def kit(tmp_path):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"source identity fixture")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    cache = SqliteCacheAdapter(repository)
    runner = QualityProcessRunner()
    meter = ControlledMeasurement(runner)
    active = threading.Event()
    settings = EncoderSettings()
    service = QualityAnalysisService(cache=cache, measurement=meter, runner=runner,
                                     directory=tmp_path / "analysis", settings=lambda: settings,
                                     reference=lambda source: recipe(source).reference,
                                     playback_active=active.is_set)
    request = AnalysisRequest(path=path, source=identity(path), encodings=recipe(identity(path)).encodings)
    yield path, cache, runner, meter, active, service, request
    service.close(time.monotonic() + 2)
    repository.engine.dispose()


def test_repeated_request_reuses_recipe_without_another_process_or_media_copy(kit):
    _, _, _, meter, _, service, request = kit
    first = service.run_one(request, ContextExternalExecution())
    assert service.run_one(request, ContextExternalExecution()) == first
    assert meter.calls == 1
    assert not list(service.directory.rglob("*.ts"))
    assert list(service.directory.rglob("evidence.json"))
    assert list(service.directory.rglob("metric.log"))


def test_active_playback_defers_analysis_before_measuring(kit):
    _, _, _, meter, active, service, request = kit
    active.set()
    with pytest.raises(QualityAnalysisDeferred):
        service.run_one(request, ContextExternalExecution())
    assert meter.calls == 0


def test_source_replaced_during_actual_process_cannot_publish(kit):
    path, _, _, meter, _, service, request = kit
    meter.after = lambda: path.write_bytes(b"new source after actual process")
    with pytest.raises(InterruptedError, match="source"):
        service.run_one(request, ContextExternalExecution())
    assert service.read(request) is None
    assert not list(service.directory.rglob("*.ts"))


def test_one_analysis_owner_across_concurrent_calls(kit):
    _, _, _, meter, _, service, request = kit
    meter.block = True
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(service.run_one, request, ContextExternalExecution())
        assert meter.started.wait(2)
        with pytest.raises(QualityAnalysisBusy):
            service.run_one(request, ContextExternalExecution())
        meter.release.set()
        assert future.result(3).source == request.source


def test_revoked_lease_never_publishes_and_removes_only_owned_temporary_media(kit):
    _, _, _, meter, _, service, request = kit
    revoked = threading.Event()
    meter.after = revoked.set

    class Lease:
        def checkpoint(self):
            if revoked.is_set():
                raise InterruptedError("lease lost")

        def wait(self, seconds):
            self.checkpoint()
            time.sleep(seconds)

        def commit(self, callback):
            self.checkpoint()
            callback()

    with pytest.raises(InterruptedError, match="lease"):
        service.run_one(request, Lease())
    assert service.read(request) is None
    assert not list(service.directory.rglob("*.ts"))


def test_close_revokes_whole_analysis_owner_and_fences_new_work(kit):
    _, _, _, meter, _, service, request = kit
    meter.block = True
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(service.run_one, request, ContextExternalExecution())
        assert meter.started.wait(2)
        assert service.close(time.monotonic() + 2)
        with pytest.raises(InterruptedError, match="stopping"):
            future.result(3)
    with pytest.raises(InterruptedError, match="stopping"):
        service.run_one(request, ContextExternalExecution())
    assert service.read(request) is None


def test_foreground_playback_preempts_actual_analysis_child_before_publication(kit, tmp_path):
    _, _, _, meter, active, service, request = kit
    marker = tmp_path / "actual-child.pid"
    meter.command = [sys.executable, "-c",
                     "import os,time;from pathlib import Path;"
                     f"Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(30)"]
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(service.run_one, request, ContextExternalExecution())
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists(), "actual analysis child never started"
        pid = int(marker.read_text())
        active.set()
        with pytest.raises(QualityAnalysisDeferred):
            future.result(3)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert service.read(request) is None


def test_close_kills_actual_analysis_child_and_waits_for_owner_cleanup(kit, tmp_path):
    _, _, _, meter, _, service, request = kit
    marker = tmp_path / "actual-child.pid"
    meter.command = [sys.executable, "-c",
                     "import os,time;from pathlib import Path;"
                     f"Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(30)"]
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(service.run_one, request, ContextExternalExecution())
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists(), "actual analysis child never started"
        pid = int(marker.read_text())
        assert service.close(time.monotonic() + 3)
        with pytest.raises(InterruptedError, match="stopping"):
            future.result(3)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert not list(service.directory.rglob("*.ts"))


def test_separate_analysis_services_share_one_native_slot(kit):
    _, cache, _, meter, _, service, request = kit
    runner = QualityProcessRunner()
    other_meter = ControlledMeasurement(runner)
    other = QualityAnalysisService(cache=cache, measurement=other_meter, runner=runner,
                                   directory=service.directory, settings=service.settings,
                                   reference=service.reference, playback_active=lambda: False)
    meter.block = True
    try:
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(service.run_one, request, ContextExternalExecution())
            assert meter.started.wait(2)
            try:
                with pytest.raises(QualityAnalysisBusy):
                    other.run_one(request, ContextExternalExecution())
                assert other_meter.calls == 0
            finally:
                meter.release.set()
            assert future.result(3).source == request.source
    finally:
        other.close(time.monotonic() + 2)


def test_runtime_cannot_measure_or_publish_an_unverified_encoder_build(kit):
    _, _, _, meter, _, service, request = kit
    service.require_verified_runtime = True
    with pytest.raises(ValueError, match="encoder build"):
        service.run_one(request, ContextExternalExecution())
    assert meter.calls == 0 and service.read(request) is None


def test_runtime_cannot_serve_a_recipe_without_current_encoder_verification(kit):
    _, _, _, _, _, service, request = kit
    service.run_one(request, ContextExternalExecution())
    service.require_verified_runtime = True
    assert service.read(request) is None


def test_completed_analysis_indexes_metadata_and_closed_owner_never_reads_cache(kit):
    from dataclasses import replace

    from ab_monitor.playback.quality_index import QualityRecipeIndex

    path, cache, runner, meter, _, original, request = kit
    settings = replace(EncoderSettings(), runtime_build='f' * 64)
    index = QualityRecipeIndex(cache=cache, settings=lambda: settings,
        reference=lambda source: recipe(source, settings).reference, stat_file=lambda target: target.stat())
    service = QualityAnalysisService(cache=cache, measurement=meter, runner=runner,
        directory=original.directory, settings=lambda: settings, reference=index.reference,
        playback_active=lambda: False, recipe_index=index, require_verified_runtime=True)
    try:
        first = service.run_one(request, ContextExternalExecution())
        assert index.read(path) == first
        assert service.read_path(path) == first
        assert meter.calls == 1
        assert service.close(time.monotonic() + 2)
        assert service.read_path(path) is None
        assert service.read(request) is None
    finally:
        service.close(time.monotonic() + 2)


def synthetic_ladder_recipe(source, settings, ladder):
    encodings = tuple(RenditionEncoding(f"p{index}", 1080, index * 100) for index in range(1, 11))
    reference = source.fingerprint + ":" + "b" * 64
    rows = tuple(MeasuredRendition(id=row.id, height=row.height, measured_kbps=float(row.video_kbps),
                                   quality=20.0 + index, metric="xpsnr-luma-7.1.5", reference=reference,
                                   encoding=settings.fingerprint,
                                   coverage=((0.0, 3.0), (10.0, 3.0), (20.0, 3.0)))
                 for index, row in enumerate(encodings, start=1))
    return encodings, rows, reference, V2QualityRecipe(
        source, settings, reference, rows, encodings, ("a" * 64,), ladder)


def test_cached_over_limit_v2_is_hidden_from_reads_and_scheduler(kit):
    path, cache, runner, meter, _, _, _ = kit
    source = identity(path)
    settings = replace(EncoderSettings(), runtime_build="f" * 64)
    encodings, _, reference, over = synthetic_ladder_recipe(
        source, settings, ("p1", "p2", "p3", "p4", "p5", "p10"))
    store = QualityRecipeStore(cache, current_source=lambda: source,
        current_encoding=lambda: settings.fingerprint, current_reference=lambda source: reference)
    index = QualityRecipeIndex(cache=cache, settings=lambda: settings, reference=lambda source: reference,
                               stat_file=lambda target: target.stat())
    execution = ContextExternalExecution()
    store.publish(over, execution)
    cache.set(index.namespace, index.key(path, settings.fingerprint), {'schema': 1, 'source': asdict(source)})
    service = QualityAnalysisService(cache=cache, measurement=meter, runner=runner,
                                     directory=path.parent / "cached-read", settings=lambda: settings,
                                     reference=lambda source: reference, playback_active=lambda: False,
                                     recipe_index=index)
    request = AnalysisRequest(path=path, source=source, encodings=encodings)
    assert service.read(request) is None
    assert service.read_path(path) is None
    domain = QualityAnalysisJobs(jobs=None, analyzer=service, prepare=None, resolve=lambda target: path,
                                 software_read_path=index.read)
    assert domain.read_recipe(QualityTarget(1, 1)) is None
    assert domain.read_software_source_recipe(path) is None

    selection = select_ladder_audit(
        [LadderPoint(f"p{index}", 1080, index * 100.0, 20.0 + index) for index in range(1, 11)],
        max_points=6, max_loss_db=MAX_LADDER_LOSS_DB, max_total_points=10)
    _, _, _, valid = synthetic_ladder_recipe(source, settings, selection.ids)
    store.publish(valid, execution)
    index.publish(path, valid, execution)
    assert service.read(request) == valid
    assert service.read_path(path) == valid
    assert domain.read_recipe(QualityTarget(1, 1)) == valid
    assert domain.read_software_source_recipe(path) == valid
    service.close(time.monotonic() + 2)


def test_publish_rejects_a_ladder_outside_the_bounded_selection(kit):
    path, cache, runner, _, _, _, _ = kit
    source = identity(path)
    settings = EncoderSettings()
    points = [LadderPoint(f"p{index}", 1080, index * 100.0, 20.0 + index) for index in range(1, 11)]
    assert select_ladder(points, max_points=6) == ("p1", "p2", "p3", "p4", "p5", "p10")
    encodings, _, _, measured = synthetic_ladder_recipe(
        source, settings, select_ladder(points, max_points=6))

    class OverLimit:
        calls = 0

        def measure(self, path, source, settings, encodings, *, directory, execution):
            self.calls += 1
            (directory / "evidence.json").write_text(json.dumps({"test_fixture": True}))
            (directory / "metric.log").write_bytes(b"metric")
            return measured

    meter = OverLimit()
    service = QualityAnalysisService(cache=cache, measurement=meter, runner=runner,
                                     directory=path.parent / "bounded-reject", settings=lambda: settings,
                                     reference=lambda source: measured.reference, playback_active=lambda: False)
    request = AnalysisRequest(path=path, source=source, encodings=encodings)
    with pytest.raises(LadderQualityLossError, match="bounded selection"):
        service.run_one(request, ContextExternalExecution())
    assert meter.calls == 1
    assert service._recipe_store(request).read(source, settings.fingerprint) is None
    service.close(time.monotonic() + 2)


def test_publish_accepts_and_caches_a_ladder_expanded_to_the_full_grid(kit):
    path, cache, runner, _, _, _, _ = kit
    source = identity(path)
    settings = EncoderSettings()
    points = [LadderPoint(f"p{index}", 1080, index * 100.0, 20.0 + index) for index in range(1, 11)]
    selection = select_ladder_audit(points, max_points=6, max_loss_db=MAX_LADDER_LOSS_DB,
                                    max_total_points=10)
    assert selection.within_limit and selection.expanded
    assert selection.ids == ('p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8', 'p10')
    encodings, _, _, measured = synthetic_ladder_recipe(source, settings, selection.ids)

    class Expanded:
        calls = 0

        def measure(self, path, source, settings, encodings, *, directory, execution):
            self.calls += 1
            (directory / "evidence.json").write_text(json.dumps({"test_fixture": True}))
            (directory / "metric.log").write_bytes(b"metric")
            return measured

    meter = Expanded()
    service = QualityAnalysisService(cache=cache, measurement=meter, runner=runner,
                                     directory=path.parent / "bounded-accept", settings=lambda: settings,
                                     reference=lambda source: measured.reference, playback_active=lambda: False)
    request = AnalysisRequest(path=path, source=source, encodings=encodings)
    first = service.run_one(request, ContextExternalExecution())
    second = service.run_one(request, ContextExternalExecution())
    assert first == second == measured
    assert meter.calls == 1
    assert first.ladder == selection.ids
    service.close(time.monotonic() + 2)


def test_two_stage_finalists_publish_then_hit_cache(kit):
    path, cache, runner, _, _, _, _ = kit
    source = identity(path)
    settings = EncoderSettings()
    candidates = measurement_candidates(1080)
    finalists = candidates[:6]
    reference = recipe(source, settings).reference
    rows = tuple(
        MeasuredRendition(id=row.id, height=row.height, measured_kbps=float(row.video_kbps),
                          quality=40.0 + index, metric="xpsnr-luma-7.1.5", reference=reference,
                          encoding=settings.fingerprint, coverage=((0.0, 3.0), (10.0, 3.0), (20.0, 3.0)))
        for index, row in enumerate(finalists))
    ladder = select_ladder(tuple(LadderPoint(row.id, row.height, row.measured_kbps, row.quality)
                                 for row in rows), max_points=6)
    measured = V2QualityRecipe(source, settings, reference, rows, finalists, ("a" * 64,), ladder)

    class TwoStage:
        calls = 0
        def measure(self, path, source, settings, encodings, *, directory, execution):
            self.calls += 1
            (directory / "evidence.json").write_text(json.dumps({"test_fixture": True}))
            (directory / "metric.log").write_bytes(b"metric")
            return measured

    meter = TwoStage()
    service = QualityAnalysisService(cache=cache, measurement=meter, runner=runner,
                                     directory=path.parent / "two-stage", settings=lambda: settings,
                                     reference=lambda source: reference, playback_active=lambda: False)
    request = AnalysisRequest(path=path, source=source, encodings=candidates)
    first = service.run_one(request, ContextExternalExecution())
    second = service.run_one(request, ContextExternalExecution())
    assert first.schema == 2 and first.encodings == finalists
    assert second == first and meter.calls == 1
    service.close(time.monotonic() + 2)
