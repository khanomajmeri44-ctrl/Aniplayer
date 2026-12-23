"""Decode policy is measured on original media; CPU evidence remains usable."""
import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback.adaptive_encoding import aligned_variant_command
from ab_monitor.playback.hardware_errors import HardwareDecodeError
from ab_monitor.playback.hardware_policy import DecodePlan
from ab_monitor.playback.quality_jobs import QualityAnalysisJobs, QualityTarget
from ab_monitor.playback.quality_measurement import MeasurementPolicy, QualityMeasurement
from ab_monitor.playback.quality_recipes import EncoderSettings, QualityRecipe

from tests.test_quality_jobs import item, kit, snapshot, video  # noqa: F401
from tests.test_quality_recipes import identity, recipe


def gpu():
    return DecodePlan('cuda', 'pci:0000:01:00.0', 'GPU-12345678-1234-1234-1234-123456789abc', '550.1')


def test_software_fingerprint_and_json_shape_remain_byte_compatible(tmp_path):
    settings = EncoderSettings()
    fields = dict(preset='superfast', audio_kbps=96, segment_seconds=2.0, threads=2, runtime_build='unverified')
    old_hash = hashlib.sha256(json.dumps({'schema': 'x264-main-auto-level-cfr-aac-hls-v2', **fields},
                                      sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    assert settings.fingerprint == old_hash
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'identity')
    row = recipe(identity(path))
    original = {'schema': 1, 'complete': True, **asdict(row)}
    original['settings'] = fields
    assert json.dumps(row.to_record()) == json.dumps(json.loads(json.dumps(original)))
    assert QualityRecipe.from_record(row.to_record()) == row


def test_gpu_settings_validated_roundtrip_identity_and_shared_command(tmp_path):
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'identity')
    cpu = replace(EncoderSettings(), runtime_build='f' * 64)
    settings = replace(cpu, decode=gpu())
    assert settings.fingerprint != cpu.fingerprint
    assert settings.fingerprint != replace(settings, decode=replace(gpu(), driver='560.0')).fingerprint
    row = recipe(identity(path), settings)
    assert QualityRecipe.from_record(row.to_record()) == row
    with pytest.raises(ValueError, match='decode'):
        replace(settings, decode={'backend': 'cuda'})
    record = row.to_record()
    record['settings']['decode']['uuid'] = 'wrong-device'
    with pytest.raises(ValueError):
        QualityRecipe.from_record(record)
    command = aligned_variant_command('ffmpeg', path, tmp_path, row, source=row.source, decode=gpu(), decoder_codec='h264')
    assert command.index('-hwaccel') < command.index('-i')
    assert command[command.index('-hwaccel') + 1] == 'cuda'
    assert command[command.index('-c:v') + 1] == 'h264_cuvid'
    assert command[command.index('-c:v:0') + 1] == 'libx264'
    assert '-hwaccel' not in aligned_variant_command('ffmpeg', path, tmp_path,
        recipe(row.source, cpu), source=row.source)
    with pytest.raises(ValueError, match='decode'):
        aligned_variant_command('ffmpeg', path, tmp_path, row, source=row.source, decode=DecodePlan())
    with pytest.raises(ValueError, match='decode'):
        aligned_variant_command('ffmpeg', path, tmp_path, recipe(row.source, cpu), source=row.source, decode=gpu())


def test_measurement_reference_binds_decode_policy_without_changing_software(tmp_path):
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'identity')
    src = identity(path)
    cpu, accelerated = MeasurementPolicy(), MeasurementPolicy(decode=gpu())
    assert cpu.reference(src) != accelerated.reference(src)
    assert accelerated.coverage(src) == cpu.coverage(src)


class Pipeline:
    """Controlled native boundary writes owned artifacts for the real measurement owner."""
    def __init__(self, error=None, error_code=1):
        self.commands = []
        self.error = error
        self.error_code = error_code

    def run(self, args, *, cwd, execution, timeout, decode=None):
        execution.checkpoint()
        self.commands.append((args, decode))
        if args[-1] == '-version':
            return SimpleNamespace(returncode=0, stdout=b'ffmpeg version 7.1.5', stderr=b'')
        if args[0] == 'ffprobe':
            return SimpleNamespace(returncode=0, stdout=b'{"streams":[{"codec_name":"h264"}]}', stderr=b'nonfatal probe diagnostic')
        if '-hwaccel' in args and self.error:
            return SimpleNamespace(returncode=self.error_code, stdout=b'', stderr=self.error)
        if args[-1].endswith('.m3u8'):
            playlist = Path(args[-1])
            (playlist.parent / 'v-000.ts').write_bytes(b'muxed av')
            playlist.write_text('#EXTM3U\n#EXTINF:3,\nv-000.ts\n#EXT-X-ENDLIST\n')
        elif args[-1].endswith('.mkv'):
            Path(args[-1]).write_bytes(b'reference')
        return SimpleNamespace(returncode=0, stdout=b'frame=72\nXPSNR y: 42.0', stderr=b'')


