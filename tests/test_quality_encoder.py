"""Build changes invalidate recipes without running analysis on reads."""
import hashlib
import json
import subprocess

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution
from ab_monitor.playback.quality_encoder import QualityEncoderIdentity
from ab_monitor.playback.quality_recipes import EncoderSettings


class Probe:
    def __init__(self, path):
        self.path = path
        self.calls = 0
        self.after = lambda: None
        self.version = b"ffmpeg version 7.1.5 fixture build\nlibavcodec 61.19\n"
        # 2026-11-04: prime 用极小双输入测量确认 xpsnr; 默认具备,
        # 专项测试可模拟缺 filter(主线 ffmpeg 对未知 filter 可能仍以 0 退出)。
        self.metric_available = True
        self.metric_output = b"frame=2\nXPSNR y: 42.0\n"

    def run(self, command, **kwargs):
        self.calls += 1
        self.after()
        arguments = [str(value) for value in command]
        if "-version" in arguments:
            output = self.version
        elif any("xpsnr=shortest=1" in value for value in arguments):
            if self.metric_available:
                return subprocess.CompletedProcess(command, 0, self.metric_output, b"")
            return subprocess.CompletedProcess(command, 0, b"", b"Unknown filter 'xpsnr'.\n")
        else:
            output = hashlib.sha256(self.path.read_bytes()).hexdigest().encode()
        return subprocess.CompletedProcess(command, 0, output, b"")


def kit(tmp_path):
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"encoder build one fixture")
    probe = Probe(binary)
    identity = QualityEncoderIdentity(ffmpeg=lambda: str(binary), runner=probe,
                                      directory=tmp_path, policy=EncoderSettings)
    return binary, probe, identity


def test_lookup_does_not_probe_and_priming_binds_actual_binary_and_version(tmp_path):
    _, probe, identity = kit(tmp_path)
    unknown = identity.settings()
    assert unknown.runtime_build == "unverified" and probe.calls == 0
    identity.prime(ContextExternalExecution())
    current = identity.settings()
    assert len(current.runtime_build) == 64 and current.fingerprint != unknown.fingerprint
    assert identity.settings() == current and probe.calls == 3  # version + xpsnr filter probe + hash


def test_replaced_binary_invalidates_old_build_even_with_same_version_banner(tmp_path):
    binary, _, identity = kit(tmp_path)
    identity.prime(ContextExternalExecution())
    old = identity.settings()
    binary.write_bytes(b"encoder build two fixture")
    assert identity.settings().runtime_build == "unverified"
    identity.prime(ContextExternalExecution())
    assert identity.settings().runtime_build != old.runtime_build


def test_binary_change_during_prime_never_publishes_old_build_identity(tmp_path):
    binary, probe, identity = kit(tmp_path)
    probe.after = lambda: binary.write_bytes(b"replacement during actual probe")
    with pytest.raises(InterruptedError):
        identity.prime(ContextExternalExecution())
    assert identity.settings().runtime_build == "unverified"


def test_storage_guard_busy_on_encoder_stat_degrades_instead_of_breaking_reads(tmp_path):
    from ab_monitor.media_storage import MediaStorageBusy
    _, _, identity = kit(tmp_path)
    def busy(_path):
        raise MediaStorageBusy('storage busy')
    identity.files.stat = busy
    assert identity.settings().runtime_build == 'unverified'


def test_static_encoder_builds_above_64_mib_keep_a_real_streaming_identity(tmp_path):
    binary, _, identity = kit(tmp_path)
    with binary.open('r+b') as stream:
        stream.truncate(65 * 1024 * 1024)
    assert identity._binary()[0] == binary
    with binary.open('r+b') as stream:
        stream.truncate(257 * 1024 * 1024)
    with pytest.raises(ValueError, match='identity budget'):
        identity._binary()


def test_other_metric_runtime_is_unknown_instead_of_reusing_7_1_scores(tmp_path):
    _, probe, identity = kit(tmp_path)
    probe.version = b"ffmpeg version 9.0 fixture\n"
    with pytest.raises(ValueError, match=r"ffmpeg version 9\.0 fixture"):
        identity.prime(ContextExternalExecution())
    assert identity.settings().runtime_build == "unverified"


