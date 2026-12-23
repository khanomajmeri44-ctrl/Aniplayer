"""Off-click source inspection must use actual validated metadata and stat."""
import json
import subprocess

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback.quality_jobs import QualityTarget
from ab_monitor.playback.quality_preparation import QualityRequestPreparation


class Probe:
    def __init__(self):
        self.data = {"format": {"duration": "120.0"}, "streams": [
            {"codec_type": "video", "width": 1920, "height": 1080, "pix_fmt": "yuv420p10le",
             "bits_per_raw_sample": "10", "avg_frame_rate": "24000/1001", "r_frame_rate": "24000/1001"},
            {"codec_type": "audio"}]}
        self.after = lambda: None
        self.calls = []

    def run(self, args, *, cwd, execution, timeout):
        execution.checkpoint()
        self.calls.append(args)
        self.after()
        return subprocess.CompletedProcess(args, 0, json.dumps(self.data).encode(), b"")


def kit(tmp_path):
    source = tmp_path / "source.mkv"
    source.write_bytes(b"source identity fixture")
    probe = Probe()
    preparation = QualityRequestPreparation(resolve=lambda target: source, runner=probe,
                                            ffprobe=lambda: "ffprobe", directory=tmp_path)
    return source, probe, preparation


def test_actual_probe_properties_bind_reference_and_low_to_hd_candidates(tmp_path):
    source, probe, preparation = kit(tmp_path)
    request = preparation.prepare(QualityTarget(4056, 2.0), ContextExternalExecution())
    assert request.path == source and request.source.fps == "24000/1001" and request.source.bit_depth == 10
    assert request.source.has_audio and request.stat_file is not None
    assert {row.height for row in request.encodings} == {360, 480, 720, 1080}
    assert {row.video_kbps for row in request.encodings} == {300, 500, 600, 900, 1500, 2400}
    assert len({row.id for row in request.encodings}) == 10
    assert probe.calls and str(source) in probe.calls[0]
    assert request.capture() == request.source


@pytest.mark.parametrize("damage", ["fps", "duration", "pix_fmt", "dimensions", "depth-mismatch"])
def test_missing_or_inconsistent_metadata_is_unknown_not_guessed(tmp_path, damage):
    _, probe, preparation = kit(tmp_path)
    video = probe.data["streams"][0]
    if damage == "fps":
        video["avg_frame_rate"] = video["r_frame_rate"] = "0/0"
    elif damage == "duration":
        probe.data["format"]["duration"] = "nan"
    elif damage == "pix_fmt":
        video["pix_fmt"] = "unknown format"
        video["bits_per_raw_sample"] = ""
    elif damage == "dimensions":
        video["height"] = 0
    else:
        video["bits_per_raw_sample"] = "8"
    with pytest.raises(ValueError):
        preparation.prepare(QualityTarget(4056, 2.0), ContextExternalExecution())


def test_source_replacement_during_probe_cannot_bind_old_observation(tmp_path):
    source, probe, preparation = kit(tmp_path)
    probe.after = lambda: source.write_bytes(b"different media now")
    with pytest.raises(InterruptedError, match="source"):
        preparation.prepare(QualityTarget(4056, 2.0), ContextExternalExecution())


def test_low_resolution_source_is_not_upscaled_to_satisfy_hd_label(tmp_path):
    _, probe, preparation = kit(tmp_path)
    probe.data["streams"][0]["height"] = 480
    probe.data["streams"][0]["width"] = 640
    request = preparation.prepare(QualityTarget(4056, 2.0), ContextExternalExecution())
    assert {row.height for row in request.encodings} == {360, 480}


def test_source_change_after_probe_cannot_bind_old_metadata_to_new_identity(tmp_path, monkeypatch):
    source, _, preparation = kit(tmp_path)
    calls = []
    def stat_file(path):
        calls.append(path)
        if len(calls) == 3:
            source.write_bytes(b"new media after the before-after check")
        return path.stat()
    monkeypatch.setattr(preparation.files, "stat", stat_file)
    request = preparation.prepare(QualityTarget(4056, 2.0), ContextExternalExecution())
    assert request.capture() != request.source


def test_replaced_version_is_rejected_before_spawning_a_probe(tmp_path):
    from ab_monitor.file_identity import media_file_version
    from ab_monitor.playback.files import media_version_token

    source, probe, preparation = kit(tmp_path)
    expected = media_version_token(media_file_version(source.stat()))
    source.write_bytes(b"new media not authorized by the earlier job")
    target = QualityTarget(27, 7, source_version=expected)
    with pytest.raises(InterruptedError, match="before probe"):
        preparation.prepare(target, ContextExternalExecution())
    assert not probe.calls


@pytest.mark.parametrize("missing_depth", [True, False])
def test_probe_errors_are_not_silently_measured_or_exposed(tmp_path, missing_depth):
    _, probe, preparation = kit(tmp_path)
    if missing_depth:
        probe.data["streams"][0].pop("pix_fmt")
    # FFprobe can return valid-looking JSON and exit 0 despite container/decoder errors.
    original = probe.run

    def damaged(*args, **kwargs):
        assert args[0][args[0].index("-v") + 1] == "error"
        result = original(*args, **kwargs)
        result.stderr = b"decoder reported corrupt samples in private-file"
        return result

    probe.run = damaged
    with pytest.raises(ValueError, match="媒体探测") as caught:
        preparation.prepare(QualityTarget(27, 7), ContextExternalExecution())
    assert "private-file" not in str(caught.value)