def test_gpu_measurement_decodes_original_source_against_cpu_reference(tmp_path):
    path = tmp_path / 'original.mkv'
    path.write_bytes(b'original')
    src = replace(identity(path), fps='24/1')
    settings = replace(EncoderSettings(), decode=gpu())
    runner = Pipeline()
    meter = QualityMeasurement(ffmpeg='ffmpeg', ffprobe='ffprobe', runner=runner)
    directory = tmp_path / 'owned'
    directory.mkdir()
    row = meter.measure(path, src, settings, recipe(src).encodings,
                        directory=directory, execution=ContextExternalExecution())
    encodes = [(args, plan) for args, plan in runner.commands if args[-1].endswith('.m3u8')]
    assert len(encodes) == 6
    for args, plan in encodes:
        assert args[args.index('-i') + 1] == str(path)
        assert args.index('-hwaccel') < args.index('-i')
        assert plan == gpu()
        assert '-ss' in args and '-t' in args
        assert 'setpts=PTS-STARTPTS,fps=24/1,scale=' in args[args.index('-vf') + 1]
        assert args[args.index('-c:v') + 1] == 'h264_cuvid'
        assert args.index('-c:v') < args.index('-i')
        assert args[max(i for i, value in enumerate(args) if value == '-c:v') + 1] == 'libx264'
    assert all(plan is None and '-hwaccel' not in args for args, plan in runner.commands if '-c:v' in args and 'ffv1' in args)
    assert row.reference == MeasurementPolicy(decode=gpu()).reference(src)
    assert row.settings == settings
    assert QualityRecipe.from_record(row.to_record()) == row


@pytest.mark.parametrize('failure,expected', [(b'Cannot load libcuda.so.1', 'driver_unavailable'),
                                             (b'codec not supported on this GPU', 'unsupported_format'),
                                             (b'No space left on device', None)])
def test_hardware_measurement_failure_is_classified_once_without_cpu_relabel(tmp_path, failure, expected):
    path = tmp_path / 'original.mkv'
    path.write_bytes(b'original')
    src = replace(identity(path), fps='24/1')
    runner = Pipeline(error=failure)
    failures = []
    meter = QualityMeasurement(ffmpeg='ffmpeg', ffprobe='ffprobe', runner=runner,
                              hardware_failed=lambda plan, reason, capability: failures.append((plan, reason, capability)))
    directory = tmp_path / 'owned'
    directory.mkdir()
    with pytest.raises(HardwareDecodeError if expected else ValueError):
        meter.measure(path, src, replace(EncoderSettings(), decode=gpu()), recipe(src).encodings,
                      directory=directory, execution=ContextExternalExecution())
    assert failures == ([(gpu(), expected, src.fingerprint)] if expected else [])
    assert len([args for args, _ in runner.commands if args[-1].endswith('.m3u8')]) == 1
    assert not (directory / 'evidence.json').exists()


def test_success_exit_with_hardware_error_cannot_publish_gpu_evidence(tmp_path):
    path = tmp_path / 'original.mkv'
    path.write_bytes(b'original')
    src = replace(identity(path), fps='24/1')
    meter = QualityMeasurement(ffmpeg='ffmpeg', ffprobe='ffprobe',
                               runner=Pipeline(error=b'CUDA_ERROR_NO_DEVICE', error_code=0))
    directory = tmp_path / 'owned'
    directory.mkdir()
    with pytest.raises(HardwareDecodeError):
        meter.measure(path, src, replace(EncoderSettings(), decode=gpu()), recipe(src).encodings,
                      directory=directory, execution=ContextExternalExecution())
    assert not (directory / 'evidence.json').exists()


def test_foreground_can_read_cpu_while_scheduler_still_sees_missing_gpu(tmp_path):
    path = tmp_path / 'source.mkv'
    path.write_bytes(b'identity')
    cpu = recipe(identity(path))
    preferred = {'value': None}
    analyzer = SimpleNamespace(read_path=lambda _: preferred['value'])
    domain = QualityAnalysisJobs(jobs=None, analyzer=analyzer, prepare=None, resolve=lambda _: path,
                                 software_read_path=lambda _: cpu)
    assert domain.read_source_recipe(path) == cpu
    assert domain.read_software_source_recipe(path) == cpu
    assert domain.read_recipe(QualityTarget(1, 1)) is None
    accelerated = recipe(cpu.source, replace(cpu.settings, decode=gpu()))
    preferred['value'] = accelerated
    assert domain.read_source_recipe(path) == accelerated
    assert domain.read_software_source_recipe(path) == cpu
    domain._closed.set()
    assert domain.read_source_recipe(path) is None
    assert domain.read_software_source_recipe(path) is None


