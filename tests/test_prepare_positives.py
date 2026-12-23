"""Unit tests for tools/song_detector/prepare_positives.py."""
from __future__ import annotations

from pathlib import Path

from tools.song_detector.prepare_positives import (
    classify_track,
    dedupe_tracks,
    normalize_track_key,
    parse_lrc_file,
)


def test_parse_lrc_supports_dot_and_colon_timestamps_and_pure_music(tmp_path: Path) -> None:
    lrc_colon = tmp_path / "laplacian.lrc"
    lrc_colon.write_text(
        '{"t":0,"c":[{"tx":"作词: "},{"tx":"緒乃ワサビ"}]}\n'
        "[00:05:10]音もなくこぼれ落ちた涙\n"
        "[00:10:50]月だけがその行方を知る\n"
        "[00:18:71]遠く響く声\n"
        "[00:25:00]夜明け前の空\n",
        encoding="utf-8",
    )
    info = parse_lrc_file(lrc_colon)
    assert info["is_pure_music"] is False
    assert info["text_lines"] == 4
    assert info["timestamps"] == [5.1, 10.5, 18.71, 25.0]

    lrc_pure = tmp_path / "ost.lrc"
    lrc_pure.write_text('{"t":0,"c":[{"tx":"作曲: "},{"tx":"久石譲"}]}\n[00:05.00]纯音乐，请欣赏\n', encoding="utf-8")
    pinfo = parse_lrc_file(lrc_pure)
    assert pinfo["is_pure_music"] is True
    assert pinfo["text_lines"] == 0


def test_classify_track_routes_pure_ost_exceptions_and_karaoke(tmp_path: Path) -> None:
    ost = tmp_path / "久石譲 - あの夏へ.flac"
    assert classify_track(ost, {"exists": True, "is_pure_music": True, "text_lines": 0, "timestamps": []})[0] == "hard_neg_ost"

    # Vocaloid / humming / choir / anime-OP exceptions must NEVER enter hard_neg_ost.
    for bad_name in (
        "daniwellP,桃音モモ - Nyan Cat.flac",
        "神前暁 - フンフンフン♪だよ、らき☆すた.flac",
        "梶浦由記 - M01.flac",
        "鴇沢直 - BRYNHILDR IN THE DARKNESS -EJECTRO Extended-.mp3",
    ):
        assert classify_track(tmp_path / bad_name, {"exists": True, "is_pure_music": True, "text_lines": 0, "timestamps": []})[0] == "quarantine"

    # Karaoke filename with lyrics attached must be quarantined, not positive.
    karaoke = tmp_path / "Scatman John - Scatman (Karaoke).flac"
    assert classify_track(karaoke, {"exists": True, "is_pure_music": False, "text_lines": 80, "timestamps": [1.0, 2.0, 3.0, 4.0]})[0] == "quarantine"

    # Untimed long lyric file (e.g., Hanser - 勇者) stays positive.
    untimed = tmp_path / "Hanser - 勇者.flac"
    assert classify_track(untimed, {"exists": True, "is_pure_music": False, "text_lines": 120, "timestamps": []})[0] == "positive"


def test_dedupe_tracks_prefers_non_numbered_flac(tmp_path: Path) -> None:
    (tmp_path / "Song A.flac").write_bytes(b"1" * 1000)
    (tmp_path / "Song A (1).flac").write_bytes(b"1" * 2000)
    (tmp_path / "Song A.lrc").write_text("[00:01.00]a", encoding="utf-8")
    (tmp_path / "Song B.mp3").write_bytes(b"2" * 500)
    sub = tmp_path / "SongsDownload"
    sub.mkdir()
    (sub / "Song B.flac").write_bytes(b"2" * 1500)
    assert normalize_track_key("Song A (2)") == "song a"

    chosen, dropped = dedupe_tracks(tmp_path)
    assert dropped == 2
    names = {p.name for p in chosen}
    assert names == {"Song A.flac", "Song B.flac"}
