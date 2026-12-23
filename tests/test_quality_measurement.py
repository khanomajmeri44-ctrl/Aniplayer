"""Measured delivery and quality evidence, including real FFmpeg 7.1 output."""
import hashlib
import json
import shutil
import subprocess
from contextlib import contextmanager

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback import quality_measurement as measurements
from ab_monitor.playback.quality_ladder import MAX_LADDER_LOSS_DB, measurement_candidates
from ab_monitor.playback.quality_measurement import (
    MAX_TEMPORARY_ENTRIES,
    Delivery,
    MeasurementPolicy,
    QualityMeasurement,
    _BudgetExecution,
    aggregate_quality,
    hls_delivery,
    parse_xpsnr,
)
from ab_monitor.playback.quality_process import QualityProcessRunner
from ab_monitor.playback.quality_recipes import EncoderSettings, RenditionEncoding, SourceIdentity


def source(path, duration=120.0, fps="24/1", has_audio=True):
    return SourceIdentity.capture(path, width=640, height=360, duration=duration,
                                  fps=fps, bit_depth=8, has_audio=has_audio)


def test_sample_basis_is_finite_shared_and_bound_to_actual_source(tmp_path):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"source identity")
    policy = MeasurementPolicy()
    original = source(path)
    coverage = policy.coverage(original)
    assert len(coverage) == 3
    assert all(0 <= start < start + length <= original.duration for start, length in coverage)
    assert all(coverage[i][0] + coverage[i][1] <= coverage[i + 1][0] for i in range(2))
    assert policy.reference(original).startswith(original.fingerprint + ":")
    assert policy.reference(original) != policy.reference(source(path, fps="25/1"))
    with pytest.raises(ValueError, match="short"):
        policy.coverage(source(path, duration=0.01))


@pytest.mark.parametrize("log", [b"", b"XPSNR y: nan", b"XPSNR y: inf", b"XPSNR y: 0.00", b"XPSNR y: -3"])
def test_missing_nonfinite_or_invalid_metric_never_becomes_a_score(log):
    with pytest.raises(ValueError, match="XPSNR"):
        parse_xpsnr(log)


def test_measurement_escalates_to_a_full_grid_and_serializes_the_loss_audit(tmp_path):
    path = tmp_path / "source.mkv"
    path.write_bytes(b"source identity")
    source = SourceIdentity.capture(path, width=1920, height=1080, duration=120.0,
                                    fps="24/1", bit_depth=8, has_audio=True)
    encodings = tuple(RenditionEncoding(f"p{index}", 1080, index * 100) for index in range(1, 11))
    directory = tmp_path / "owned"
    directory.mkdir()

    class Synthetic(QualityMeasurement):
        def __init__(self):
            super().__init__(ffmpeg="ffmpeg", ffprobe="ffprobe", runner=QualityProcessRunner())
            self.calls = 0

        def _run(self, args, **kwargs):
            return b"ffmpeg version 7.1.5"

        @contextmanager
        def _reference(self, path, source, settings, position, duration, pixel, index,
                       directory, control, hashes):
            reference = directory / f"ref-{index}.mkv"
            reference.write_bytes(b"reference")
            yield reference

        def _measure_encoding(self, path, source, settings, encoding, *, reference, frames,
                              position, duration, directory, control, hashes, decoder_args,
                              accelerated, index, label):
            self.calls += 1
            output = directory / label
            output.mkdir()
            (output / "index.m3u8").write_text("#EXTM3U\n#EXTINF:1,\nv-000.ts\n#EXT-X-ENDLIST\n")
            (output / "v-000.ts").write_bytes(b"ts")
            (output / "v-001.ts").write_bytes(b"ts")
            (directory / f"{label}-encode.log").write_bytes(b"log")
            (directory / f"{label}-metric.log").write_bytes(b"log")
            control.checkpoint()
            score = 20.0 + int(encoding.id[1:])
            delivery = Delivery(int(encoding.video_kbps * 1000 * duration / 8), 1, duration, "a" * 64)
            clip = {"id": encoding.id, "position": position, "frames": frames, "quality": score,
                    "has_audio": False, "delivery_bytes": delivery.bytes,
                    "segment_bytes": delivery.segment_bytes, "delivery_duration": delivery.duration,
                    "delivery_kbps": delivery.kbps, "delivery_sha256": delivery.digest}
            return score, delivery, clip

    meter = Synthetic()
    recipe = meter.measure(path, source, EncoderSettings(), encodings,
                           directory=directory, execution=ContextExternalExecution())
    assert meter.calls == 30  # ten coarse + ten finalists on each of two remaining clips
    assert tuple(row.id for row in recipe.encodings) == tuple(row.id for row in encodings)
    assert recipe.ladder == ('p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8', 'p10')
    evidence = json.loads((directory / "evidence.json").read_text())
    audit = evidence["ladder_audit"]
    assert audit["limit_db"] == MAX_LADDER_LOSS_DB
    assert audit["final"]["within_limit"] is True
    assert audit["final"]["max_loss_db"] <= MAX_LADDER_LOSS_DB
    assert audit["final"]["expanded"] is True and audit["final"]["full_frontier"] is False
    assert audit["finalist"]["basis"] == "full-grid-fallback"
    assert audit["grid_basis"] == "full-grid"
    assert audit["unmeasured_candidates"] == 0
    assert audit["claim"] == "full-candidate-grid-three-clip"
    # Real output layout: 30 clip directories + playlists/TS/logs exceed the
    # old 160-entry limit but fit the derived full-grid budget.
    assert len(list(directory.rglob("*"))) > 160


