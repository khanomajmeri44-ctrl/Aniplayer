"""Regression tests for Sora no Otoshimono II Ep 12 production issues:
1. 07:09 compressed ASR alignment burst (25 chars in 0.76s with 2.2s headroom) must NOT split
   mid-word into 0.15s flashing shards; must preserve sentence boundaries and expand cleanly.
2. 17:17 two characters' adjacent utterances ('新郎は、前へ。' + 'え?', gap 0.02s) must NOT
   merge across strong punctuation into one cue.
3. 12:10 & 20:50 dialogue over BGM:
   - resolve_cue_roles must respect LLM's explicit 'dialogue' veto over acoustic intervals;
   - vocal_dsp acoustic intervals covering multi-speaker dialogue must NOT tag cues as lyric/ed;
   - instrumental OST/BGM NetEase matches (劇伴集 / 音楽集 / 0-lyric tracks) must be rejected
     from player badges and AI subtitle feedback.
4. 21:51 real ED:
   - mid-episode BGM (~62% / 14:09) must NOT hijack the 'ed' slot or wipe out the real tail ED;
   - over-long tail vocal_dsp runs (pre-ED BGM glued onto real ED) must carve out the loudest
     sustained ED core as 'ed' instead of being discarded.
"""
from __future__ import annotations

import io
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
from ab_monitor.acoustic.analyzer import AcousticSegment, detect_vocal_song_segments
from ab_monitor.acoustic.ncm_afp import (
    RecognizedSong,
    check_netease_song_has_lyrics,
    is_instrumental_bgm_metadata,
)
from ab_monitor.acoustic.service import AcousticService
from ab_monitor.acoustic.store import file_fingerprint_key
from ab_monitor.aisubs.asr import WordTiming
from ab_monitor.aisubs.oped import ROLE_ED, resolve_cue_roles
from ab_monitor.aisubs.timeline import build_cues
from ab_monitor.repositories.state import StateRepository


def test_0709_compressed_burst_does_not_shatter_into_flash_midword_shards() -> None:
    """Exact prod Ep 12 07:09 raw ASR words (426.57..432.37s)."""
    words = [
        WordTiming(426.57, 426.59, "何", "speaker_3"),
        WordTiming(426.59, 426.59, "で", "speaker_3"),
        WordTiming(426.99, 426.99, "す", "speaker_3"),
        WordTiming(428.13, 428.27, "か", "speaker_3"),
        WordTiming(428.27, 428.27, "こ", "speaker_3"),
        WordTiming(428.27, 428.27, "れ", "speaker_3"),
        WordTiming(428.27, 428.27, "？", "speaker_3"),
        WordTiming(428.27, 428.27, "気", "speaker_3"),
        WordTiming(428.37, 428.53, "持", "speaker_3"),
        WordTiming(428.53, 428.63, "ち", "speaker_3"),
        WordTiming(429.19, 429.19, "悪", "speaker_3"),
        WordTiming(429.19, 429.19, "い", "speaker_3"),
        WordTiming(429.19, 429.19, "。", "speaker_3"),
        WordTiming(429.19, 429.19, "助", "speaker_3"),
        WordTiming(429.19, 429.19, "け", "speaker_3"),
        WordTiming(429.19, 429.19, "て", "speaker_3"),
        WordTiming(429.19, 429.19, "ー", "speaker_3"),
        WordTiming(429.19, 429.19, "。", "speaker_3"),
        WordTiming(429.21, 429.21, "こ", "speaker_3"),
        WordTiming(429.25, 429.25, "の", "speaker_3"),
        WordTiming(429.25, 429.29, "水", "speaker_3"),
        WordTiming(429.29, 429.29, "、", "speaker_3"),
        WordTiming(429.33, 429.33, "な", "speaker_3"),
        WordTiming(429.33, 429.33, "ん", "speaker_3"),
        WordTiming(429.35, 429.45, "か", "speaker_3"),
        WordTiming(429.45, 429.55, "お", "speaker_3"),
        WordTiming(429.55, 429.55, "か", "speaker_3"),
        WordTiming(429.55, 429.55, "し", "speaker_3"),
        WordTiming(429.55, 429.55, "い", "speaker_3"),
        WordTiming(429.55, 429.55, "。", "speaker_3"),
        WordTiming(429.55, 429.63, "リ", "speaker_3"),
        WordTiming(429.71, 429.73, "ン", "speaker_3"),
        WordTiming(429.73, 429.85, "さ", "speaker_3"),
        WordTiming(429.85, 429.91, "ん", "speaker_3"),
        WordTiming(429.91, 429.95, "？", "speaker_3"),
        WordTiming(432.15, 432.37, "ウォー", "speaker_3"),
    ]
    cues = build_cues(words, total_duration=1422.4)
    texts = [c["text"] for c in cues]
    assert "何ですかこれ？" in texts
    assert "気持ち悪い。" in texts
    assert "リンさん？" in texts
    # No mid-word splits like 'ー。この水、' or 'い。リンさん?'
    assert all(not t.startswith(("ー", "い。")) for t in texts)
    # Every cue in the 07:09 burst must be readable (>= 0.55s) and strictly monotonic
    for idx, cue in enumerate(cues):
        assert cue["end"] - cue["start"] >= 0.55
        if idx + 1 < len(cues):
            assert cue["end"] <= cues[idx + 1]["start"]


