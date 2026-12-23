"""Exercise measured playback through the actual lifecycle entry, without fake media."""
from dataclasses import replace

import pytest
from ab_monitor.playback.adaptive_playback import adaptive_playback
from ab_monitor.playback.quality_recipes import SourceIdentity
from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService
from test_adaptive_encoding import fixture_recipe


class LaunchBoundary(RuntimeError):
    pass


@pytest.fixture
def kit(tmp_path):
    source = tmp_path / 'source.mkv'
    source.write_bytes(b'identity fixture; not playable media')
    base = fixture_recipe(source)
    identity = SourceIdentity.capture(source, width=1920, height=1080, duration=120,
                                     fps='60/1', bit_depth=8, has_audio=False)
    reference = identity.fingerprint + ':' + base.reference[65:]
    recipe = replace(base, source=identity, reference=reference,
                     candidates=tuple(replace(row, reference=reference) for row in base.candidates))
    current = [recipe]
    commands, reads = [], []
    settings = TranscodeConfiguration(transcode_dir=tmp_path / 'owned', static_dir=tmp_path / 'static',
        ffmpeg_path='ffmpeg', transcode_segment_seconds=4, transcode_threads=2, transcode_multi_variant=True)

    def read(path):
        assert path == source
        reads.append(path)
        return current[0]

    class Capture(NativeTranscodeProcessControl):
        def spawn(self, key, command, **kwargs):
            commands.append(list(command))
            raise LaunchBoundary('actual native launch deliberately not executed')

    subtitle = tmp_path / 'full.srt'
    subtitle.write_text('1\n00:00:01,000 --> 00:00:02,000\nFULL\n')
    inputs = TranscodeInputs(video=lambda *args: {'file': {'path': source, 'name': source.name, 'size': source.stat().st_size}},
        metadata=lambda path: {'height': 1080, 'width': 1920}, duration=lambda path: 120,
        resolve_subtitle=lambda *args: ('file', subtitle, 'srt'), subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path / 'fonts', quality_recipe=read)
    control = Capture(executable=lambda: 'ffmpeg', directory=lambda: settings.transcode_dir)
    service = TranscodeService(configuration=lambda: settings, inputs=inputs, processes=control)
    try:
        yield service, current, commands, reads, recipe
    finally:
        service.close()


def test_auto_entry_builds_actual_frontier_with_distinct_same_height_names_and_measured_policy(kit):
    service, _, commands, reads, recipe = kit
    with pytest.raises(LaunchBoundary):
        service.start_transcode_payload({'bangumi_id': 4056, 'episode': 2, 'profile_id': 'auto', 'start_time': 15.3})
    command = commands[0]
    assert command[command.index('-ss') + 1] == '12.000'
    assert command[command.index('-hls_time') + 1] == str(recipe.settings.segment_seconds)
    assert command[command.index('-threads') + 1] == str(recipe.settings.threads)
    assert command[-1].endswith('/stream_%v.m3u8')
    assert 'a:0' not in command[command.index('-var_stream_map') + 1]
    for name in ['hd_low', 'hd_high', 'small_best']:
        assert 'name:' + name in command[command.index('-var_stream_map') + 1]
    assert len(reads) >= 2, 'revalidate the current source/encoder recipe before native admission'


def test_queued_and_cached_identity_include_the_complete_recipe_not_only_height(kit):
    service, current, commands, _, recipe = kit
    service.sessions.active_keys = lambda: {'already-busy-a', 'already-busy-b'}
    first = service.start_transcode_payload({'bangumi_id': 4056, 'episode': 2, 'profile_id': 'auto'})
    assert first['status'] == 'queued'
    assert first['quality']['measured'] == adaptive_playback(recipe).public
    current[0] = replace(recipe, evidence_hashes=('b' * 64,))
    second = service.start_transcode_payload({'bangumi_id': 4056, 'episode': 2, 'profile_id': 'auto'})
    assert second['key'] != first['key']
    assert not commands


@pytest.mark.parametrize('profile,subtitle', [('p720', None), ('p360', None), ('auto', 'chosen-subtitle')])
def test_explicit_profiles_and_unmeasured_full_subtitle_burn_keep_existing_supported_path(kit, profile, subtitle):
    service, _, commands, reads, _ = kit
    payload = {'bangumi_id': 4056, 'episode': 2, 'profile_id': profile}
    if subtitle:
        payload['subtitle_id'] = subtitle
    with pytest.raises(LaunchBoundary):
        service.start_transcode_payload(payload)
    assert '-var_stream_map' not in commands[0]
    assert not reads, 'manual/burn path must not borrow source-only quality scores'
    if subtitle:
        assert 'full.srt' in commands[0][commands[0].index('-vf') + 1]


def test_missing_recipe_cannot_enable_the_legacy_360_pilot_as_measured_auto(kit):
    service, current, commands, _, _ = kit
    current[0] = None
    with pytest.raises(LaunchBoundary):
        service.start_transcode_payload({'bangumi_id': 4056, 'episode': 2, 'profile_id': 'auto'})
    assert '-var_stream_map' not in commands[0]
    assert commands[0][commands[0].index('-b:v') + 1] == '1500k'


def test_source_change_after_recipe_selection_prevents_native_launch(kit, monkeypatch):
    service, current, commands, _, _ = kit
    original = service.cache.font_directory

    def changed():
        current[0] = None
        return original()

    monkeypatch.setattr(service.cache, 'font_directory', changed)
    with pytest.raises(ValueError, match=r'measured.*changed'):
        service.start_transcode_payload({'bangumi_id': 4056, 'episode': 2, 'profile_id': 'auto'})
    assert not commands


def test_unmeasured_cropped_hd_auto_prepares_real_source_height_and_720p(kit, monkeypatch):
    service, current, commands, _, _ = kit
    current[0] = None
    monkeypatch.setattr(service, 'video_metadata', lambda _: {'height': 1072, 'width': 1920, 'audio_codec': 'flac'})
    with pytest.raises(LaunchBoundary):
        service.start_transcode_payload({'bangumi_id': 4056, 'episode': 2, 'profile_id': 'auto'})
    command = commands[0]
    assert "min(1072,ih)" in command[command.index('-filter_complex') + 1]
    assert 'name:1072p' in command[command.index('-var_stream_map') + 1]
    assert 'name:720p' in command[command.index('-var_stream_map') + 1]


def test_low_resolution_source_keeps_one_height_in_both_actual_streams(kit, monkeypatch):
    service, current, commands, _, _ = kit
    current[0] = None
    monkeypatch.setattr(service, 'video_metadata', lambda _: {'height': 576, 'width': 1024, 'audio_codec': '', 'has_audio': False})
    with pytest.raises(LaunchBoundary):
        service.start_transcode_payload({'bangumi_id': 4056, 'episode': 2, 'profile_id': 'auto'})
    command = commands[0]
    assert command[command.index('-filter_complex') + 1].count("min(576,ih)") == 2
    mapping = command[command.index('-var_stream_map') + 1]
    assert 'name:576p' in mapping and 'name:576p-low' in mapping
    assert ',a:' not in mapping


def test_legacy_unknown_audio_metadata_does_not_create_silent_variants(kit, monkeypatch):
    service, current, commands, _, _ = kit
    current[0] = None
    monkeypatch.setattr(service, 'video_metadata', lambda _: {'height': 576, 'width': 1024, 'audio_codec': ''})
    with pytest.raises(LaunchBoundary):
        service.start_transcode_payload({'bangumi_id': 4056, 'episode': 2, 'profile_id': 'auto'})
    assert '-var_stream_map' not in commands[0]
    assert '0:a:0?' in commands[0]
