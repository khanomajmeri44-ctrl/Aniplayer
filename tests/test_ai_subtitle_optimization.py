"""Regression tests for AI subtitle upgrades:
1. Interleaved multi-speaker simultaneous speech per-speaker grouping + sequential non-overlap guard;
2. Slow speech and sung lyric fragment healing (based on real prod samples);
3. OP/ED/insert-song detection (glossary head+tail + per-batch confirmation + structural fallback);
4. Beautified ASS styling, multi-speaker color distinction, and OP/ED special styles.
"""
from __future__ import annotations

import json
from typing import Any

from ab_monitor.aisubs.asr import WordTiming
from ab_monitor.aisubs.oped import (
    ROLE_ED,
    ROLE_LYRIC,
    ROLE_OP,
    detect_structural_oped,
    resolve_cue_roles,
)
from ab_monitor.aisubs.subtitle_output import build_bilingual_ass, build_bilingual_srt
from ab_monitor.aisubs.timeline import build_cues
from ab_monitor.aisubs.translation import build_glossary, translate_batch


def test_interleaved_multi_speaker_words_assemble_into_coherent_overlapping_cues() -> None:
    """Two characters speaking simultaneously produce interleaved word timestamps
    (A1, B1, A2, B2); each speaker must stay coherent on their own track and then
    be paired under the same overlap_id instead of shattering into 1-word shards.
    """
    words = [
        WordTiming(10.00, 10.35, "待って", "speaker_0"),
        WordTiming(10.20, 10.55, "うるさい", "speaker_1"),
        WordTiming(10.45, 10.85, "聞いてよ", "speaker_0"),
        WordTiming(10.65, 11.10, "黙ってろ", "speaker_1"),
        WordTiming(10.90, 11.20, "。", "speaker_0"),
        WordTiming(11.12, 11.30, "！", "speaker_1"),
    ]
    cues = build_cues(words, total_duration=30.0)
    assert len(cues) == 2
    assert cues[0]["speaker"] == "speaker_0" and cues[0]["text"] == "待って聞いてよ。"
    assert cues[1]["speaker"] == "speaker_1" and cues[1]["text"] == "うるさい黙ってろ！"
    assert cues[0].get("overlap_id") and cues[0]["overlap_id"] == cues[1].get("overlap_id")


def test_sequential_short_cross_speaker_turn_does_not_create_fake_overlap() -> None:
    """Reproduces prod sample b303444a (609.44s): speaker_2 ends at 609.60s and
    speaker_1 starts right at 609.60s. MIN_CUE_SECONDS stretching must NOT push
    sequential turns into a fake >=0.3s overlap.
    """
    words = [
        WordTiming(609.44, 609.50, "う", "speaker_2"),
        WordTiming(609.50, 609.60, "わぁ。", "speaker_2"),
        WordTiming(609.60, 609.90, "山盛り", "speaker_1"),
        WordTiming(609.90, 610.60, "おむすび！", "speaker_1"),
    ]
    cues = build_cues(words, total_duration=1400.0)
    assert len(cues) == 2
    assert "overlap_id" not in cues[0] and "overlap_id" not in cues[1]
    assert cues[0]["end"] - cues[1]["start"] < 0.15


def test_slow_ballad_lyrics_and_slow_dialogue_heal_into_complete_lines() -> None:
    """Reproduces prod sample 9b82b498 ED ('お前の涙も俺を止められない。', '諦めはしない。',
    '愛が全てさ。') and slow dialogue ('アルファとベータを' + '破壊する。', '幸せそう' + 'ですね。').
    """
    lyric_words = [
        WordTiming(1313.40, 1313.64, "お前", "speaker_6"),
        WordTiming(1314.24, 1314.24, "の", "speaker_6"),
        WordTiming(1315.70, 1315.98, "涙", "speaker_6"),
        WordTiming(1316.92, 1316.92, "も", "speaker_6"),
        WordTiming(1318.68, 1320.08, "俺を止めら", "speaker_6"),
        WordTiming(1320.58, 1321.40, "れない。", "speaker_6"),
        WordTiming(1365.44, 1365.70, "諦", "speaker_6"),
        WordTiming(1366.56, 1366.70, "め", "speaker_6"),
        WordTiming(1367.16, 1367.60, "はしな", "speaker_6"),
        WordTiming(1368.34, 1368.60, "い。", "speaker_6"),
        WordTiming(1370.72, 1370.90, "愛", "speaker_6"),
        WordTiming(1371.58, 1371.70, "が", "speaker_6"),
        WordTiming(1372.74, 1373.00, "全て", "speaker_6"),
        WordTiming(1373.90, 1374.10, "さ。", "speaker_6"),
    ]
    cues = build_cues(lyric_words, total_duration=1424.0)
    assert [c["text"] for c in cues] == [
        "お前の涙も俺を止められない。",
        "諦めはしない。",
        "愛が全てさ。",
    ]

    slow_dialogue = [
        WordTiming(1404.76, 1405.70, "幸せそう", "speaker_2"),
        WordTiming(1406.24, 1406.94, "ですね。", "speaker_2"),
        WordTiming(1413.24, 1414.56, "アルファとベータを", "speaker_5"),
        WordTiming(1415.48, 1416.40, "破壊する。", "speaker_5"),
    ]
    d_cues = build_cues(slow_dialogue, total_duration=1424.0)
    assert [c["text"] for c in d_cues] == [
        "幸せそうですね。",
        "アルファとベータを破壊する。",
    ]


