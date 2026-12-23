"""Focused unit tests for tools/song_detector/extract_nas_dataset.py."""
from __future__ import annotations

from tools.song_detector.extract_nas_dataset import (
    dialogue_stats_in_window,
    is_val_series,
    parse_ass_text,
    parse_episode_number,
    subtract_intervals,
)


def test_parse_episode_number_and_skip_non_episodes() -> None:
    assert parse_episode_number("[Nix-Raws] Anime S01E09 [1080p].mkv", None) == 9
    assert parse_episode_number("[SAIO-Raws] Gin no Saji 04 [BD 1920x1080].mkv", None) == 4
    assert parse_episode_number("第12话.mkv", None) == 12
    assert parse_episode_number("Ep05.mkv", 5.0) == 5
    # Non-episode extras must be excluded.
    assert parse_episode_number("NCOP01 [1080p].mkv", 1.0) is None
    assert parse_episode_number("NCED [BD].mkv", None) is None
    assert parse_episode_number("PV02.mkv", None) is None
    assert parse_episode_number("OVA 01.mkv", 1.0) is None


def test_subtract_intervals_respects_guard_bands() -> None:
    # OP at 60..150 (+/-15 -> 45..165), ED at 1320..1410 (+/-15 -> 1305..1425), plus 0..20 and end-25..end
    holes = [(0.0, 20.0), (45.0, 165.0), (1305.0, 1425.0), (1395.0, 1420.0)]
    safe = subtract_intervals(1420.0, holes, min_len=25.0)
    assert safe == [(20.0, 45.0), (165.0, 1305.0)]


def test_parse_ass_separates_songs_from_dialogue_and_skips_ai() -> None:
    ass = "\n".join([
        "[Script Info]",
        "Title: Human Fansub",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        "Dialogue: 0,0:01:00.00,0:01:10.00,OPJP,,0,0,0,,Song 1",
        "Dialogue: 0,0:01:15.00,0:01:28.00,OPJP,,0,0,0,,Song 2",
        "Dialogue: 0,0:01:35.00,0:01:50.00,OPJP,,0,0,0,,Song 3",
        "Dialogue: 0,0:01:55.00,0:02:20.00,OPJP,,0,0,0,,Song 4",
        "Dialogue: 0,0:04:00.00,0:04:05.00,Default,,0,0,0,,Line A",
        "Dialogue: 0,0:04:07.00,0:04:12.00,Default,,0,0,0,,Line B",
    ])
    songs, dialogue = parse_ass_text(ass, duration=1420.0)
    assert len(songs) == 1
    assert songs[0]["kind"] == "op"
    assert songs[0]["start"] == 60.0 and songs[0]["end"] == 140.0
    assert dialogue == [(240.0, 245.0), (247.0, 252.0)]

    cov, max_gap, n_cues = dialogue_stats_in_window(dialogue, 240.0, 255.0)
    assert n_cues == 2
    assert abs(cov - (10.0 / 15.0)) < 1e-3
    assert abs(max_gap - 3.0) < 1e-3

    # Self-generated AI subs must be ignored completely.
    ai_ass = "[Script Info]\nTitle: [aniplayer生成]\n" + ass
    assert parse_ass_text(ai_ass, duration=1420.0) == ([], [])


def test_pinned_hard_series_always_in_val() -> None:
    assert is_val_series(646154, "世界最强的魔女，就此开始") is True
    assert is_val_series(999999, "天降之物f") is True