def test_1717_adjacent_two_character_lines_do_not_merge_across_strong_punct() -> None:
    """Exact prod Ep 12 17:17 raw ASR words: '新郎は、前へ。' (1036.77..1037.93) + 'え?' (1037.95)."""
    words = [
        WordTiming(1036.77, 1036.83, "新", "speaker_0"),
        WordTiming(1036.83, 1037.15, "郎", "speaker_0"),
        WordTiming(1037.15, 1037.21, "は", "speaker_0"),
        WordTiming(1037.21, 1037.21, "、", "speaker_0"),
        WordTiming(1037.65, 1037.87, "前", "speaker_0"),
        WordTiming(1037.87, 1037.93, "へ", "speaker_0"),
        WordTiming(1037.93, 1037.93, "。", "speaker_0"),
        WordTiming(1037.95, 1037.95, "え", "speaker_0"),
        WordTiming(1037.95, 1037.95, "？", "speaker_0"),
        WordTiming(1043.01, 1044.03, "健やかなる時も、", "speaker_0"),
    ]
    cues = build_cues(words, total_duration=1422.4)
    texts = [c["text"] for c in cues]
    assert texts[:2] == ["新郎は、前へ。", "え？"]
    assert cues[0]["end"] <= cues[1]["start"]
    assert cues[1]["end"] - cues[1]["start"] >= 0.65