def test_glossary_head_tail_sampling_and_oped_role_resolution() -> None:
    """Long episode transcripts must keep both head (OP) and tail (ED) in build_glossary,
    and resolve_cue_roles must smooth OP/ED blocks while excluding next-episode previews.
    """
    cues: list[dict[str, Any]] = []
    # Cold open + OP (s0002..s0009, 25s..102s)
    cues.append({"id": "s0001", "start": 5.0, "end": 7.0, "text": "おい、待てよ！", "speaker": "spk0"})
    for idx in range(8):
        cues.append({
            "id": f"s{idx + 2:04d}",
            "start": 25.0 + idx * 10.5,
            "end": 29.0 + idx * 10.5,
            "text": f"最初で最後の願いが動き出す{idx}",
            "speaker": "singer_op",
        })
    # Huge middle dialogue (> 10_000 chars total to force head+tail sampling)
    for idx in range(10, 420):
        cues.append({
            "id": f"s{idx:04d}",
            "start": 130.0 + idx * 2.5,
            "end": 131.8 + idx * 2.5,
            "text": f"これは中盤の長い会話セリフなのですよ第{idx}番目！",
            "speaker": f"spk{idx % 3}",
        })
    # ED (s0420..s0427, 1300s..1382s) + next-episode preview (s0428)
    for idx in range(8):
        cues.append({
            "id": f"s{420 + idx:04d}",
            "start": 1300.0 + idx * 11.0,
            "end": 1304.0 + idx * 11.0,
            "text": f"お前の涙も俺を止められない{idx}",
            "speaker": "singer_ed",
        })
    cues.append({"id": "s0428", "start": 1418.0, "end": 1421.0, "text": "次回、驚愕の真実。", "speaker": "spk0"})

    captured: list[str] = []

    class _GlossaryModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 1200) -> dict[str, Any]:
            captured.append(messages[-1]["content"])
            return {
                "names": [{"ja": "智樹", "zh": "智树"}],
                "terms": [],
                "style": "轻松校园",
                "op_range": {"start_id": "s0002", "end_id": "s0009"},
                # Intentionally include s0428 preview to verify guardrail strips previews!
                "ed_range": {"start_id": "s0420", "end_id": "s0428"},
                "lyric_ids": ["s0200"],
            }

    glossary = build_glossary(_GlossaryModel(), cues, "测试番剧", sleep=lambda _s: None)
    assert "s0002" in captured[0] and "s0427" in captured[0]
    assert "中段台词略" in captured[0]
    assert glossary["op_range"] == {"start_id": "s0002", "end_id": "s0009"}
    assert glossary["ed_range"] == {"start_id": "s0420", "end_id": "s0428"}

    roles = resolve_cue_roles(cues, total_duration=1424.0, glossary=glossary)
    assert roles["s0002"] == ROLE_OP and roles["s0009"] == ROLE_OP
    assert roles["s0420"] == ROLE_ED and roles["s0427"] == ROLE_ED
    assert "s0428" not in roles  # Next-episode preview stripped!
    assert roles["s0200"] == ROLE_LYRIC

    # Structural fallback also detects both OP and ED without LLM glossary.
    structural = detect_structural_oped(cues, total_duration=1424.0)
    assert ROLE_OP in structural and ROLE_ED in structural


def test_translate_batch_passes_song_roles_and_collects_role_overrides() -> None:
    cues = [
        {"id": "s0001", "text": "最初で最後の好き"},
        {"id": "s0002", "text": "おはよう"},
    ]
    seen_payloads: list[dict[str, Any]] = []

    class _Model:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            seen_payloads.append(json.loads(messages[-1]["content"]))
            return {"lines": [
                {"id": "s0001", "zh": "最初亦是最后的爱恋", "role": "op"},
                {"id": "s0002", "zh": "早上好"},
            ]}

    outcome = translate_batch(_Model(), cues, title="测试", roles={"s0001": "op"})
    assert seen_payloads[0]["lines"][0]["role"] == "op"
    assert "role" not in seen_payloads[0]["lines"][1]
    assert outcome.roles == {"s0001": "op"}