def test_prime_rejects_build_without_xpsnr_metric_filter(tmp_path):
    """主线 ffmpeg 版本串可伪造 7.1.5 但无 xpsnr patch: prime 必须拒绝,
    保持 unverified 让 schedule 不再入队必败任务(2026-11-04 生产止血)。"""
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"distro ffmpeg without xpsnr patch")
    probe = Probe(binary)
    probe.metric_available = False
    identity = QualityEncoderIdentity(ffmpeg=lambda: str(binary), runner=probe,
                                      directory=tmp_path, policy=EncoderSettings)
    with pytest.raises(ValueError, match=r"rc=0.*Unknown filter"):
        identity.prime(ContextExternalExecution())
    assert len(identity.settings().runtime_build) == 64
    assert identity.capable is False


def test_prime_keeps_the_existing_identity_for_the_same_binary(tmp_path):
    binary, probe, identity = kit(tmp_path)
    identity.prime(ContextExternalExecution())
    build = identity.settings().runtime_build
    # 旧版本(仅二进制哈希 + version 输出)必须继续命中既有 recipe 缓存;
    # 能力探测只做准入门槛, 其文本不进入身份。
    expected = hashlib.sha256(json.dumps([
        hashlib.sha256(binary.read_bytes()).hexdigest(),
        hashlib.sha256(probe.version).hexdigest(),
    ]).encode()).hexdigest()
    assert build == expected

    binary2 = tmp_path / "ffmpeg"
    binary2.write_bytes(b"encoder build one fixture")
    probe2 = Probe(binary2)
    probe2.metric_output = b"frame=2\nXPSNR y: 44.0\n"
    identity2 = QualityEncoderIdentity(ffmpeg=lambda: str(binary2), runner=probe2,
                                       directory=tmp_path, policy=EncoderSettings)
    identity2.prime(ContextExternalExecution())
    assert identity2.settings().runtime_build == build


@pytest.mark.parametrize("output", [
    b"", b"filter XPSNR exists", b"XPSNR y: inf", b"XPSNR y: nan", b"XPSNR y: 0",
    b"XPSNR y: 22\nXPSNR y: 28", b"SSIM Y:0.99999\n", b"Unknown filter\nXPSNR y: 33",
])
def test_probe_requires_one_finite_luma_score_even_on_exit_zero(tmp_path, output):
    _, probe, identity = kit(tmp_path)
    probe.metric_output = output
    with pytest.raises(ValueError, match='xpsnr'):
        identity.prime(ContextExternalExecution())
    assert not identity.capable
    assert len(identity.settings().runtime_build) == 64


def test_diagnostic_checks_both_binaries_and_real_metric_evidence(tmp_path, monkeypatch):
    from ab_monitor.playback.quality_probe import probe_command

    from tools.check_quality_ffmpeg import probe as diagnostic

    ffmpeg = tmp_path / 'ffmpeg'
    ffmpeg.write_bytes(b'executable')
    ffprobe = tmp_path / 'ffprobe'
    codes = {"probe": 0, "metric": 0}

    def run(command, **kwargs):
        if command == [str(ffmpeg), '-version']:
            return subprocess.CompletedProcess(command, 0, b'ffmpeg version 7.1.5', b'')
        if command == [str(ffprobe), '-version']:
            return subprocess.CompletedProcess(command, codes['probe'], b'ffprobe version 7.1.5', b'')
        assert command == probe_command(str(ffmpeg))
        return subprocess.CompletedProcess(command, codes['metric'], b'', b'[xpsnr] XPSNR y: 31.2 u: inf v: inf')

    monkeypatch.setattr(subprocess, 'run', run)
    assert diagnostic(str(ffmpeg), str(ffprobe))["ok"] is True
    for name, error in [('probe', 1), ('metric', -8)]:
        codes[name] = error
        assert diagnostic(str(ffmpeg), str(ffprobe))["ok"] is False
        codes[name] = 0
