#!/usr/bin/env python3
"""Compare a scrape_eval report against production ground truth.

Ground truth sources:
1. Production media_items.bangumi_subject_id for items the user has been using
   (scrape_state=matched), EXCEPT the audited-known-wrong legacy matches.
2. Manually verified expectations for the audited review/unmatched items.

Prints: agreement, fixes, regressions, and remaining review items.
"""
from __future__ import annotations

import json
from pathlib import Path

PRODUCTION_ITEMS = "/tmp/aniplayer-scrape-audit/production_items.json"
REPORT = "/tmp/aniplayer-scrape-audit/eval_report.json"

# Production rows whose matched subject is KNOWN-WRONG (2026-10-16 audit):
# relative_path fragment -> correct subject id (None = expect the fresh scrape
# to land on a different, correct subject which we list in EXPECTED).
KNOWN_WRONG = {
    "天才麻将少女/Season 1": 1444,
    "天才麻将少女/Season 2": 24165,
    "天才麻将少女/Season 3": 52606,
    "无职转生/Season 1": 277554,
    "无职转生/Season 2": 373247,
    "悠哉日常大王/Season 1": None,  # was wrongly 我们真的学不来; 悠哉日常大王
    "擅长捉弄的高木同学电影": None,  # movie, was matched to TV entry
    "bangdream小剧场": None,  # mini-theater shorts, not BanG Dream! main
}

# Manually verified expectations for previously review/unmatched items.
EXPECTED = {
    "Nisekoi": {"[Kamigami] Nisekoi": 74628, "[VCB-Studio] Nisekoi II": 114758},
    "天才麻将少女/Season 1": 1444,
    "天才麻将少女/Season 2": 24165,
    "天才麻将少女/Season 3": 52606,
    "无职转生/Season 1": 277554,
    "无职转生/Season 2": 373247,
    "猫娘乐园 (2020)/Season 1": 270274,
    "山田君与七位魔女": 118906,
    "灰色的果实 (2014)/Season 2": 130234,
    "精灵宝可梦/Season 1": 3019,
    "赛马娘/Season 1": 212003,
    "赛马娘/Season 2": 315574,
    "赛马娘/Season 3": 407332,
    "零之使魔/第三季": 763,
    "哆啦A梦：大雄的绘画奇遇记/Season 1": 515422,
    "你好世界/Season 1": 269090,
    "擅长捉弄的高木同学电视剧版（2024）/Season 1": 423185,
    "我推的孩子电视剧版/Season 1": 472250,
    "恶魔高校 第二季/Season 1": 48700,
    "赛马娘新时代之扉/Season 1": 472620,
    "间谍过家家/[间谍过家家 代号：白][2024]": None,  # movie 代号:白
    "22╱7/Season 1": None,  # 22/7 (2019)
    "链锯人雷赛篇": None,  # 剧场版 链锯人 蕾赛篇
}

# Items with no reliable bangumi entry by title search alone — review is the
# honest outcome, not an accuracy failure.
ACCEPTABLE_REVIEW = {
    "凉宫春日Concert",  # concert event, not a type-2 subject
    "幻想万華鏡",  # doujin fanime series
    "魔女守护者",  # fan TL of 魔女与使魔, zero lexical overlap
    "描绘直至生命尽头",  # fan TL of 画完这个再去死
    "girls band cry",  # romaji vs 译名 (少女乐队的呐喊) top-1 but below line
    "我推的孩子电影版",  # live movie; correct franchise, below line
    "再见，拉拉",  # fan TL of さようならララ
}


def main() -> None:
    production = {row["relative_path"]: row for row in json.loads(Path(PRODUCTION_ITEMS).read_text(encoding="utf-8"))}
    report = json.loads(Path(REPORT).read_text(encoding="utf-8"))
    ok = fixed = regressed = review = acceptable = 0
    regressions: list[str] = []
    reviews: list[str] = []
    fixes: list[str] = []
    for row in report:
        rel = row["rel"]
        top = row.get("top") or {}
        top_id = top.get("provider_id")
        title = str(top.get("title") or "")
        if not row.get("auto"):
            if any(key in rel for key in ACCEPTABLE_REVIEW):
                acceptable += 1
            else:
                review += 1
                reviews.append(f"{rel} -> {title} ({top.get('score')})")
            continue
        expected = EXPECTED.get(rel)
        if expected is None:
            prod = production.get(rel) or {}
            prod_id = prod.get("bangumi_subject_id")
            known_wrong = any(frag in rel for frag in KNOWN_WRONG)
            if prod_id and str(prod_id) == str(top_id):
                ok += 1
            elif prod_id and str(prod_id) != str(top_id):
                if known_wrong:
                    fixed += 1
                    fixes.append(f"{rel}: {prod_id} -> {top_id} {title}")
                else:
                    regressed += 1
                    regressions.append(f"{rel}: prod={prod_id} ({prod.get('title')}) new={top_id} {title}")
            else:
                ok += 1  # new itemization without production baseline; trust eval
        elif str(expected) == str(top_id):
            fixed += 1
            fixes.append(f"{rel}: -> {top_id} {title}")
        else:
            regressed += 1
            regressions.append(f"{rel}: expected={expected} new={top_id} {title}")
    print(f"agree={ok} fixed/verified={fixed} regressed={regressed} review-remaining={review} review-acceptable={acceptable}")
    print("\n-- REGRESSIONS --")
    for line in regressions:
        print(" ", line)
    print("\n-- REMAINING REVIEW --")
    for line in reviews:
        print(" ", line)


if __name__ == "__main__":
    main()