def test_ass_and_srt_render_special_op_ed_lyric_styles_and_coexist_with_dialogue() -> None:
    cues = [
        {"id": "s0001", "start": 25.0, "end": 30.0, "text": "最初で最後の好き", "role": "op", "overlap_id": "ov001"},
        {"id": "s0002", "start": 26.0, "end": 29.0, "text": "行こう！", "role": "dialogue", "overlap_id": "ov001"},
        {"id": "s0003", "start": 700.0, "end": 705.0, "text": "星の降る夜に", "role": "lyric"},
        {"id": "s0004", "start": 1313.0, "end": 1321.0, "text": "お前の涙も俺を止められない。", "role": "ed"},
    ]
    translations = {
        "s0001": "最初亦是最后的喜欢",
        "s0002": "走吧！",
        "s0003": "在星辰坠落的夜晚",
        "s0004": "你的泪水也无法阻挡我",
    }
    ass = build_bilingual_ass(cues, translations, title="天降之物")
    assert "Title: 天降之物" in ass
    assert ",OP_CN," in ass and ",OP_JP," in ass and "\\fad(200,240)\\blur0.8" in ass
    assert ",ED_CN," in ass and ",ED_JP," in ass and "\\fad(260,320)\\blur0.9" in ass
    assert ",LYRIC_CN," in ass and ",LYRIC_JP," in ass and "\\fad(220,260)\\blur0.8" in ass
    # s0002 overlapped with OP s0001: OP is rendered at top, so s0002 renders cleanly at bottom normal position!
    dialogue_lines = [line for line in ass.splitlines() if "走吧！" in line]
    assert len(dialogue_lines) == 1 and ",CN," in dialogue_lines[0] and "\\pos(960,1002)" in dialogue_lines[0]

    srt = build_bilingual_srt(cues, translations)
    assert "♪ 最初亦是最后的喜欢" in srt
    assert "♪ 你的泪水也无法阻挡我" in srt
    assert "♪ 走吧！" not in srt


def test_same_speaker_consecutive_and_interleaved_cues_never_overlap() -> None:
    """Reproduces prod ep8 d27a1a8f (363.94s '命令。' + 364.00s 'ニンフ。') and
    640cb660 (speaker_1 sandwiching speaker_0 at 479.248s / 479.588s):
    same speaker must NEVER have two cues displayed simultaneously, and tiny
    cross-speaker boundary bleeds (<0.3s) must be strictly clamped.
    """
    # 1) Same speaker ultra-short exclamation right before next sentence
    cues_tight = build_cues([
        WordTiming(363.94, 363.99, "命令。", "speaker_0"),
        WordTiming(364.00, 364.50, "ニンフ。", "speaker_0"),
    ], total_duration=1400.0)
    assert len(cues_tight) == 1
    assert cues_tight[0]["text"] == "命令。ニンフ。"

    # 2) Same speaker two longer sentences with another speaker speaking in between
    cues_sandwiched = build_cues([
        WordTiming(479.00, 479.60, "やー、私ー、ちょっと待ってよ！", "speaker_1"),
        WordTiming(479.40, 480.30, "やれー、もっとやれー！", "speaker_0"),
        WordTiming(479.55, 480.40, "あー、そんなひどいよ！", "speaker_1"),
    ], total_duration=600.0)
    spk1 = [c for c in cues_sandwiched if c.get("speaker") == "speaker_1"]
    for i in range(len(spk1) - 1):
        assert spk1[i]["end"] <= spk1[i + 1]["start"] + 1e-6

    # 3) Cross-speaker tiny boundary bleed (< 0.3s) must be clamped, not left unmarked & overlapping
    cues_bleed = build_cues([
        WordTiming(144.60, 145.18, "え？", "speaker_6"),
        WordTiming(145.08, 145.78, "イカロス、待って！", "speaker_0"),
    ], total_duration=300.0)
    assert len(cues_bleed) == 2
    assert "overlap_id" not in cues_bleed[0]
    assert cues_bleed[0]["end"] <= cues_bleed[1]["start"]