def test_full_grid_output_layout_fits_the_derived_temporary_entry_budget(tmp_path):
    work = tmp_path / "owned"
    work.mkdir()
    control = _BudgetExecution(ContextExternalExecution(), work)
    count = 0
    for clip in range(3):
        (work / f"ref-{clip}.mkv").touch()
        (work / f"ref-{clip}.log").touch()
        for row in measurement_candidates(1080):
            label = f"clip-{clip}-{row.id}"
            folder = work / label
            folder.mkdir()
            for name in ("index.m3u8", "v-000.ts", "v-001.ts"):
                (folder / name).touch()
            (work / f"{label}-encode.log").touch()
            (work / f"{label}-metric.log").touch()
            count += 1
            control.checkpoint()
    entries = len(list(work.rglob("*")))
    assert count == 30 and entries > 160 and entries <= MAX_TEMPORARY_ENTRIES

    oversized = tmp_path / "oversized"
    oversized.mkdir()
    for index in range(MAX_TEMPORARY_ENTRIES + 1):
        (oversized / f"entry-{index}").touch()
    with pytest.raises(ValueError, match="budget"):
        _BudgetExecution(ContextExternalExecution(), oversized).checkpoint()


def test_common_metric_aggregates_distortion_not_mean_decibels():
    assert parse_xpsnr(b"[Parsed_xpsnr_1] XPSNR y: 42.1234 u: 43.0 v: 44.0") == 42.1234
    assert aggregate_quality([(30.0, 1), (50.0, 1)]) == pytest.approx(32.9670862188)
    assert aggregate_quality([(30.0, 1), (50.0, 3)]) > aggregate_quality([(30.0, 1), (50.0, 1)])
    with pytest.raises(ValueError):
        aggregate_quality([(40.0, 0)])


def test_delivery_counts_audio_mux_segments_and_manifest_bytes_only(tmp_path):
    (tmp_path / "v-000.ts").write_bytes(b"video and AAC mux" * 100)
    playlist = tmp_path / "index.m3u8"
    playlist.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.000000,\nv-000.ts\n#EXT-X-ENDLIST\n")
    (tmp_path / "quality.log").write_bytes(b"not delivery" * 999)
    measured = hls_delivery(playlist)
    assert measured.duration == 2.0
    assert measured.bytes == playlist.stat().st_size + (tmp_path / "v-000.ts").stat().st_size
    assert measured.kbps == measured.bytes * 8 / 2000
    assert measured.digest == hashlib.sha256(playlist.read_bytes() + (tmp_path / "v-000.ts").read_bytes()).hexdigest()


@pytest.mark.parametrize("uri", ["../outside.ts", "/etc/passwd", "https://example.org/a.ts", "part.ts?token=secret"])
def test_delivery_rejects_external_or_unowned_outputs(tmp_path, uri):
    playlist = tmp_path / "index.m3u8"
    playlist.write_text(f"#EXTM3U\n#EXTINF:2,\n{uri}\n#EXT-X-ENDLIST\n")
    with pytest.raises(ValueError):
        hls_delivery(playlist)


def test_partial_and_symlink_delivery_is_never_complete(tmp_path):
    playlist = tmp_path / "index.m3u8"
    playlist.write_text("#EXTM3U\n#EXTINF:2,\na.ts\n")
    with pytest.raises(ValueError):
        hls_delivery(playlist)
    outside = tmp_path / "outside"
    outside.write_bytes(b"not owned segment")
    (tmp_path / "a.ts").symlink_to(outside)
    playlist.write_text("#EXTM3U\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST\n")
    with pytest.raises(ValueError):
        hls_delivery(playlist)