def test_oped_respects_llm_dialogue_veto_blocks_bgm_dialogue_and_preserves_2151_ed() -> None:
    """Reproduces prod Ep 12 12:10, 20:50 false LYRIC and 21:51 deleted ED."""
    duration = 1422.4
    cues: list[dict[str, Any]] = [
        # 12:10 multi-speaker conversation over orchestral BGM
        {"id": "s0240", "start": 729.82, "end": 734.50, "text": "ところで会長、ちょうど鍵を切るノコギリ持ってるんだけど。", "speaker": "speaker_2"},
        {"id": "s0241", "start": 734.56, "end": 735.46, "text": "ありがとうございます。", "speaker": "speaker_1"},
        {"id": "s0242", "start": 737.40, "end": 738.80, "text": "きっ、ま、まずい。", "speaker": "speaker_0"},
        {"id": "s0243", "start": 739.40, "end": 741.52, "text": "一刻も早くここから脱出しないと。", "speaker": "speaker_0"},
        # 20:50 multi-speaker dinner conversation over pre-ED BGM
        {"id": "s0400", "start": 1245.26, "end": 1246.90, "text": "なんで全員いるんだ？", "speaker": "speaker_0"},
        {"id": "s0401", "start": 1247.00, "end": 1248.50, "text": "まあいいじゃないの。", "speaker": "speaker_3"},
        {"id": "s0402", "start": 1249.80, "end": 1250.78, "text": "大家族みたいだね。", "speaker": "speaker_1"},
        {"id": "s0403", "start": 1251.34, "end": 1253.16, "text": "休みだから様子を見に来たんだ。", "speaker": "speaker_4"},
        # 21:48..22:58 real ED lyrics (single singer speaker_6)
        {"id": "s0425", "start": 1308.66, "end": 1314.18, "text": "手のひらに澄んだ水をすくって、", "speaker": "speaker_6"},
        {"id": "s0426", "start": 1315.32, "end": 1319.74, "text": "お前の喉に流し込む。", "speaker": "speaker_6"},
        {"id": "s0427", "start": 1321.30, "end": 1325.30, "text": "そんな不器用で強く優しい", "speaker": "speaker_6"},
        {"id": "s0428", "start": 1326.84, "end": 1329.96, "text": "繋がりは無いものか。", "speaker": "speaker_6"},
        {"id": "s0429", "start": 1332.62, "end": 1333.74, "text": "恋人よ、", "speaker": "speaker_6"},
    ]
    # Exact bad acoustic intervals that previously existed in prod Ep 12!
    dirty_acoustic = [
        {"kind": "lyric", "start": 729.6, "end": 837.63, "confidence": 0.94, "source": "vocal_dsp"},
        {"kind": "ed", "start": 848.9, "end": 918.02, "confidence": 0.928, "source": "vocal_dsp"},
        {"kind": "lyric", "start": 1244.67, "end": 1420.29, "confidence": 0.93, "source": "vocal_dsp"},
    ]

    # 1) Even BEFORE translate_batch (pre_roles, no llm_roles yet), multi-speaker dialogue at 12:10 & 20:50
    #    must NOT be pre-tagged as lyric by vocal_dsp!
    pre_roles = resolve_cue_roles(cues, total_duration=duration, acoustic_intervals=dirty_acoustic)
    for cid in ("s0240", "s0241", "s0242", "s0243", "s0400", "s0401", "s0402", "s0403"):
        assert cid not in pre_roles

    # 2) After translate_batch returns explicit 'dialogue' vetoes and 'ed' for s0425..s0429:
    #    - 12:10 and 20:50 stay dialogue (never overwritten back to lyric);
    #    - 21:51 ED (s0425..s0429) MUST survive as ROLE_ED (never nuked by bogus 14:09 acoustic ED)!
    llm_roles = {
        "s0240": "dialogue",
        "s0241": "dialogue",
        "s0400": "dialogue",
        "s0401": "dialogue",
        "s0425": "ed",
        "s0426": "ed",
        "s0427": "ed",
        "s0428": "ed",
        "s0429": "ed",
    }
    final_roles = resolve_cue_roles(
        cues, total_duration=duration, llm_roles=llm_roles, acoustic_intervals=dirty_acoustic,
    )
    for cid in ("s0240", "s0241", "s0242", "s0243", "s0400", "s0401", "s0402", "s0403"):
        assert cid not in final_roles
    for cid in ("s0425", "s0426", "s0427", "s0428", "s0429"):
        assert final_roles.get(cid) == ROLE_ED


def test_instrumental_bgm_ost_filtering_and_lyric_check(tmp_path: Path, monkeypatch: Any) -> None:
    bgm1 = RecognizedSong(
        song_id=4941328, title="じっちゃんの深イイ話", artists="岩崎元是",
        album="そらのおとしもの ～天使がくれた劇伴集～", cover_url="", netease_url="https://music.163.com/#/song?id=4941328",
    )
    bgm2 = RecognizedSong(
        song_id=4930609, title="胸キュン", artists="岩崎元是",
        album="そらのおとしものf(フォルテ) ハートが目を覚ます音楽集", cover_url="", netease_url="https://music.163.com/#/song?id=4930609",
    )
    real_op = RecognizedSong(
        song_id=4931944, title="ハートの確率 (Main Vocal Hitomi)", artists="blue drops",
        album="ハートの確率", cover_url="", netease_url="https://music.163.com/#/song?id=4931944",
    )
    ost_tv_op = RecognizedSong(
        song_id=9999, title="Ring My Bell (TV Size)", artists="blue drops",
        album="Original Soundtrack", cover_url="", netease_url="https://music.163.com/#/song?id=9999",
    )
    assert is_instrumental_bgm_metadata(bgm1) is True
    assert is_instrumental_bgm_metadata(bgm2) is True
    assert is_instrumental_bgm_metadata(real_op) is False
    assert is_instrumental_bgm_metadata(ost_tv_op) is False

    # Verify check_netease_song_has_lyrics parses empty / nolyric vs real lyrics
    class _FakeOpener:
        def __init__(self, payloads: dict[int, dict[str, Any]]) -> None:
            self._payloads = payloads

        def open(self, req: Any, timeout: float = 6.0) -> Any:
            del timeout
            url = req.full_url
            sid = int(url.split("id=")[1].split("&")[0])
            raw = json.dumps(self._payloads[sid]).encode("utf-8")
            return io.BytesIO(raw)

    opener = _FakeOpener({
        4941328: {"code": 200, "lrc": {"lyric": ""}},
        4931944: {"code": 200, "lrc": {"lyric": "[00:04.37]最初で最後のスキ\n[00:07.35]最初で最後の大スキ\n"}},
    })
    assert check_netease_song_has_lyrics(4941328, opener=opener) is False
    assert check_netease_song_has_lyrics(4931944, opener=opener) is True

    # Verify AcousticService rejects instrumental BGM from badges AND AI subtitle feedback!
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        video = tmp_path / "ep12.mkv"
        video.write_bytes(b"\x00" * (16 * 1024 * 1024))
        old_ts = time.time() - 120
        os.utime(video, (old_ts, old_ts))
        fk = file_fingerprint_key(video)
        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")
        svc.store.save_episode(fk, {
            "file_key": fk, "bangumi_id": 100, "episode": 12.0, "path": str(video), "duration": 1422.4,
            "segments": [
                AcousticSegment("lyric", 729.6, 837.6, 0.94, "vocal_dsp").to_dict(),
            ],
            "scanned_at": time.time(), "songs_recognized": False,
        })
        monkeypatch.setattr("ab_monitor.acoustic.service.recognize_interval_song", lambda *a, **kw: bgm1)
        monkeypatch.setattr("ab_monitor.acoustic.service.check_netease_song_has_lyrics", lambda *a, **kw: False)
        rec = svc.recognize_episode_songs(bangumi_id=100, episode=12.0, path=video)
        assert svc._public_segments(rec) == []
        assert svc.intervals_for_video(video) == []
    finally:
        repo.engine.dispose()