def test_bilingual_ass_to_vtt_merges_cn_jp_without_overlap_and_preserves_top_region() -> None:
    """Bilingual ASS (CN + JP at same timestamp) must convert into ONE multi-line
    WebVTT cue (CN above JP), and adjust_vtt_for_player must NOT crush top OP/ED
    cues or simultaneous overlapping cues onto the same vertical line%.
    """
    from ab_monitor.playback.subtitle_rules import adjust_vtt_for_player, ass_to_vtt

    cues = [
        {"id": "s0001", "start": 25.0, "end": 30.0, "text": "最初で最後の好き", "role": "op"},
        {"id": "s0002", "start": 26.0, "end": 29.0, "text": "ニンフ！", "role": "dialogue"},
        {"id": "s0003", "start": 50.0, "end": 53.0, "text": "待ってくれよ、まだ話があるんだ！", "overlap_id": "ov001", "speaker": "A"},
        {"id": "s0004", "start": 50.5, "end": 53.5, "text": "うるさいな、今は聞きたくない！", "overlap_id": "ov001", "speaker": "B"},
    ]
    translations = {
        "s0001": "最初亦是最后的喜欢",
        "s0002": "宁芙！",
        "s0003": "等一下，我还有话要对你说！",
        "s0004": "吵死了，我现在不想听你说！",
    }
    ass = build_bilingual_ass(cues, translations, title="天降之物")
    vtt = ass_to_vtt(ass)

    # 1) Bilingual CN + JP merged cleanly into ONE cue per dialogue/song, CN above JP!
    assert "宁芙！\nニンフ！" in vtt
    assert "最初亦是最后的喜欢\n最初で最後の好き" in vtt
    assert vtt.count("00:00:26.000 --> 00:00:29.000") == 1

    # 2) After adjust_vtt_for_player(line=88, size=100):
    adjusted = adjust_vtt_for_player(vtt, offset=0.0, line=88, size=100)
    blocks = [b for b in adjusted.strip().split("\n\n") if "-->" in b]
    op_block = next(b for b in blocks if "最初亦是最后的喜欢" in b)
    nymph_block = next(b for b in blocks if "宁芙！" in b)
    ov_a = next(b for b in blocks if "等一下" in b)
    ov_b = next(b for b in blocks if "吵死了" in b)

    # Top OP cue stays at the top (NOT pulled down to line:88%!)
    assert "x-region:top" in op_block and "line:88%" not in op_block
    # Bottom dialogue cue is at line:88% with two cleanly stacked lines
    assert "line:88%" in nymph_block and "宁芙！\nニンフ！" in nymph_block
    # Simultaneous stacked speakers at 50..53.5s get distinct non-colliding line:% values!
    import re
    line_a = float(re.search(r"line:([\d.]+)%", ov_a).group(1))  # type: ignore[union-attr]
    line_b = float(re.search(r"line:([\d.]+)%", ov_b).group(1))  # type: ignore[union-attr]
    assert abs(line_a - line_b) >= 10.0


def test_elevenlabs_disables_audio_event_tagging_and_supports_diarize_override(tmp_path: Any) -> None:
    """ElevenLabs Scribe defaults tag_audio_events=true, which collapses entire 90s
    OP/ED songs into a single `[オープニング音楽]` event (prod ep9 36a7d9af).
    Requests must explicitly send tag_audio_events=false, and song rescue must
    be able to disable diarization via diarize=False.
    """
    from ab_monitor.aisubs.asr import TranscriptionClient
    from ab_monitor.aisubs.config import resolve_config

    class _FakeResp:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload

        def read(self) -> bytes:
            return self._payload

        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *_args: Any) -> bool:
            return False

    class _FakeOpener:
        def __init__(self) -> None:
            self.bodies: list[bytes] = []

        def open(self, request: Any, timeout: float = 0.0) -> _FakeResp:
            del timeout
            self.bodies.append(bytes(request.data or b""))
            payload = json.dumps({
                "language_code": "jpn",
                "text": "涙がこぼれる",
                "audio_duration_secs": 90.0,
                "words": [
                    {"text": "涙がこぼれる", "type": "word", "start": 2.0, "end": 4.2, "speaker_id": "speaker_0"},
                ],
            }).encode("utf-8")
            return _FakeResp(payload)

    audio = tmp_path / "sample.flac"
    audio.write_bytes(b"fLaCmock")
    opener = _FakeOpener()
    config = resolve_config({
        "enabled": True,
        "provider": "elevenlabs",
        "elevenlabs_api_key": "el-test-key",
        "elevenlabs_model": "scribe_v2",
        "language": "ja",
    })
    client = TranscriptionClient(config, opener=opener)

    # Normal chunk: diarize=true + tag_audio_events=false
    client.transcribe(audio, language="ja", filename="chunk.flac", offset=0.0)
    body_default = opener.bodies[0].decode("utf-8", "replace")
    assert 'name="tag_audio_events"\r\n\r\nfalse' in body_default
    assert 'name="diarize"\r\n\r\ntrue' in body_default

    # Song gap rescue: diarize=false + tag_audio_events=false
    client.transcribe(audio, language="ja", filename="song.flac", offset=1260.0, diarize=False)
    body_rescue = opener.bodies[1].decode("utf-8", "replace")
    assert 'name="tag_audio_events"\r\n\r\nfalse' in body_rescue
    assert 'name="diarize"\r\n\r\nfalse' in body_rescue


