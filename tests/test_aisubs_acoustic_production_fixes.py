"""Regression tests for the 6 production AI-subtitle & acoustic recognition fixes:
1. Quiet-speech ASR normalization (dynaudnorm) + mid-episode quiet-speech gap rescue (6:47 TV interview);
2. Official Bangumi cast injection into glossary + anti-character-swap translation constraints (09:02 / 09:36);
3. Diarization mid-sentence flicker smoothing & sequential turn-taking non-overlap guard (10:00);
4. Tail-zone per-episode ED classification (21:50 ED not lyric), no vocal_dsp series-cache pollution,
   and NCM-AFP multi-probe consensus rejecting conflicting spurious song hits;
5. Post-ED C-part dialogue pruning at 23:17 (both acoustic ED boundary & dialogue/speaker heuristics);
6. Cross-episode OP/ED recall with narration dips + peer backfill + gentle ballad ED with 10s bridge.
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
from ab_monitor.acoustic.analyzer import (
    AcousticAnalysisResult,
    AcousticSegment,
    detect_vocal_song_segments,
    encode_compact_fingerprint,
    match_cross_episode_oped,
)
from ab_monitor.acoustic.ncm_afp import RecognizedSong, recognize_interval_song
from ab_monitor.acoustic.service import AcousticService
from ab_monitor.acoustic.store import file_fingerprint_key
from ab_monitor.aisubs.asr import AsrChunkResult, WordTiming
from ab_monitor.aisubs.config import AiSubsConfig
from ab_monitor.aisubs.oped import (
    ROLE_ED,
    find_quiet_speech_gaps,
    resolve_cue_roles,
)
from ab_monitor.aisubs.service import _MAIN_ASR_AUDIO_FILTER, AiSubtitleService
from ab_monitor.aisubs.timeline import build_cues
from ab_monitor.aisubs.translation import build_glossary, translate_batch
from ab_monitor.repositories.state import StateRepository

# ------------------------------------------------------------------ Bug 1: quiet speech ASR & gap rescue

def test_find_quiet_speech_gaps_and_rescue(tmp_path: Path, monkeypatch: Any) -> None:
    duration = 1440.0
    # Dense dialogue except a 28s quiet TV interview gap at 6:47 (407s..435s) and an 88s OP gap (90s..178s).
    words: list[WordTiming] = [
        WordTiming(10.0, 12.0, "おはよう"),
        WordTiming(88.0, 90.0, "行くよ"),
        WordTiming(178.0, 181.0, "ただいま"),
        WordTiming(405.0, 407.0, "テレビをつけよう"),
        WordTiming(435.0, 437.5, "今のインタビュー見た？"),
        WordTiming(1200.0, 1204.0, "また明日"),
    ]
    quiet_gaps = find_quiet_speech_gaps(words, duration, exclude_spans=[(90.5, 177.5)])
    assert len(quiet_gaps) == 1
    g_start, g_end = quiet_gaps[0]
    assert 407.0 <= g_start <= 408.0
    assert 434.0 <= g_end <= 435.0

    # Verify _rescue_quiet_speech_gaps triggers only in quiet audible range (-48..-20 dB)
    # and main ASR filter constant uses dynaudnorm.
    assert "dynaudnorm=" in _MAIN_ASR_AUDIO_FILTER

    video = tmp_path / "ep10.mkv"
    video.write_bytes(b"fake")
    runtime = SimpleNamespace(repository=None, playback_sources=None)
    svc = AiSubtitleService(
        runtime,
        ffmpeg_path=lambda: "ffmpeg",
        ffprobe_path=lambda: "ffprobe",
        artifacts_dir=lambda: tmp_path / "artifacts",
    )
    ffmpeg_cmds: list[list[str]] = []
    vol_db = [-33.5]

    def fake_run_probe(cmd: list[str], _path: Path, timeout: float = 60.0) -> subprocess.CompletedProcess[bytes]:
        del timeout
        ffmpeg_cmds.append(cmd)
        if "volumedetect" in cmd:
            return subprocess.CompletedProcess(cmd, 0, b"", f"mean_volume: {vol_db[0]} dB\n".encode())
        Path(cmd[-1]).write_bytes(b"flac-quiet")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr("ab_monitor.aisubs.service.MEDIA_STORAGE_GUARD.run_probe", fake_run_probe)
    monkeypatch.setattr(svc, "_advance", lambda *a, **kw: None)

    transcribed_calls: list[tuple[float, bool]] = []

    class _FakeClient:
        def transcribe(
            self, audio_file: Path, *, language: str, prompt: str, filename: str, offset: float, diarize: bool = True
        ) -> AsrChunkResult:
            del audio_file, language, prompt, filename
            transcribed_calls.append((offset, diarize))
            return AsrChunkResult(
                offset=offset,
                duration=27.0,
                language="ja",
                words=[
                    WordTiming(offset + 2.0, offset + 4.5, "本日のインタビューです。"),
                    WordTiming(offset + 5.0, offset + 8.0, "空から降ってきた少女について。"),
                ],
                segments=[],
                text="本日のインタビューです。空から降ってきた少女について。",
                usage_seconds=27.0,
                cost_usd=0.002,
            )

    cfg = AiSubsConfig(
        provider="openai", api_key="k", base_url="https://example.invalid",
        model="gpt-4o-transcribe", language="ja",
    )
    base_results = [
        AsrChunkResult(
            offset=0.0, duration=1440.0, language="ja",
            words=words, segments=[], text="base", usage_seconds=60.0,
        )
    ]
    stored = [{"offset": 0.0, "words": [], "segments": [], "text": "base"}]
    state: dict[str, Any] = {}
    ctx = SimpleNamespace(checkpoint=lambda: None)

    new_res, _stored, _cost, _usage, checked, count = svc._rescue_quiet_speech_gaps(
        "job1", "tok1", state, ctx, cfg, _FakeClient(), video, {"index": 1},  # type: ignore[arg-type]
        duration, "", "cache1", "ja", base_results, stored,
        already_checked_offsets=set(), cost_total=0.0, usage_total=0.0,
    )
    assert count == 1
    assert len(new_res) == 2
    assert len(transcribed_calls) == 1 and transcribed_calls[0][1] is False
    assert any("dynaudnorm=f=150:g=11:m=25" in arg for cmd in ffmpeg_cmds for arg in cmd)
    assert checked

    # Silent slice (-62 dB) must be skipped with zero transcribe calls
    vol_db[0] = -62.0
    transcribed_calls.clear()
    _r2, _s2, _c2, _u2, _chk2, count_silent = svc._rescue_quiet_speech_gaps(
        "job2", "tok2", {}, ctx, cfg, _FakeClient(), video, {"index": 1},  # type: ignore[arg-type]
        duration, "", "cache2", "ja", base_results, stored,
        already_checked_offsets=set(), cost_total=0.0, usage_total=0.0,
    )
    assert count_silent == 0
    assert transcribed_calls == []


# ------------------------------------------------------------------ Bug 2: official Bangumi cast names

def test_official_bangumi_cast_injection_and_anti_swap_rules(tmp_path: Path) -> None:
    characters_data = [
        {"name": "五月田根美香子", "name_cn": "五月田根美香子", "relation": "配角", "actors": [{"name": "高垣彩陽"}]},
        {"name": "桜井智樹", "name_cn": "樱井智树", "relation": "主角", "actors": [{"name": "保志総一朗"}]},
        {"name": "見月そはら", "name_cn": "见月楚原", "relation": "主角", "actors": [{"name": "美名"}]},
        {"name": "イカロス", "name_cn": "伊卡洛斯", "relation": "主角", "actors": [{"name": "早見沙織"}]},
        {"name": "ニンフ", "name_cn": "妮姆芙", "relation": "主角", "actors": [{"name": "野水伊織"}]},
    ]
    fetched_ids: list[int] = []

    def fake_fetcher(subject_id: int) -> list[dict[str, Any]]:
        fetched_ids.append(subject_id)
        return characters_data

    runtime = SimpleNamespace(repository=None, playback_sources=None)
    svc = AiSubtitleService(
        runtime,
        ffmpeg_path=lambda: "ffmpeg",
        ffprobe_path=lambda: "ffprobe",
        artifacts_dir=lambda: tmp_path / "artifacts",
        characters_fetcher=fake_fetcher,
    )
    video_payload = {"item": {"id": 99, "bangumi_tv": {"subject": {"id": 7157}}}}
    cast = svc._load_official_cast(video_payload, 99)
    assert fetched_ids == [7157]
    # Protagonists sorted first, with official CN names & CV notes
    assert cast[0]["ja"] == "桜井智樹" and cast[0]["zh"] == "樱井智树"
    assert "主角" in cast[0]["note"]
    assert any(row["ja"] == "イカロス" and row["zh"] == "伊卡洛斯" for row in cast)

    # build_glossary injects official_cast into prompt and locks official zh against LLM drift!
    seen_prompts: list[str] = []

    class _DriftingModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 1600) -> dict[str, Any]:
            del max_tokens
            seen_prompts.append(messages[-1]["content"])
            return {
                "names": [
                    {"ja": "イカロス", "zh": "伊卡罗斯错译"},  # drift must be overridden by official cast
                    {"ja": "そはら", "zh": "楚原"},          # short alias must be preserved
                ],
                "terms": [],
                "style": "校园喜剧",
            }

    cues = [{"id": "s0001", "start": 542.0, "end": 545.0, "text": "イカロス、そはらを呼んで"}]
    glossary = build_glossary(_DriftingModel(), cues, "天降之物f", sleep=lambda _s: None, official_cast=cast)
    assert "作品官方角色表" in seen_prompts[0]
    assert "伊卡洛斯" in seen_prompts[0]
    by_ja = {row["ja"]: row["zh"] for row in glossary["names"]}
    assert by_ja["イカロス"] == "伊卡洛斯"  # Official translation wins!
    assert by_ja["そはら"] == "楚原"        # Script short alias preserved!

    # translate_batch system prompt enforces strict anti-character-swap rule
    seen_system: list[str] = []

    class _BatchModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            del max_tokens
            seen_system.append(messages[0]["content"])
            return {"lines": [{"id": "s0001", "zh": "伊卡洛斯，叫一下楚原"}]}

    outcome = translate_batch(_BatchModel(), cues, title="天降之物f", glossary=glossary)
    assert outcome.lines["s0001"] == "伊卡洛斯，叫一下楚原"
    assert "严禁张冠李戴" in seen_system[0]


# ------------------------------------------------------------------ Bug 3: speaker flicker & phantom overlap

def test_diarization_flicker_and_sequential_turns_prevent_fake_overlap() -> None:
    # 1) Single sentence at 10:00 (600s) with mid-sentence diarization flicker:
    #    speaker_0 -> brief speaker_1 island -> speaker_0 (no overlap, tight gaps, no strong punct)
    flicker_words = [
        WordTiming(600.00, 600.40, "それって", "speaker_0"),
        WordTiming(600.48, 600.85, "本当に", "speaker_1"),
        WordTiming(600.92, 601.50, "大丈夫なの？", "speaker_0"),
    ]
    cues_flicker = build_cues(flicker_words, total_duration=1440.0)
    assert len(cues_flicker) == 1
    assert cues_flicker[0]["text"] == "それって本当に大丈夫なの？"
    assert cues_flicker[0]["speaker"] == "speaker_0"
    assert "overlap_id" not in cues_flicker[0]

    # 2) Pure sequential A -> B -> A (where B ends with strong punct so NOT a flicker):
    #    must flush A before B so A never wraps B into a phantom overlap_id!
    seq_words = [
        WordTiming(610.00, 610.35, "えっと", "speaker_0"),
        WordTiming(610.45, 611.10, "早くして！", "speaker_1"),
        WordTiming(611.20, 611.75, "今行くよ。", "speaker_0"),
    ]
    cues_seq = build_cues(seq_words, total_duration=1440.0)
    assert len(cues_seq) == 3
    assert all("overlap_id" not in c for c in cues_seq)
    assert cues_seq[0]["end"] <= cues_seq[1]["start"]
    assert cues_seq[1]["end"] <= cues_seq[2]["start"]

    # 3) Genuine simultaneous speech (acoustically overlapping A1, B1, A2, B2) STILL keeps overlap_id!
    sim_words = [
        WordTiming(620.00, 620.40, "待って", "speaker_0"),
        WordTiming(620.20, 620.60, "うるさい", "speaker_1"),
        WordTiming(620.45, 620.90, "聞いて！", "speaker_0"),
        WordTiming(620.65, 621.10, "黙れ！", "speaker_1"),
    ]
    cues_sim = build_cues(sim_words, total_duration=1440.0)
    assert len(cues_sim) == 2
    assert cues_sim[0].get("overlap_id") and cues_sim[0]["overlap_id"] == cues_sim[1].get("overlap_id")


# ------------------------------------------------------------------ Bug 4: 21:50 ED vs lyric + NCM consensus

def test_tail_zone_ed_not_lyric_and_no_vocal_dsp_series_cache_pollution(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # Synthetic 1440s feature array with a 42s vocal song at 21:50..22:32 (1310s..1352s = 91% of episode).
    # Previously < 52s fell through to kind="lyric"; now tail zone >= 78% MUST classify as "ed"!
    duration = 1440.0
    step_sec = 0.5
    n_steps = int(duration / step_sec)
    r0, r1 = int(1310.0 / step_sec), int(1352.0 / step_sec)

    features = {
        "n_steps": n_steps,
        "step_sec": step_sec,
        "rel_db": np.full(n_steps, -22.0, dtype=np.float32),
        "tonality": np.full(n_steps, 0.20, dtype=np.float32),
        "fill_ratio": np.full(n_steps, 0.30, dtype=np.float32),
        "bass_ratio": np.full(n_steps, 0.04, dtype=np.float32),
        "high_ratio": np.full(n_steps, 0.002, dtype=np.float32),
        "vocal_ratio": np.full(n_steps, 0.10, dtype=np.float32),
        "vocal_harm": np.full(n_steps, 0.08, dtype=np.float32),
        "syllabic_mod": np.full(n_steps, 0.05, dtype=np.float32),
        "beat": np.full(n_steps, 0.05, dtype=np.float32),
        "flux_peak_ratio": np.full(n_steps, 1.5, dtype=np.float32),
    }
    # Fill 21:50..22:32 with clear gentle-ballad singing features (low bass, -7.5 dB foreground)
    features["rel_db"][r0:r1] = -7.5
    features["tonality"][r0:r1] = 0.72
    features["fill_ratio"][r0:r1] = 0.90
    features["bass_ratio"][r0:r1] = 0.10
    features["high_ratio"][r0:r1] = 0.015
    features["vocal_ratio"][r0:r1] = 0.34
    features["vocal_harm"][r0:r1] = 0.38
    features["syllabic_mod"][r0:r1] = 0.28
    features["beat"][r0:r1] = 0.22

    segs = detect_vocal_song_segments(features, duration)
    assert len(segs) == 1
    assert segs[0].kind == "ed"
    assert 1308.0 <= segs[0].start <= 1313.0
    assert 1349.0 <= segs[0].end <= 1354.0

    # Verify vocal_dsp ED does NOT pollute series_song cache (per-episode EDs stay isolated)
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        video = tmp_path / "ep10.mkv"
        video.write_bytes(b"\x00" * (16 * 1024 * 1024))
        old_ts = time.time() - 120
        os.utime(video, (old_ts, old_ts))
        fk = file_fingerprint_key(video)
        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")
        svc.store.save_episode(fk, {
            "file_key": fk, "bangumi_id": 77, "episode": 10.0, "path": str(video), "duration": 1440.0,
            "segments": [AcousticSegment("ed", 1310.0, 1395.0, 0.85, "vocal_dsp").to_dict()],
            "scanned_at": time.time(), "songs_recognized": False,
        })
        ep10_ed = RecognizedSong(
            song_id=10010, title="時代遅れの恋人たち", artists="早見沙織", album="ED10",
            cover_url="", netease_url="https://music.163.com/#/song?id=10010",
        )
        monkeypatch.setattr("ab_monitor.acoustic.service.recognize_interval_song", lambda *a, **kw: ep10_ed)
        svc.recognize_episode_songs(bangumi_id=77, episode=10.0, path=video)
        # Must NOT have cached vocal_dsp ED globally for the series!
        assert svc.store.get_series_song(77, "ed") is None
    finally:
        repo.engine.dispose()


def test_ncm_afp_multi_probe_consensus_rejects_conflicting_wrong_hits(
    tmp_path: Path, monkeypatch: Any
) -> None:
    video = tmp_path / "ep10.mkv"
    video.write_bytes(b"fake")
    dummy_pcm = np.ones(8000 * 9, dtype=np.float32) * 0.1
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.extract_clip_pcm", lambda *a, **kw: dummy_pcm)
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.encode_fingerprint", lambda pcm: ("fp", 45, 9))

    song_a = RecognizedSong(1, "Wrong Song A", "Art A", "Alb A", "", "https://music.163.com/#/song?id=1")
    song_b = RecognizedSong(2, "Wrong Song B", "Art B", "Alb B", "", "https://music.163.com/#/song?id=2")
    song_real = RecognizedSong(3, "Ring My Bell (TV Size)", "Blue Drops", "OP", "", "https://music.163.com/#/song?id=3")
    song_real_full = RecognizedSong(4, "Ring My Bell", "Blue Drops", "OP Full", "", "https://music.163.com/#/song?id=4")

    # 1) Conflicting hits across probes (Song A, Song B, None) -> MUST reject (return None)!
    seq1 = iter([song_a, song_b, None])
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.match_netease_fingerprint", lambda *a, **kw: next(seq1))
    assert recognize_interval_song("ffmpeg", video, 1310.0, 1395.0) is None

    # 2) Two agreeing probes (TV Size vs Full title equivalence) -> confirmed in just 2 probes!
    calls = [0]
    seq2 = iter([song_real, song_real_full, song_a])

    def _match2(*_a: Any, **_kw: Any) -> RecognizedSong | None:
        calls[0] += 1
        return next(seq2)

    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.match_netease_fingerprint", _match2)
    matched = recognize_interval_song("ffmpeg", video, 1310.0, 1395.0)
    assert matched is not None and matched.song_id == 3
    assert calls[0] == 2  # Early exit without needing 3rd probe!

    # 3) Tie-breaker resolves 1st wrong hit when probes #2 and #3 agree on real song
    seq3 = iter([song_a, song_real, song_real_full])
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.match_netease_fingerprint", lambda *a, **kw: next(seq3))
    matched3 = recognize_interval_song("ffmpeg", video, 1310.0, 1395.0)
    assert matched3 is not None and matched3.song_id in {3, 4}


# ------------------------------------------------------------------ Bug 5: 23:17 post-ED C-part pruning

def test_post_ed_cpart_at_2317_is_pruned_from_ed_role() -> None:
    duration = 1440.0
    cues: list[dict[str, Any]] = [
        {"id": "s0001", "start": 10.0, "end": 13.0, "text": "おはよう。", "speaker": "spk_mc"},
    ]
    # Real ED lyrics: 21:50..23:14 (1310s..1394s)
    for idx in range(8):
        cues.append({
            "id": f"s{idx + 10:04d}",
            "start": 1310.0 + idx * 10.5,
            "end": 1315.0 + idx * 10.5,
            "text": f"遠い空へ届くメロディ{idx}",
            "speaker": "singer_ed",
        })
    # Post-ED C-part dialogue at 23:17 (1397s..1410s)
    cues.append({"id": "s0020", "start": 1397.0, "end": 1400.0, "text": "ちょっと待ってよ！智樹！", "speaker": "spk_girl"})
    cues.append({"id": "s0021", "start": 1401.0, "end": 1404.5, "text": "いや、本当に大丈夫だよ。", "speaker": "spk_mc"})

    # Case A: LLM accidentally included 23:17 C-part inside ed_range
    glossary = {
        "ed_range": {"start_id": "s0010", "end_id": "s0021"},
        "oped_analyzed": True,
    }
    roles_no_ac = resolve_cue_roles(cues, total_duration=duration, glossary=glossary)
    assert roles_no_ac["s0010"] == ROLE_ED and roles_no_ac["s0017"] == ROLE_ED
    assert "s0020" not in roles_no_ac and "s0021" not in roles_no_ac

    # Case B: Acoustic ED ends at 1395.0s; even if llm_roles tagged s0020 as ed, hard boundary prunes it!
    roles_with_ac = resolve_cue_roles(
        cues,
        total_duration=duration,
        glossary={"oped_analyzed": True},
        llm_roles={"s0010": "ed", "s0017": "ed", "s0020": "ed", "s0021": "ed"},
        acoustic_intervals=[{"kind": "ed", "start": 1310.0, "end": 1395.0, "confidence": 0.92, "source": "cross_episode"}],
    )
    assert roles_with_ac["s0010"] == ROLE_ED and roles_with_ac["s0017"] == ROLE_ED
    assert "s0020" not in roles_with_ac and "s0021" not in roles_with_ac

    # Case C: Standalone C-part at 23:17 after an 85s untranscribed ED silence gap must NOT be tagged ED!
    cues_silent_ed = [
        {"id": "s0001", "start": 1295.0, "end": 1300.0, "text": "また明日ね。", "speaker": "spk_mc"},
        {"id": "s0002", "start": 1397.0, "end": 1400.0, "text": "ねえ、これ見てよ！", "speaker": "spk_girl"},
        {"id": "s0003", "start": 1401.0, "end": 1404.0, "text": "なんだこれ？", "speaker": "spk_mc"},
    ]
    roles_cpart_only = resolve_cue_roles(
        cues_silent_ed,
        total_duration=duration,
        glossary={"ed_range": {"start_id": "s0002", "end_id": "s0003"}, "oped_analyzed": True},
    )
    assert "s0002" not in roles_cpart_only and "s0003" not in roles_cpart_only


# ------------------------------------------------------------------ Bug 6: cross-episode recall, peer backfill & bridge

def test_cross_episode_narration_dip_recall_and_peer_backfill(
    tmp_path: Path, monkeypatch: Any
) -> None:
    rng = np.random.default_rng(2026)
    steps = 2800  # 1400s at 2 Hz
    duration = 1400.0
    op_theme = rng.integers(-110, 110, size=(180, 16), dtype=np.int8)
    ed_theme = rng.integers(-110, 110, size=(170, 16), dtype=np.int8)

    ep1 = rng.integers(-110, 110, size=(steps, 16), dtype=np.int8)
    ep1[100:280] = op_theme       # 50s..140s
    ep1[2500:2670] = ed_theme     # 1250s..1335s

    # ep2 has noise/volume compression + a 4.5s (9-step) voiceover narration dip in the middle of OP!
    ep2 = rng.integers(-110, 110, size=(steps, 16), dtype=np.int8)
    noisy_op = np.clip(op_theme.astype(np.int16) + rng.integers(-35, 35, size=op_theme.shape), -127, 127).astype(np.int8)
    noisy_op[70:79] = rng.integers(-110, 110, size=(9, 16), dtype=np.int8)  # 4.5s narration dip
    ep2[160:340] = noisy_op       # 80s..170s
    ep2[2520:2690] = ed_theme     # 1260s..1345s

    fp1 = encode_compact_fingerprint(ep1)
    fp2 = encode_compact_fingerprint(ep2)
    matched = match_cross_episode_oped(fp2, steps, duration, [("ep1-fk", fp1, steps, duration)])
    by_kind = {seg.kind: seg for seg in matched}
    assert "op" in by_kind and "ed" in by_kind
    assert abs(by_kind["op"].start - 80.0) <= 3.0
    assert abs(by_kind["op"].end - 170.0) <= 3.0
    assert by_kind["op"].peer_start is not None and abs(by_kind["op"].peer_start - 50.0) <= 3.0
    assert by_kind["op"].peer_end is not None and abs(by_kind["op"].peer_end - 140.0) <= 3.0

    # Verify _backfill_peer_oped actually populates ep1's missing OP/ED record when ep2 matches ep1!
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        ep2_path = tmp_path / "ep02.mkv"
        ep2_path.write_bytes(b"\x00" * (16 * 1024 * 1024))
        old_ts = time.time() - 120
        os.utime(ep2_path, (old_ts, old_ts))
        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")

        # Seed ep1 as already scanned earlier with NO segments yet (was scanned alone before ep2 existed)
        svc.store.save_episode("ep1-fk", {
            "file_key": "ep1-fk", "bangumi_id": 4058, "episode": 1.0,
            "path": str(tmp_path / "ep01.mkv"), "duration": duration,
            "segments": [], "scanned_at": time.time(), "songs_recognized": True,
        })
        svc.store.save_fingerprint(4058, "ep1-fk", fp_b64=fp1, steps=steps, duration=duration)

        fake_analysis = AcousticAnalysisResult(
            duration=duration,
            fingerprint_b64=fp2,
            fingerprint_steps=steps,
            segments=matched,
        )
        monkeypatch.setattr("ab_monitor.acoustic.service.analyze_episode_audio", lambda *a, **kw: fake_analysis)
        svc.scan_episode_file(bangumi_id=4058, episode=2.0, path=ep2_path, low_priority=False)

        updated_ep1 = svc.store.get_episode("ep1-fk")
        assert updated_ep1 is not None
        ep1_kinds = {s["kind"]: s for s in updated_ep1["segments"]}
        assert "op" in ep1_kinds and "ed" in ep1_kinds
        assert ep1_kinds["op"]["source"] == "cross_episode"
        assert abs(ep1_kinds["op"]["start"] - 50.0) <= 3.0
        assert updated_ep1["songs_recognized"] is False  # Triggers NCM-AFP on next play
    finally:
        repo.engine.dispose()


def test_vocal_dsp_bridges_10s_instrumental_solo_in_op_ed() -> None:
    duration = 1440.0
    step_sec = 0.5
    n_steps = int(duration / step_sec)
    # OP at 60s..150s with a 10s instrumental guitar solo at 100s..110s
    features = {
        "n_steps": n_steps,
        "step_sec": step_sec,
        "rel_db": np.full(n_steps, -22.0, dtype=np.float32),
        "tonality": np.full(n_steps, 0.20, dtype=np.float32),
        "fill_ratio": np.full(n_steps, 0.30, dtype=np.float32),
        "bass_ratio": np.full(n_steps, 0.04, dtype=np.float32),
        "high_ratio": np.full(n_steps, 0.002, dtype=np.float32),
        "vocal_ratio": np.full(n_steps, 0.10, dtype=np.float32),
        "vocal_harm": np.full(n_steps, 0.08, dtype=np.float32),
        "syllabic_mod": np.full(n_steps, 0.05, dtype=np.float32),
        "beat": np.full(n_steps, 0.05, dtype=np.float32),
        "flux_peak_ratio": np.full(n_steps, 1.5, dtype=np.float32),
    }
    for s0, s1 in ((60.0, 100.0), (110.0, 150.0)):
        a, b = int(s0 / step_sec), int(s1 / step_sec)
        features["rel_db"][a:b] = -3.0
        features["tonality"][a:b] = 0.72
        features["fill_ratio"][a:b] = 0.92
        features["bass_ratio"][a:b] = 0.18
        features["high_ratio"][a:b] = 0.025
        features["vocal_ratio"][a:b] = 0.36
        features["vocal_harm"][a:b] = 0.40
        features["syllabic_mod"][a:b] = 0.30
        features["beat"][a:b] = 0.35

    segs = detect_vocal_song_segments(features, duration)
    assert len(segs) == 1
    assert segs[0].kind == "op"
    assert abs(segs[0].start - 60.0) <= 3.0
    assert abs(segs[0].end - 150.0) <= 3.0


# ------------------------------------------------------------------ Bug 7: acoustic_scan background job spam

def test_acoustic_scan_job_dedupe_cleanup_and_idle_skip(tmp_path: Path) -> None:
    from ab_monitor.jobs.contracts import JobActor, JobSubmission
    from job_domain_test_support import build_job_service

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        job_service = build_job_service()
        jobs_caps = job_service.capabilities()
        runtime = SimpleNamespace(repository=repo, playback_sources=None, jobs=jobs_caps)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")

        # 1) Calling ensure_scan_job repeatedly MUST reuse the single active job (never spam!)
        first = svc.ensure_scan_job()
        second = svc.ensure_scan_job()
        third = svc.ensure_scan_job()
        assert first is not None and second is not None and third is not None
        assert first["id"] == second["id"] == third["id"]
        active = job_service.find(lambda row: row.get("type") == "acoustic_scan")
        assert len(active) == 1

        # 2) Pre-existing historical spam (duplicate queued + expired zombie failed + multiple succeeded)
        #    must be collapsed automatically by cleanup_stale_scan_jobs()!
        for idx in range(4):
            job_service.submit(
                JobSubmission(
                    job_type="acoustic_scan",
                    job_id=f"acoustic-dup-q-{idx}",
                    title="声学识别扫描（OP/ED/插入曲）",
                    actor=JobActor.system(),
                    message="queued dup",
                    extra={"system_task": True, "cancelable": True},
                )
            )
        zombie_ids: list[str] = []
        for idx in range(3):
            jid = f"acoustic-zombie-{idx}"
            job_service.submit(
                JobSubmission(
                    job_type="acoustic_scan",
                    job_id=jid,
                    title="声学识别扫描（OP/ED/插入曲）",
                    actor=JobActor.system(),
                    message="queued old",
                    extra={"system_task": True, "cancelable": True},
                )
            )
            zombie_ids.append(jid)
        job_service.expire_queued(
            zombie_ids,
            error="任务在队列中长时间未能执行，已过期",
            error_key="jobs.zombie.error",
            message="已过期",
            message_key="jobs.zombie.message",
        )
        for idx in range(2):
            jid = f"acoustic-done-{idx}"
            job_service.submit(
                JobSubmission(
                    job_type="acoustic_scan",
                    job_id=jid,
                    title="声学识别扫描（OP/ED/插入曲）",
                    actor=JobActor.system(),
                    message="queued",
                    extra={"system_task": True, "cancelable": True},
                )
            )
            claim = job_service.claim(jid, "acoustic_scan")
            assert claim.ok
            job_service.complete(jid, token=claim.token, message="本轮完成")

        removed = svc.cleanup_stale_scan_jobs()
        assert removed >= 8
        remaining = job_service.find(lambda row: row.get("type") == "acoustic_scan")
        queued_rem = [r for r in remaining if r.get("status") == "queued"]
        zombie_rem = [r for r in remaining if r.get("error_key") == "jobs.zombie.error"]
        done_rem = [r for r in remaining if r.get("status") == "succeeded"]
        assert len(queued_rem) == 1
        assert len(zombie_rem) == 0
        assert len(done_rem) == 1

        # 3) has_pending_episodes returns False when no unscanned local episodes exist
        assert svc.has_pending_episodes() is False
    finally:
        repo.engine.dispose()
