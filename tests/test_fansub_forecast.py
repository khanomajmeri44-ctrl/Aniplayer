"""字幕组更新节奏建模回归. """

from datetime import datetime

from ab_monitor.services.fansub_forecast import (
 collect_delay_samples,
 extract_fansub_group,
 forecast_fansub_update,
)


def test_extract_fansub_group_reads_leading_tag() -> None:
 assert extract_fansub_group("[黒ネズミたち] 学生会也有洞！ - 06 (B-Global)") == "黒ネズミたち"
 assert extract_fansub_group("[桜都字幕组][平凡职业] 04 [1080p]") == "桜都字幕组"
 assert extract_fansub_group("无标签文件名.mkv") == ""
 assert extract_fansub_group("") == ""


def test_collect_delay_samples_joins_airdate_and_task() -> None:
 items = [{
 "series_title": "学生会也有洞！",
 "episode_statuses": [
 {
 "official_airdate": "2026-10-24",
 "qb_tasks": [{"name": "[黒ネズミたち] 学生会也有洞！ - 05", "added_on": datetime(2026, 10, 25, 2, 0).timestamp()}],
 },
 ],
 }]
 samples = collect_delay_samples(items)
 assert samples == [("黒ネズミたち", "学生会也有洞！", 1560.0)] # 10-24 放送 → 10-25 02:00 收录 = 26h


def test_collect_delay_samples_skips_outliers_and_unnamed() -> None:
 items = [{
 "series_title": "番",
 "episode_statuses": [
 {"official_airdate": "2026-10-24", "qb_tasks": [{"name": "[组] 01", "added_on": datetime(2026, 10, 23).timestamp()}]},
 {"official_airdate": "2026-10-24", "qb_tasks": [{"name": "[组] 02", "added_on": datetime(2026, 11, 25).timestamp()}]},
 {"official_airdate": "2026-10-24", "qb_tasks": []},
 ],
 }]
 assert collect_delay_samples(items) == []


def test_forecast_prefers_anime_samples_with_80_percent_weight() -> None:
 samples = [
 ("黒ネズミたち", "学生会也有洞！", 30 * 60.0),
 ("黒ネズミたち", "学生会也有洞！", 34 * 60.0),
 ("黒ネズミたち", "学生会也有洞！", 38 * 60.0),
 ("黒ネズミたち", "别的番", 200 * 60.0),
 ("黒ネズミたち", "别的番", 220 * 60.0),
 ]
 result = forecast_fansub_update(
 "黒ネズミたち", "学生会也有洞！", "2026-11-07", samples, now=datetime(2026, 11, 8)
 )
 assert result is not None
 # 本番中位 34h*0.8 + 全组中位 200h*0.2 = 27.2h + 40h = 67.2h? 不——
 # 全组中位含本番样本: [30,34,38,200,220] 中位=38h → 0.8*34 + 0.2*38 = 34.8h
 assert result["basis"] == "anime+group"
 assert result["anime_samples"] == 3
 assert result["group_samples"] == 5
 expected_minutes = 0.8 * 34 * 60 + 0.2 * 38 * 60
 from datetime import timedelta
 expected_at = datetime(2026, 11, 7) + timedelta(minutes=expected_minutes)
 assert result["forecast_at"] == expected_at.strftime("%m-%d %H:%M")


def test_forecast_falls_back_to_group_median_without_anime_history() -> None:
 samples = [("组", "别的番", 100.0), ("组", "其他番", 200.0)] # 分钟
 result = forecast_fansub_update("组", "新番", "2026-11-07", samples, now=datetime(2026, 11, 8))
 assert result is not None
 assert result["basis"] == "group"
 from datetime import timedelta
 assert result["forecast_at"] == (datetime(2026, 11, 7) + timedelta(minutes=150)).strftime("%m-%d %H:%M")


def test_forecast_returns_none_without_samples_or_group() -> None:
 assert forecast_fansub_update("冷门组", "番", "2026-11-07", [], now=datetime(2026, 11, 8)) is None
 assert forecast_fansub_update("", "番", "2026-11-07", [("组", "番", 60.0)], now=datetime(2026, 11, 8)) is None
 assert forecast_fansub_update("组", "番", "无效日期", [("组", "番", 60.0)], now=datetime(2026, 11, 8)) is None
 assert forecast_fansub_update("单样本组", "番", "2026-11-07", [("单样本组", "番", 60.0)], now=datetime(2026, 11, 8)) is None


def test_extract_fansub_group_handles_fullwidth_brackets_and_release_tags() -> None:
 assert extract_fansub_group("【喵萌奶茶屋】学生会也有洞！ - 08 [1080p]") == "喵萌奶茶屋"
 assert extract_fansub_group("[1080p][CHS]【桜都字幕组】番剧 - 03") == "桜都字幕组"


def test_collect_delay_samples_keeps_per_group_timestamps_on_multi_source_episode() -> None:
 t_early = datetime(2026, 10, 24, 2, 0).timestamp()  # +2h
 t_late = datetime(2026, 10, 24, 10, 0).timestamp()  # +10h
 items = [{
  "series_title": "多源番",
  "episode_statuses": [{
   "official_airdate": "2026-10-24",
   "qb_tasks": [
    {"name": "【后发组】多源番 - 01", "added_on": t_late},
    {"name": "[先发组] 多源番 - 01", "added_on": t_early},
    {"name": "[无效时间组] 多源番 - 01", "added_on": "bad"},
   ],
  }],
 }]
 samples = dict((g, d) for g, _s, d in collect_delay_samples(items))
 assert samples == {"先发组": 120.0, "后发组": 600.0}


def test_fansub_distribution_does_not_merge_non_contiguous_episodes() -> None:
 from ab_monitor.services.fansub_forecast import fansub_distribution

 statuses = [
  {"episode": 1, "status": "complete", "qb_tasks": [{"name": "【喵萌奶茶屋】番 - 01"}]},
  {"episode": 2, "status": "complete", "qb_tasks": []},  # 本地上传无 qB 任务
  {"episode": 3, "status": "complete", "qb_tasks": [{"name": "【喵萌奶茶屋】番 - 03"}]},
 ]
 segments = fansub_distribution(statuses, "喵萌奶茶屋")
 assert segments == [
  {"start": 1.0, "end": 1.0, "groups": ["喵萌奶茶屋"], "state": "downloaded"},
  {"start": 3.0, "end": 3.0, "groups": ["喵萌奶茶屋"], "state": "downloaded"},
 ]