def test_composed_runtime_reads_software_during_gpu_analysis_and_fences_selection(tmp_path):
    from ab_monitor.persistence.cache import SqliteCacheAdapter
    from ab_monitor.playback.quality_recipes import QualityRecipeStore
    from ab_monitor.playback.sources import PlaybackSourcesService
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.runtime.quality import build_quality_runtime

    path = tmp_path / 'source.mkv'
    path.write_bytes(b'original')
    executable = tmp_path / 'ffmpeg'
    # Startup verification requires real-shaped, finite luma evidence.
    executable.write_text('#!/bin/sh\n'
                          'if [ "$1" = "-hide_banner" ]; then echo "XPSNR  y: 31.5  u: inf  v: inf"; exit 0; fi\n'
                          'echo "ffmpeg version 7.1.5"\n')
    executable.chmod(0o700)
    selected = {'plan': DecodePlan(), 'blocked': set()}
    class Hardware:
        def plan(self, capability=''):
            return DecodePlan() if capability in selected['blocked'] else selected['plan']
        def failed(self, *_):
            raise AssertionError('read path performed hardware failure reporting')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    cache = SqliteCacheAdapter(repository)
    settings = SimpleNamespace(ffmpeg_path=executable, ffprobe_path='ffprobe', transcode_preset='superfast',
                               transcode_threads=2, transcode_segment_seconds=2)
    def unexpected(*_args, **_kwargs):
        raise AssertionError("background quality selection refreshed the catalogue or marked a viewer")

    sources = PlaybackSourcesService(
        configuration=lambda: SimpleNamespace(downloads_host=tmp_path, path_aliases={}),
        status=lambda identifier: {"id": identifier, "local": {"paths": [str(tmp_path)], "files": [
            {"kind": "video", "completed": True, "episode": 1, "relative": path.name},
        ]}},
        refresh=unexpected, validator=lambda _: False, foreground_activity=unexpected,
    )
    domain = build_quality_runtime(root=tmp_path, settings=settings, cache=cache, jobs=None, sources=sources,
                                  activity=SimpleNamespace(active=lambda: False), hardware=Hardware())
    src = identity(path)
    def publish(index):
        row = recipe(src, index.settings())
        reference = index.reference(src)
        row = replace(row, reference=reference,
                      candidates=tuple(replace(candidate, reference=reference) for candidate in row.candidates))
        store = QualityRecipeStore(cache, current_source=lambda: src,
                                   current_encoding=lambda: row.settings.fingerprint,
                                   current_reference=index.reference)
        store.publish(row, ContextExternalExecution())
        index.publish(path, row, ContextExternalExecution())
        return row
    try:
        index = domain.analyzer.recipe_index
        cpu = publish(index)
        assert cpu.settings.runtime_build != 'unverified'
        assert domain.read_source_recipe(path) == cpu
        selected['plan'] = gpu()
        assert domain.read_source_recipe(path) == cpu
        assert domain.read_recipe(QualityTarget(1, 1)) is None
        accelerated = publish(index)
        assert accelerated.settings.decode == gpu()
        assert domain.read_source_recipe(path) == accelerated
        assert domain.read_software_source_recipe(path) == cpu
        selected['blocked'].add(src.fingerprint)
        assert domain.read_source_recipe(path) == cpu
        assert domain.read_recipe(QualityTarget(1, 1)) is None
        selected['blocked'].clear()
        selected['plan'] = replace(gpu(), driver='560.0')
        assert domain.read_source_recipe(path) == cpu
        selected['plan'] = DecodePlan()
        assert domain.read_source_recipe(path) == cpu
        assert domain.read_recipe(QualityTarget(1, 1)) == cpu
    finally:
        domain.close()
        repository.engine.dispose()


def test_hardware_analysis_failure_uses_existing_source_cooldown_and_no_retry(kit):  # noqa: F811
    jobs, domain, meter, _, _, path = kit
    domain.resolve = lambda target: path
    domain.analyzer.settings = lambda: replace(EncoderSettings(), decode=gpu())
    def failed():
        raise HardwareDecodeError('unsupported_format')
    meter.after = failed
    target = QualityTarget(4056, 2.0)
    queued = domain.enqueue(target)
    domain.run_job(queued['id'])
    assert jobs.get(queued['id'])['status'] == 'failed'
    assert meter.calls == 1
    assert domain.schedule(snapshot(item(4056, video(2)))) == {
        'checked': 1, 'measured': 0, 'cooling': 1, 'enqueued': 0}
    assert domain.read_recipe(target) is None
    assert not list(domain.analyzer.directory.glob('evidence/*/evidence.json'))