def test_ep9_ed_gap_detection_and_post_credits_stinger_never_misclassified_as_ed() -> None:
    """Reproduces prod ep9 (36a7d9af0946c341c5b495cb):
    - Dialogue ends at 1260.22s (`あれはひょっとしてプロポーズだったのでは?`)
    - 94.6s ED gap (1260.22s -> 1354.82s) where Scribe dropped the entire song
    - Post-credits stinger (s0399..s0420, 1354.82s..1412.80s): single-speaker slow
      underwater monologue by Chaos (`あ、光ってる。`, `消えちゃった。`, `これが愛なの?`...)
    Must:
    1. Detect the exact 94.6s ED gap via find_oped_asr_gaps;
    2. NEVER classify the post-credits stinger as ED in detect_structural_oped;
    3. Respect glossary.oped_analyzed=True (even after merge_glossaries with cross-season memory).
    """
    from ab_monitor.aisubs.oped import find_oped_asr_gaps
    from ab_monitor.aisubs.series_memory import merge_glossaries

    duration = 1424.4
    words = [
        WordTiming(5.0, 7.0, "おはよう。", "speaker_0"),
        # OP exists (40..125s) so only ED gap should be flagged
        WordTiming(42.0, 45.0, "最初で最後の願い", "speaker_1"),
        WordTiming(80.0, 84.0, "動き出す世界", "speaker_1"),
        WordTiming(120.0, 124.0, "君と歩く明日", "speaker_1"),
        # Regular episode dialogue up to 1260.22s
        WordTiming(600.0, 603.0, "智樹くん、待って。", "speaker_0"),
        WordTiming(1257.0, 1260.22, "あれはひょっとしてプロポーズだったのでは？", "speaker_2"),
        # 94.6s ED gap here! Then post-credits stinger at 1354.82..1412.80s:
        WordTiming(1354.82, 1356.10, "あ、光ってる。", "speaker_3"),
        WordTiming(1361.40, 1362.50, "消えちゃった。", "speaker_3"),
        WordTiming(1366.80, 1368.30, "ものすごい水圧。", "speaker_3"),
        WordTiming(1372.00, 1373.40, "頭蓋骨が痛い。", "speaker_3"),
        WordTiming(1377.50, 1379.10, "お魚さんたち、痛い？", "speaker_3"),
        WordTiming(1383.20, 1384.90, "苦しいのね。", "speaker_3"),
        WordTiming(1388.40, 1390.00, "これが愛なの？", "speaker_3"),
        WordTiming(1394.10, 1396.00, "そうか、もっと知らなくちゃ。", "speaker_3"),
        WordTiming(1400.20, 1402.00, "マスターに教えてあげる。", "speaker_3"),
        WordTiming(1407.00, 1408.80, "痛いなあ。", "speaker_3"),
        WordTiming(1411.00, 1412.80, "でも、あったかい。", "speaker_3"),
    ]
    gaps = find_oped_asr_gaps(words, duration)
    assert len(gaps) == 1
    kind, gap_start, gap_end = gaps[0]
    assert kind == ROLE_ED
    assert 1259.5 <= gap_start <= 1261.5
    assert 1353.5 <= gap_end <= 1355.5

    # Build cues matching prod ep9 structure
    cues: list[dict[str, Any]] = [
        {"id": "s0001", "start": 5.0, "end": 7.0, "text": "おはよう。", "speaker": "speaker_0"},
        {"id": "s0398", "start": 1257.0, "end": 1260.22, "text": "あれはひょっとしてプロポーズだったのでは？", "speaker": "speaker_2"},
    ]
    stinger_lines = [
        (1354.82, 1356.10, "あ、光ってる。"),
        (1361.40, 1362.50, "消えちゃった。"),
        (1366.80, 1368.30, "ものすごい水圧。"),
        (1372.00, 1373.40, "頭蓋骨が痛い。"),
        (1377.50, 1379.10, "お魚さんたち、痛い？"),
        (1383.20, 1384.90, "苦しいのね。"),
        (1388.40, 1390.00, "これが愛なの？"),
        (1394.10, 1396.00, "そうか、もっと知らなくちゃ。"),
        (1400.20, 1402.00, "マスターに教えてあげる。"),
        (1407.00, 1408.80, "痛いなあ。"),
        (1411.00, 1412.80, "でも、あったかい。"),
    ]
    for offset, (s, e, text) in enumerate(stinger_lines):
        cues.append({"id": f"s{399 + offset:04d}", "start": s, "end": e, "text": text, "speaker": "speaker_3"})

    # 1) Even without LLM glossary, structural detector must NOT mark stinger as ED!
    structural = detect_structural_oped(cues, total_duration=duration)
    assert ROLE_ED not in structural

    # 2) When LLM build_glossary explicitly returns ed_range=None, oped_analyzed=True is set
    #    and survives merge_glossaries with cross-season memory.
    class _Ep9GlossaryModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 1600) -> dict[str, Any]:
            del messages, max_tokens
            return {
                "names": [{"ja": "カオス", "zh": "卡俄斯"}],
                "terms": [],
                "style": "轻快搞笑带悬疑",
                "op_range": None,
                "ed_range": None,
                "lyric_ids": [],
            }

    prior = {"names": [{"ja": "智樹", "zh": "智树"}], "terms": [], "style": ""}
    glossary = build_glossary(_Ep9GlossaryModel(), cues, "天降之物f", sleep=lambda _s: None, prior_glossary=prior)
    assert glossary.get("oped_analyzed") is True
    merged_again = merge_glossaries(prior, glossary)
    assert merged_again.get("oped_analyzed") is True

    roles = resolve_cue_roles(cues, total_duration=duration, glossary=glossary)
    assert roles == {}


