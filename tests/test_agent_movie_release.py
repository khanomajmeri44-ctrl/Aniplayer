from pathlib import Path

import pytest
from ab_monitor.agents.download_target import DownloadTarget, files_conflict
from ab_monitor.rules.video_extras import video_extra
from ab_monitor.services.fetch_intake import normalize_fetch_title
from test_agent_download_target import release
from test_agent_download_target import rig as download_rig

rig = download_rig

TITLE = "星际旅行剧场版12 最后的远航"
LABEL = "[Studio-Raws][星际旅行][剧场版][12][最后的远航][正片+SP+特典映像][1080P][BDRip][简繁外挂]"


@pytest.mark.parametrize("explicit", [True, False])
def test_film_ranking_and_submission(rig, explicit):
    row = release(LABEL, "a")
    rig.sources.extend([release(LABEL.replace("12", "11"), "b"), row])
    rig.rows.append({"name": "星际旅行 第一季"})
    args = {"candidate_url": row["url"]} if explicit else {}
    result = rig.download("我指的是 M12", query=TITLE, **args)
    assert result["ok"], result
    assert len(rig.calls) == 1 and rig.calls[0][0] == "a" and rig.calls[0][1].endswith("/剧场版")


@pytest.mark.parametrize(
    "label",
    [
        LABEL.replace("12", "13"),
        LABEL.replace("星际旅行", "远方星系"),
        LABEL.replace("最后的远航", "远方"),
        LABEL + " S02E01",
        LABEL + " 合集",
        "星际旅行 第12集 最后的远航",
    ],
)
def test_movie_conflicts(label):
    assert not DownloadTarget.resolve(TITLE, {}, "M12", "").accepts(label)


def test_latest_or_wrong_installment_cannot_start(rig):
    rig.sources.append(release(LABEL, "a"))
    for request in ("想看最新剧场版", "我指的是M13"):
        assert not rig.download(request, query=TITLE)["ok"]
    assert not rig.calls


def test_movie_aliases_and_file_evidence():
    target = DownloadTarget.resolve("银河车站 M03", {}, "M3", "")
    assert target.accepts("银河车站 Movie 3 [BDRip]")
    assert not target.accepts("银河车站 Movie 30 [BDRip]")
    assert files_conflict(target, "", [{"name": "Station Movie 4.mkv"}])
    assert not DownloadTarget.resolve("银河车站", {}, "", "").accepts("银河车站 Movie 3")


def test_distinct_netdisk_destinations():
    names = [normalize_fetch_title(LABEL.replace("12", str(i))) for i in (7, 8)]
    assert names == ["星际旅行 剧场版 7 最后的远航", "星际旅行 剧场版 8 最后的远航"]
    assert all(Path(n).name == n for n in names)
    assert "剧场版" in normalize_fetch_title("剧场版 星际旅行")
    assert normalize_fetch_title("[Studio-Raws][星际旅行][1080P]") == "星际旅行"


@pytest.mark.parametrize("name", ["Film [Tokuten].mkv", "Series - Bonus Features 02.mp4", "Film [特典映像].mkv"])
def test_extras(name):
    assert video_extra(name)
    assert not video_extra("Series SP02.mkv")


@pytest.mark.parametrize("mode", ["unique", "multiple", "wrong-title", "wrong-number", "no-link"])
def test_real_web_to_tool_movie(rig, monkeypatch, mode):
    from ab_monitor.agents import builtin_tools

    url = release("", "c")["url"]
    page = f"<title>{LABEL}</title><a href='{url}'>磁力</a>"
    if mode == "multiple":
        page += f"""<a href="{release("", "d")["url"]}">另一个资源</a>"""
    if mode == "wrong-title":
        page = page.replace("星际旅行", "太空车站")
    if mode == "wrong-number":
        page = page.replace("12", "11")
    if mode == "no-link":
        page = f"<title>{LABEL}</title><p>{url}</p>"
    monkeypatch.setattr(builtin_tools, "fetch_public_bytes", lambda value, **kw: (value, "text/html", page.encode()))
    run = rig.run(
        "下载星际旅行剧场版12 最后的远航",
        [
            ("read_web_page", {"url": "https://example.com/release"}),
            ("load_skill", {"name": "anime_download_and_trial"}),
            ("download_best_release", {"query": TITLE, "candidate_url": url}),
        ],
    )
    assert len(rig.calls) == int(mode == "unique"), run["result"]["operations"]


def test_verified_movie_title_may_lack_the_number_but_must_not_contradict_it(rig):
    rig.sources.append(release(LABEL, "a"))
    for name, platform in [("星际旅行 最后的远航", "TV"), ("星际旅行 Movie 11 最后的远航", "剧场版")]:
        rig.monitor.bgm.subject = lambda *a, name=name, platform=platform, **kw: dict(
            id=123, name_cn=name, platform=platform, eps=1
        )
        assert not rig.download("M12", query=TITLE, subject_id=123)["ok"]
    rig.monitor.bgm.subject = lambda *a, **kw: dict(id=123, name_cn="星际旅行：最后的远航", platform="剧场版", eps=1)
    assert rig.download("M12", query=TITLE, subject_id=123)["ok"]
    assert len(rig.calls) == 1


def test_film_preview_and_ambiguous_film_number():
    from ab_monitor.rules.folder_identity import parse_folder_identity
    from ab_monitor.rules.movie_release import movie

    assert not movie("Series S01E01.m2ts")
    assert parse_folder_identity(normalize_fetch_title("银河车站 M12"))["installment_kind"] == "movie"
    assert not DownloadTarget.resolve("星际旅行 剧场版", {}, "", "").accepts(LABEL)
    for tag in ["[PV]", "[SP02]", "[Tokuten]"]:
        assert not DownloadTarget.resolve(TITLE, {}, "", "").accepts(LABEL + tag)


def test_report_does_not_claim_correct_scrape_or_feature_count():
    from ab_monitor.agents.import_report import ground_answer

    result = {}
    ground_answer(result, dict(title=LABEL, files_downloaded=2, track_report=dict(indexed=1, main=1, checked=0)))
    assert "星际旅行 剧场版 12 最后的远航" in result["answer"]
    assert "1/1" in result["answer"] and "作品归属仍需核对" in result["answer"]
    assert "候选正片" not in result["answer"]
