"""下载落盘路径规则: 同系列番剧归入同一个母文件夹。

落盘决策点全仓只有五处(订阅创建 subscriptions/service.prepare_ab_bangumi_data、
agent 提案执行 services/agent.run_action_job、agent 下载工具 download_best_release、
网盘取回落点三处), 其余发起方(引擎新集/换源/缺集补全/整季包/重试/直传)全部继承
订阅存储的 save_path——订阅创建改一处即七类生效。母文件夹名 = installment_identity
的 series 基名(剥季号/f/罗马数字/剧场版/OVA/弧段), 子目录按条目类型: TV=Season N,
剧场版/OVA/SP/总集篇/新编集=对应标签, 第二季起在类型后附加 Season N。

不变量(2026-11-07 下载域审查):
- 同一 ab 行所有任务必须落同一精确 save_path——集级去重/换源删旧/live 状态/
  catalog 扫描四处按目录串全等匹配, 因此路径只在新订阅/新提案时生成一次;
- TV 行 save_path 必须带 Season 段: catalog 扫描(scanning.py rglob)没有子目录
  类型隔离, 裸母文件夹会把剧场版文件计入本季;
- 「母文件夹/Season N|剧场版|OVA|OVA Season N」是媒体库扫描的一等布局
  (rules/folder_identity.directory_installment_identity), 展示侧零改动;
- qB 非 ASCII 别名按完整 save_path 串逐串生成(qb_paths.QbPathAliases), 层级
  加深不影响别名与扫描桥(qb_scan_bridge 前缀匹配的是媒体根 downloader_path)。

剧场版子目录刻意不用「剧场版 <年份>」区分同系列多部剧场版(2026-11-07 独立
验收 CONCERN): 扫描器只认裸「剧场版」标签, 年份目录的条目标题会退化成
「剧场版 2011」污染刮削搜索词; 裸标签下条目标题取母文件夹名, 可正常刮削。
同系列两部剧场版同名基名的碰撞概率极低(基名含各自副标题), 真发生时按存量
目录处理。
"""

from __future__ import annotations

from typing import Any

from .installments import installment_identity, season_identity_from_title
from .paths import ab_safe_path_segment

_KIND_SUBDIR = {"movie": "剧场版", "ova": "OVA", "sp": "SP", "recap": "总集篇", "reedit": "新编集"}


def _season_value(value: Any) -> int:
    try:
        return max(1, min(99, int(value)))
    except (TypeError, ValueError):
        return 1


def series_save_directory(
    base_dir: str,
    title: str,
    *,
    season: int | None = None,
) -> str:
    """同系列同一母文件夹的 save_path: ``{base}/{母文件夹}/{类型子目录}``。

    - ``season`` 是标题没有季号信息时的回退(如 agent 提案的 target_season);
      标题自带季号/f/罗马数字时以标题为准(installment_identity 语义)——
      「天降之物f」提案与「天降之物」订阅因此共享同一个母文件夹。
    - 弧段(丧失篇/夺还篇/后篇…)是集号各自独立的分篇: 换源清理按「目录全等
      +集号+TV/SP」匹配旧任务, 归并进同一母文件夹会让换源误删另一分篇的
      任务(2026-11-07 独立验收 P1)。弧段保留在母文件夹名里落盘隔离
      (「BLEACH 第四季 丧失篇」→ ``BLEACH 丧失篇/Season 4``), 目录卡仍按
      Bangumi 关系图归并为系列卡; 扫描条目标题取父目录名(含弧段, 可刮削)。
    - base_dir 为空时返回空串, 由调用方决定兜底行为。
    """
    base = str(base_dir or "").rstrip("/")
    if not base:
        return ""
    identity = installment_identity(title, _season_value(season))
    series_title = str(identity.get("series_title") or "").strip()
    arc = str(identity.get("installment_arc") or "").strip()
    kind = str(identity.get("installment_kind") or "tv")
    resolved_season = _season_value(identity.get("season"))
    if arc:
        parent = ab_safe_path_segment(
            str((season_identity_from_title(str(title or "")) or {}).get("series_title")
                or series_title or str(title or ""))
        )
    else:
        parent = ab_safe_path_segment(series_title or str(title or ""))
    subdir = f"Season {resolved_season}" if kind == "tv" or kind not in _KIND_SUBDIR else _KIND_SUBDIR[kind]
    if kind in _KIND_SUBDIR and resolved_season > 1:
        subdir += f" Season {resolved_season}"
    return f"{base}/{parent}/{subdir}"