@pytest.mark.parametrize("accelerated", [False, True])
@pytest.mark.parametrize("clipped", [False, True])
def test_reference_storage_is_bounded_by_one_window_and_capped_files_never_feed_measurement(
        tmp_path, accelerated, clipped):
    path = tmp_path / 'original.mkv'
    path.write_bytes(b'owned source')
    src = replace(identity(path), fps='24/1', width=3840, height=2160, bit_depth=10)
    settings = EncoderSettings(decode=gpu() if accelerated else DecodePlan())
    directory = tmp_path / 'owned'
    directory.mkdir()

    class Observed(Pipeline):
        windows = 0

        def run(self, args, *, cwd, execution, timeout, decode=None):
            res = super().run(args, cwd=cwd, execution=execution, timeout=timeout, decode=decode)
            if '-fs' in args:
                self.windows += 1
                ref = Path(args[-1])
                assert ref.is_relative_to(directory)
                assert list(directory.rglob('*.mkv')) == [ref]
                limit = int(args[args.index('-fs') + 1])
                assert 160 * 1024**2 < limit < 512 * 1024**2
                # FFmpeg can exit successfully with only part of the video stream.
                with ref.open('r+b') as f:
                    f.truncate(limit + 4096 if clipped else 160 * 1024**2)
            elif '-lavfi' in args:
                second = [args[i + 1] for i, arg in enumerate(args) if arg == '-i'][1]
                assert (second == str(path)) is clipped
                assert ('-ss' in args) is clipped
                assert '-hwaccel' not in args and decode is None
                assert bool(list(directory.rglob('*.mkv'))) is not clipped
            elif args[-1].endswith('.m3u8'):
                assert (args[args.index('-i') + 1] == str(path)) is (clipped or accelerated)
                assert ('-hwaccel' in args) is accelerated and (decode is not None) is accelerated
            return res

    runner = Observed()
    meter = QualityMeasurement(ffmpeg='ffmpeg', ffprobe='ffprobe', runner=runner)
    row = meter.measure(path, src, settings, recipe(src).encodings,
                        directory=directory, execution=ContextExternalExecution())
    assert runner.windows == 3 and not list(directory.rglob('*.mkv'))
    assert len(list(directory.glob("ref-*.log"))) == 3
    assert path.read_bytes() == b'owned source' and row.source == src
    audit = json.loads((directory / "evidence.json").read_text())
    assert len(audit["clips"]) == 6
    assert all(c["reference_input"] == ("source" if clipped else "lossless") for c in audit["clips"])


@pytest.mark.parametrize("broken", ["empty", "file-error", "interrupted", "incomplete", "short-delivery"])
def test_reference_failure_or_interruption_never_publishes_a_partial_recipe(tmp_path, broken):
    path = tmp_path / "original.mkv"
    path.write_bytes(b'original')
    src = replace(identity(path), fps='24/1')
    directory = tmp_path / 'owned'
    directory.mkdir()

    class Broken(Pipeline):
        def run(self, args, *, cwd, execution, timeout, decode=None):
            result = super().run(args, cwd=cwd, execution=execution, timeout=timeout, decode=decode)
            if '-fs' in args:
                if broken == "file-error":
                    result.returncode = 1
                elif broken == "interrupted":
                    raise InterruptedError("canceled")
                else:
                    with Path(args[-1]).open("r+b") as f:
                        f.truncate(0 if broken == "empty" else int(args[args.index('-fs') + 1]))
            if broken == "incomplete" and '-lavfi' in args:
                result.stdout = b'frame=71\nXPSNR y: 42.0'
            if broken == "short-delivery" and args[-1].endswith(".m3u8"):
                playlist = Path(args[-1])
                playlist.write_text(playlist.read_text().replace('EXTINF:3,', 'EXTINF:1,'))
            return result

    runner = Broken()
    meter = QualityMeasurement(ffmpeg='ffmpeg', ffprobe='ffprobe', runner=runner)
    with pytest.raises(InterruptedError if broken == "interrupted" else ValueError):
        meter.measure(path, src, EncoderSettings(), recipe(src).encodings,
                      directory=directory, execution=ContextExternalExecution())
    assert not (directory / "evidence.json").exists()
    assert not list(directory.rglob("*.mkv")) and path.read_bytes() == b'original'