def test_analyzer_splits_pre_ed_bgm_from_real_ed_and_blocks_62pct_ed_hijack() -> None:
    """Reproduces prod Ep 12 acoustic structure:
    - 14:09..15:18 (62% of episode) ducked BGM+dialogue (p25_db=-4.8) must NOT hijack ED or fire lyric;
    - 20:45..21:45 pre-ED BGM (-5.4 dB) glued onto 21:48..23:18 real ED (+1.0 dB) + 23:18..23:42 post-ED (-3.4 dB)
      must carve out the 21:48..23:18 real ED core as kind='ed'!
    """
    duration = 1422.0
    step_sec = 0.5
    n_steps = int(duration / step_sec)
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

    def fill_band(s0: float, s1: float, db_vals: Any) -> None:
        a, b = int(s0 / step_sec), min(n_steps, int(s1 / step_sec))
        features["rel_db"][a:b] = db_vals
        features["tonality"][a:b] = 0.90
        features["fill_ratio"][a:b] = 0.96
        features["bass_ratio"][a:b] = 3.5
        features["high_ratio"][a:b] = 0.20
        features["vocal_ratio"][a:b] = 1.05
        features["vocal_harm"][a:b] = 1.15
        features["syllabic_mod"][a:b] = 0.40
        features["beat"][a:b] = 0.25

    # 14:09..15:18 (849..918s = 62%) ducked BGM+dialogue (alternating -5.2 dB and -1.5 dB)
    n_bgm = int(918.0 / step_sec) - int(849.0 / step_sec)
    bgm_db = np.where(np.arange(n_bgm) % 2 == 0, -5.2, -1.5).astype(np.float32)
    fill_band(849.0, 918.0, bgm_db)

    # 20:45..21:45 pre-ED ducked BGM (-5.4 dB)
    fill_band(1245.0, 1308.0, -5.4)
    # 21:48..23:18 real ED (+1.0 dB loud mastered song!)
    fill_band(1308.0, 1398.0, 1.0)
    # 23:18..23:42 post-ED C-part (-3.8 dB)
    fill_band(1398.0, 1422.0, -3.8)

    segs = detect_vocal_song_segments(features, duration)
    by_kind = {s.kind: s for s in segs}
    assert "ed" in by_kind
    assert abs(by_kind["ed"].start - 1308.0) <= 4.0
    assert abs(by_kind["ed"].end - 1398.0) <= 4.0
    # 14:09..15:18 BGM must NOT hijack ED or emit a false lyric
    assert all(not (840.0 <= s.start <= 920.0) for s in segs)
