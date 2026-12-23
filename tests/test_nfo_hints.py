"""_nfo_hints: 单集 NFO 的 bangumiid 是单集 id, 不得当作条目 subject hint。

2026-09-30 幽灵番剧 media-194: 旋转少女(2015, 12 集)目录里每集 NFO 携带
<bangumiid>462703..462710</bangumiid>(单集 id), 旧逻辑把最后一次读到的
462710 当 subject hint(1.0 直通采用)——恰好是 1977 年的另一部番。
"""
from __future__ import annotations

from pathlib import Path

from ab_monitor.services.media_library import MediaLibraryService

EPISODE_NFO = """<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<episodedetails>
  <title>[红旅首发www.hltm.cc][旋转少女][THE ROLLING GIRLS][01][GB][1280×720][MP4]</title>
  <originaltitle>キング·オブ·ルーキー</originaltitle>
  <year>2015</year>
  <bangumiid>462703</bangumiid>
  <showtitle>旋转少女</showtitle>
  <episode>1</episode>
  <season>1</season>
</episodedetails>
"""

TVSHOW_NFO = """<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<tvshow>
  <title>旋转少女</title>
  <year>2015</year>
  <bangumiid>110600</bangumiid>
</tvshow>
"""


def test_episode_nfo_does_not_yield_subject_hint(tmp_path: Path) -> None:
    folder = tmp_path / "旋转少女" / "Season 1"
    folder.mkdir(parents=True)
    for episode in range(1, 4):
        (folder / f"ep{episode}.nfo").write_text(EPISODE_NFO.replace("462703", str(462703 + episode)), encoding="utf-8")
    hints = MediaLibraryService._nfo_hints(folder)
    assert hints == {}


def test_tvshow_nfo_still_yields_subject_hint(tmp_path: Path) -> None:
    folder = tmp_path / "旋转少女"
    folder.mkdir(parents=True)
    (folder / "tvshow.nfo").write_text(TVSHOW_NFO, encoding="utf-8")
    hints = MediaLibraryService._nfo_hints(folder)
    assert hints.get("bangumi_subject_id") == 110600


def test_episode_nfo_ignored_but_tvshow_nfo_wins_when_mixed(tmp_path: Path) -> None:
    folder = tmp_path / "旋转少女" / "Season 1"
    folder.mkdir(parents=True)
    (folder / "ep1.nfo").write_text(EPISODE_NFO, encoding="utf-8")
    (folder / "tvshow.nfo").write_text(TVSHOW_NFO, encoding="utf-8")
    hints = MediaLibraryService._nfo_hints(folder)
    assert hints.get("bangumi_subject_id") == 110600