@pytest.mark.parametrize("has_audio", [True, False])
@pytest.mark.parametrize("bit_depth", [8, 10])
def test_real_ffmpeg_encodes_and_measures_complete_three_clip_delivery(tmp_path, monkeypatch, has_audio, bit_depth):
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        pytest.skip("real FFmpeg unavailable; no measurement evidence")
    version = subprocess.run([ffmpeg, "-version"], capture_output=True, check=True).stdout
    if not version.startswith(b"ffmpeg version 7.1.5"):
        pytest.skip("metric identity requires production FFmpeg 7.1.5; run isolated Linux gate")
    path = tmp_path / "synthetic.mkv"
    command = [ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=5:duration=3"]
    if has_audio:
        command += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3"]
    command += ["-c:v", "ffv1", "-threads", "1", "-pix_fmt", "yuv420p" if bit_depth == 8 else "yuv420p10le"]
    if has_audio:
        command += ["-c:a", "pcm_s16le"]
    subprocess.run([*command, str(path)], capture_output=True, check=True, timeout=30)
    identity = SourceIdentity.capture(path, width=640, height=360, duration=3.0, fps="5/1",
                                      has_audio=has_audio, bit_depth=bit_depth)
    runner = QualityProcessRunner()
    measurement = QualityMeasurement(ffmpeg=ffmpeg, ffprobe=ffprobe, runner=runner)
    work = tmp_path / "owned"
    work.mkdir()
    result = measurement.measure(path, identity, EncoderSettings(threads=1),
                                 (RenditionEncoding("low", 360, 200), RenditionEncoding("high", 360, 1000)),
                                 directory=work, execution=ContextExternalExecution())
    assert len(result.candidates) == 2
    assert all(row.measured_kbps > 0 and row.quality > 0 for row in result.candidates)
    assert all(row.coverage == measurement.policy.coverage(identity) for row in result.candidates)
    assert result.candidates[1].quality > result.candidates[0].quality
    assert result.evidence_hashes and len(result.evidence_hashes) >= 6
    evidence = json.loads((work / "evidence.json").read_text())
    assert evidence["complete"] is True and len(evidence["clips"]) == 6
    for clip in evidence["clips"]:
        assert clip["frames"] == 5
        assert clip["has_audio"] is has_audio
        assert clip["delivery_bytes"] > clip["segment_bytes"] > 0
        assert clip["delivery_kbps"] == pytest.approx(clip["delivery_bytes"] * 8 / clip["delivery_duration"] / 1000)
    for playlist in work.glob("clip-*/index.m3u8"):
        probe = subprocess.run([ffprobe, "-v", "error", "-show_streams", "-of", "json", str(playlist)],
                               capture_output=True, check=True, timeout=15)
        streams = json.loads(probe.stdout)["streams"]
        assert any(row["codec_type"] == "audio" for row in streams) is has_audio
        assert next(row for row in streams if row["codec_type"] == "video")["height"] == 360
    assert not list(work.rglob("*.mkv")) and len(list(work.glob("ref-*.log"))) == 3
    # Force the incomplete-file path on these small real fixtures. Both
    # methods must compare the same frames and deliver the same quality.
    monkeypatch.setattr(measurements, "REFERENCE_HEADROOM", measurements.MAX_TEMPORARY_BYTES - 1024)
    reread = tmp_path / "direct"
    reread.mkdir()
    second = measurement.measure(path, identity, result.settings, result.encodings,
                                 directory=reread, execution=ContextExternalExecution())
    direct = json.loads((reread / "evidence.json").read_text())
    assert not list(reread.rglob("*.mkv"))
    assert all(c["reference_input"] == "lossless" for c in evidence["clips"])
    assert all(c["reference_input"] == "source" for c in direct["clips"])
    assert second.reference == result.reference and second.ladder == result.ladder
    for a, b in zip(direct["clips"], evidence["clips"], strict=True):
        for key in ("position", "frames", "has_audio", "delivery_duration", "id"):
            assert a[key] == b[key]
        assert a["quality"] == pytest.approx(b["quality"], abs=0.001)
        assert a["delivery_kbps"] == pytest.approx(b["delivery_kbps"], rel=0.02)
    assert runner.close(__import__("time").monotonic() + 1)