def test_rescue_song_gaps_recovers_missing_ed_and_skips_silent_gap(tmp_path: Any, monkeypatch: Any) -> None:
    """AiSubtitleService._rescue_song_gaps must:
    1. Extract and transcribe a non-silent 94s ED gap with diarize=False and speaker='song_ed';
    2. Merge rescued ED words cleanly so downstream timeline + ASS keep ED in ED_CN/ED_JP
       while keeping the post-credits stinger in normal CN/JP dialogue;
    3. Skip a genuinely silent gap (mean_volume < -42 dB) without invoking ASR;
    4. Skip already-checked gaps idempotently on rerun.
    """
    import subprocess

    from ab_monitor.aisubs import service as service_module
    from ab_monitor.aisubs.asr import AsrChunkResult, merge_chunk_results
    from ab_monitor.aisubs.config import resolve_config
    from ab_monitor.aisubs.service import AiSubtitleService

    video_path = tmp_path / "ep09.mkv"
    video_path.write_bytes(b"fake-mkv")
    artifacts_dir = tmp_path / "artifacts"

    class _DummyContext:
        def checkpoint(self) -> None:
            return None

    class _FakeClient:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        def transcribe(
            self,
            audio_path: Any,
            *,
            language: str,
            prompt: str = "",
            filename: str | None = None,
            offset: float = 0.0,
            diarize: bool = True,
        ) -> AsrChunkResult:
            self.calls.append({"offset": offset, "diarize": diarize, "filename": filename, "language": language})
            return AsrChunkResult(
                offset=offset,
                duration=93.0,
                language=language,
                text="かけがえのない君の笑顔 ずっと守りたい",
                words=[
                    WordTiming(offset + 5.0, offset + 7.2, "かけがえのない"),
                    WordTiming(offset + 7.5, offset + 9.4, "君の笑顔"),
                    WordTiming(offset + 15.0, offset + 18.0, "ずっと守りたい"),
                ],
                usage_seconds=93.0,
                cost_usd=0.002,
            )

    volumedetect_stderr = [b"[Parsed_volumedetect_0] mean_volume: -16.4 dB\n"]
    ffmpeg_commands: list[list[str]] = []

    def _fake_run_probe(cmd: list[str], path: Any, timeout: float = 0.0) -> subprocess.CompletedProcess[bytes]:
        del path, timeout
        ffmpeg_commands.append(list(cmd))
        if "volumedetect" in cmd:
            return subprocess.CompletedProcess(cmd, 0, b"", volumedetect_stderr[0])
        out_path = Path(cmd[-1])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"fLaC-rescued")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    from pathlib import Path
    monkeypatch.setattr(service_module.MEDIA_STORAGE_GUARD, "run_probe", _fake_run_probe)

    svc = AiSubtitleService(
        runtime=object(),
        ffmpeg_path=lambda: "ffmpeg",
        ffprobe_path=lambda: "ffprobe",
        artifacts_dir=lambda: artifacts_dir,
    )
    monkeypatch.setattr(svc, "_advance", lambda *_a, **_kw: None)

    config = resolve_config({"enabled": True, "provider": "elevenlabs", "elevenlabs_api_key": "k"})
    primary_chunk = AsrChunkResult(
        offset=0.0,
        duration=1424.4,
        planned_duration=1424.4,
        language="ja",
        text="dialogue + stinger",
        words=[
            WordTiming(45.0, 48.0, "OPの歌詞だよ", "speaker_1"),
            WordTiming(78.0, 81.0, "OPの錆だよ", "speaker_1"),
            WordTiming(110.0, 114.0, "OPの続きだよ", "speaker_1"),
            WordTiming(1257.0, 1260.22, "あれはプロポーズだったのでは？", "speaker_2"),
            WordTiming(1354.82, 1356.10, "あ、光ってる。", "speaker_3"),
            WordTiming(1361.40, 1362.50, "消えちゃった。", "speaker_3"),
        ],
        usage_seconds=1424.4,
    )
    client = _FakeClient()
    state: dict[str, Any] = {}
    results, stored, cost, usage, checked, rescued_count = svc._rescue_song_gaps(
        "job-1", "tok-1", state, _DummyContext(), config, client,  # type: ignore[arg-type]
        video_path, {"index": 1}, 1424.4, "天降之物f", "cachekey123456789012345678", "ja",
        [primary_chunk], [service_module._chunk_to_stored(primary_chunk)],
        already_checked_offsets=set(),
        cost_total=0.01,
        usage_total=1424.4,
    )
    assert rescued_count == 1
    assert len(client.calls) == 1
    assert client.calls[0]["diarize"] is False
    assert any("highpass=f=150,lowpass=f=6500,dynaudnorm=f=150:g=15" in cmd for cmd in ffmpeg_commands)
    assert cost > 0.01 and usage > 1424.4
    assert len(results) == 2 and len(stored) == 2
    assert all(w.speaker == "song_ed" for w in results[1].words)

    merged_words, _ = merge_chunk_results(results, overlap_seconds=1.5)
    cues = build_cues(merged_words, total_duration=1424.4)
    texts = [c["text"] for c in cues]
    assert any("かけがえのない" in t for t in texts)
    assert any("あ、光ってる。" in t for t in texts)

    # Idempotent: rerunning with already_checked_offsets makes zero extra calls.
    _, _, _, _, _, rescued_again = svc._rescue_song_gaps(
        "job-1", "tok-1", state, _DummyContext(), config, client,  # type: ignore[arg-type]
        video_path, {"index": 1}, 1424.4, "天降之物f", "cachekey123456789012345678", "ja",
        [primary_chunk], [service_module._chunk_to_stored(primary_chunk)],
        already_checked_offsets=checked,
        cost_total=cost,
        usage_total=usage,
    )
    assert rescued_again == 0 and len(client.calls) == 1

    # Silent gap (< -42 dB) must be skipped without calling ASR!
    volumedetect_stderr[0] = b"[Parsed_volumedetect_0] mean_volume: -68.2 dB\n"
    _, _, _, _, checked_silent, rescued_silent = svc._rescue_song_gaps(
        "job-1", "tok-1", state, _DummyContext(), config, client,  # type: ignore[arg-type]
        video_path, {"index": 1}, 1424.4, "天降之物f", "cachekey123456789012345678", "ja",
        [primary_chunk], [service_module._chunk_to_stored(primary_chunk)],
        already_checked_offsets=set(),
        cost_total=0.01,
        usage_total=1424.4,
    )
    assert rescued_silent == 0 and len(client.calls) == 1 and len(checked_silent) == 1


