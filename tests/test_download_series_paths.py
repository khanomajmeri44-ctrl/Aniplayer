"""同系列同一母文件夹的下载落盘规则(rules/download_paths)回归。

生产背景(2026-11-07 用户要求): 同系列番剧的下载散落顶层——剧场版订阅、
小寻下载各自成目录, 「天降之物f」的 agent 下载不与「天降之物」订阅同母。
落盘决策点仅订阅创建/agent 提案执行/agent 下载工具三处构造(网盘取回落媒体
根不在本批), 其余发起方继承订阅存储值, 因此规则集中在 series_save_directory。
"""
from __future__ import annotations

from ab_monitor.rules.download_paths import series_save_directory


def test_tv_titles_with_season_markers_share_franchise_folder() -> None:
    # 「f」= Forte(二期)官方缩写: agent 下载与订阅共享同一母文件夹(生产案例)。
    assert series_save_directory("/downloads", "天降之物f", season=1) == "/downloads/天降之物/Season 2"
    assert series_save_directory("/downloads", "天降之物", season=1) == "/downloads/天降之物/Season 1"
    assert series_save_directory("/downloads", "无职转生Ⅱ", season=1) == "/downloads/无职转生/Season 2"
    # 标题没有季号信息时用调用方的季号回退(订阅 season 字段/提案 target_season)。
    assert series_save_directory("/downloads", "Show", season=2) == "/downloads/Show/Season 2"


def test_kind_subdirs_land_under_franchise_folder() -> None:
    assert (
        series_save_directory("/downloads", "剧场版 天降之物 计时的悲伤女神", season=1)
        == "/downloads/天降之物 计时的悲伤女神/剧场版"
    )
    assert series_save_directory("/downloads", "伪恋 OVA", season=1) == "/downloads/伪恋/OVA"
    assert series_save_directory("/downloads", "出包王女Darkness 总集篇", season=1) == "/downloads/出包王女Darkness/总集篇"


def test_movie_subdir_is_bare_label_not_year_suffixed() -> None:
    """独立验收 CONCERN(2026-11-07): 「剧场版 2011」目录会被扫描器退化成
    条目标题「剧场版 2011」污染刮削搜索词——剧场版子目录必须保持裸标签,
    条目标题回落母文件夹名(含副标题, 可正常刮削)。"""
    for title in ("剧场版 天降之物 计时的悲伤女神", "剧场版 天降之物"):
        assert series_save_directory("/downloads", title, season=1).rsplit("/", 1)[-1] == "剧场版"


def test_series_save_directory_edge_cases() -> None:
    assert series_save_directory("", "天降之物", season=1) == ""
    assert series_save_directory("/downloads", "", season=1) == "/downloads/Unknown/Season 1"
    # 不安全字符清洗与订阅旧规则同用 ab_safe_path_segment; 标题季号优先于回退季号。
    assert series_save_directory("/downloads/", 'Show: "X" 第二季', season=1) == "/downloads/Show X/Season 2"


def test_arc_suffixes_keep_separate_save_directories() -> None:
    """独立验收 P1(2026-11-07): 弧段(丧失篇/夺还篇)集号各自独立, 换源清理按
    「目录全等+集号+TV/SP」匹配旧任务——归并进同一母文件夹会让换源误删另一
    分篇的任务。弧段必须保留在母文件夹名里落盘隔离; 扫描器对「父目录带季号
    证据+子目录 Season N」取父目录名为条目标题(含弧段, 可正常刮削)。"""
    first = series_save_directory("/downloads", "BLEACH 第四季 丧失篇", season=4)
    second = series_save_directory("/downloads", "BLEACH 第四季 夺还篇", season=4)
    assert first == "/downloads/BLEACH 丧失篇/Season 4"
    assert second == "/downloads/BLEACH 夺还篇/Season 4"
    assert first != second
    # 无弧段的同系列仍归同一母文件夹(主诉求不回退)。
    assert series_save_directory("/downloads", "天降之物f", season=1) == "/downloads/天降之物/Season 2"


def test_tv_save_path_always_keeps_season_segment() -> None:
    """TV 行 save_path 必须带 Season 段: catalog 扫描 rglob 无子目录类型隔离,
    裸母文件夹会把剧场版文件计入本季(catalog/build.py 以 ab.save_path 为界)。"""
    # 无季号标记的标题用回退季号。
    for title in ("天降之物", "Show", "伪恋"):
        path = series_save_directory("/downloads", title, season=3)
        assert path.rsplit("/", 1)[-1] == "Season 3", path
    # 标题自带季号/f/罗马数字时以标题为准(设计语义, 覆盖回退值)。
    assert series_save_directory("/downloads", "天降之物f", season=3).endswith("/天降之物/Season 2")