def test_overlap_aware_batching_never_splits_simultaneous_group() -> None:
    """build_translation_batches must keep all members of an overlap_id group inside
    the same batch even when batch_size lands right between them.
    """
    from ab_monitor.aisubs.translation import build_translation_batches

    cues = [
        {"id": f"s{i:04d}", "text": f"台词{i}"}
        for i in range(1, 13)
    ]
    # Overlap group straddles the boundary at index 8 (batch_size=8 -> s0008, s0009, s0010)
    cues[7]["overlap_id"] = "ov001"
    cues[8]["overlap_id"] = "ov001"
    cues[9]["overlap_id"] = "ov001"

    batches = build_translation_batches(cues, batch_size=8)
    assert len(batches) == 2
    batch0_ids = [c["id"] for c in batches[0]]
    batch1_ids = [c["id"] for c in batches[1]]
    assert {"s0008", "s0009", "s0010"}.issubset(set(batch0_ids))
    assert batch1_ids == ["s0011", "s0012"]


def test_multi_speaker_overlap_translation_passes_speaker_relations_continuations_and_lookahead() -> None:
    """Multi-speaker simultaneous speech translation must pass:
    1. Compact speaker tags (S0/S1/S2);
    2. Actual time-overlapping partners with speaker + rel ('unison' / 'interrupted_by' / 'interrupts'),
       filtering out non-overlapping transitive cluster peers;
    3. 'continues_from' when a speaker resumes after an interruption (S1 -> S2 -> S1);
    4. Speaker-tagged '前文' and read-only '后文' lookahead context;
    5. Prompt guidance for unison alignment, overlap ASR correction, and strict dialogue vs ambient.
    """
    from ab_monitor.aisubs.translation import format_context_line

    cues = [
        # Transitive cluster ov001: s0001 overlaps s0002 (interrupted_by/interrupts),
        # s0002 overlaps s0003, while s0001 does NOT overlap s0003 in time!
        {"id": "s0001", "start": 10.00, "end": 11.40, "speaker": "speaker_1", "text": "ちょっと待って、それは", "overlap_id": "ov001"},
        {"id": "s0002", "start": 10.70, "end": 12.10, "speaker": "speaker_0", "text": "うるさい黙れ！", "overlap_id": "ov001"},
        {"id": "s0003", "start": 11.50, "end": 12.60, "speaker": "speaker_1", "text": "私が先に言ったのに！", "overlap_id": "ov001"},
        # Unison exclamation (reproducing prod 36a7d9af '主?' vs 'ヌシ?' / d27a1a8f 'イカロス' vs 'ピカロス')
        {"id": "s0004", "start": 20.00, "end": 21.10, "speaker": "speaker_3", "text": "イカロスお姉さん。", "overlap_id": "ov002"},
        {"id": "s0005", "start": 20.05, "end": 21.20, "speaker": "speaker_0", "text": "ピカロスお姉さま。", "overlap_id": "ov002"},
    ]
    prev_ctx = [format_context_line({"speaker": "speaker_1", "text": "ねえ聞いて"}, zh="喂听我说")]
    next_ctx = [format_context_line({"speaker": "speaker_0", "text": "もう知らない！"})]
    seen_payloads: list[dict[str, Any]] = []
    seen_systems: list[str] = []

    class _Model:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            seen_systems.append(messages[0]["content"])
            seen_payloads.append(json.loads(messages[-1]["content"]))
            return {"lines": [
                {"id": "s0001", "zh": "等一下，那是——", "layout": "dialogue"},
                {"id": "s0002", "zh": "吵死了闭嘴！", "layout": "dialogue"},
                {"id": "s0003", "zh": "明明是我先说的！", "layout": "dialogue"},
                {"id": "s0004", "zh": "伊卡洛斯姐姐。", "layout": "dialogue"},
                {"id": "s0005", "zh": "伊卡洛斯姐姐大人。", "layout": "dialogue", "src": "イカロスお姉さま。"},
            ]}

    outcome = translate_batch(
        _Model(), cues, title="天降之物f",
        previous_lines=prev_ctx, next_lines=next_ctx,
        glossary={"names": [{"ja": "イカロス", "zh": "伊卡洛斯"}], "terms": [], "style": ""},
    )
    payload = seen_payloads[0]
    rows = {row["id"]: row for row in payload["lines"]}

    # Compact speaker tags
    assert rows["s0001"]["speaker"] == "S1"
    assert rows["s0002"]["speaker"] == "S0"
    assert rows["s0004"]["speaker"] == "S3"

    # Actual time-overlap filtering + directional relation
    assert rows["s0001"]["overlap"] == [{"id": "s0002", "text": "うるさい黙れ！", "speaker": "S0", "rel": "interrupted_by"}]
    assert {p["id"]: p["rel"] for p in rows["s0002"]["overlap"]} == {
        "s0001": "interrupts",
        "s0003": "interrupted_by",
    }
    assert rows["s0003"]["overlap"] == [{"id": "s0002", "text": "うるさい黙れ！", "speaker": "S0", "rel": "interrupts"}]
    assert rows["s0004"]["overlap"] == [{"id": "s0005", "text": "ピカロスお姉さま。", "speaker": "S0", "rel": "unison"}]
    assert rows["s0005"]["overlap"] == [{"id": "s0004", "text": "イカロスお姉さん。", "speaker": "S3", "rel": "unison"}]

    # Same-speaker continuation across interruption (S1 -> S0 -> S1)
    assert rows["s0003"]["continues_from"] == {"id": "s0001", "text": "ちょっと待って、それは"}
    assert "continues_from" not in rows["s0001"]
    assert "continues_from" not in rows["s0002"]

    # Previous + lookahead context carried cleanly
    assert payload["前文"] == ["[S1] ねえ聞いて => 喂听我说"]
    assert payload["后文"] == ["[S0] もう知らない！"]

    # Overlap ASR correction captured
    assert outcome.corrections == {"s0005": "イカロスお姉さま。"}
    assert outcome.layouts["s0005"] == "dialogue"

    # Prompt includes simultaneous translation rules
    sys_prompt = seen_systems[0]
    assert "continues_from" in sys_prompt
    assert "unison" in sys_prompt
    assert "同屏精简" in sys_prompt


def test_timeline_drops_punctuation_only_noise_and_heals_split_katakana_name() -> None:
    """Reproduces prod 2fe207cf:
    - s0177 ('開けなさい、ニン') + s0178 ('フ。') must heal into '開けなさい、ニンフ。';
    - s0423 ('-') pure symbol noise must be dropped instead of creating a fake overlap.
    """
    words = [
        WordTiming(582.15, 583.31, "開けなさい、ニン", "speaker_4"),
        WordTiming(584.40, 584.90, "フ。", "speaker_4"),
        WordTiming(1402.12, 1402.40, "-", "speaker_0"),
        WordTiming(1402.16, 1403.30, "ここにいれば安心よ。", "speaker_4"),
    ]
    cues = build_cues(words, total_duration=1424.0)
    assert [c["text"] for c in cues] == [
        "開けなさい、ニンフ。",
        "ここにいれば安心よ。",
    ]
    assert all("overlap_id" not in c for c in cues)



