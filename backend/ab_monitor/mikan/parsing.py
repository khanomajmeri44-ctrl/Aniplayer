from __future__ import annotations

import html
import re
import urllib.parse
from typing import Any

from ..rules.sources import MIKAN_PRIMARY_HOST, is_mikan_host
from .ports import Clock

MIKAN_BASE_URL = f"https://{MIKAN_PRIMARY_HOST}"
MIKAN_DAY_MAP = {
    "Sun": 0,
    "Sat": 6,
    "Fri": 5,
    "Thu": 4,
    "Wed": 3,
    "Tue": 2,
    "Mon": 1,
    "Mov": 7,
    "OVA": 8,
}
MIKAN_DAY_LABELS = {
    "Sun": "Sun 星期日",
    "Sat": "Sat 星期六",
    "Fri": "Fri 星期五",
    "Thu": "Thu 星期四",
    "Wed": "Wed 星期三",
    "Tue": "Tue 星期二",
    "Mon": "Mon 星期一",
    "Mov": "Mov 剧场版",
    "OVA": "OVA OVA",
}
MIKAN_DETAIL_TTL = 24 * 60 * 60
MIKAN_SEARCH_TTL = 30 * 60

def compact_text(value: str | None) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()

def html_attr(attrs: str, name: str) -> str:
    match = re.search(rf'\b{re.escape(name)}\s*=\s*([\'"])(.*?)\1', attrs or "", re.I | re.S)
    return html.unescape(match.group(2)).strip() if match else ""

def mikan_absolute_url(value: str | None) -> str | None:
    if not value:
        return None
    url = html.unescape(value).strip()
    if not url:
        return None
    parsed = urllib.parse.urlparse(url)
    if not parsed.netloc:
        url = urllib.parse.urljoin(MIKAN_BASE_URL, url)
        parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not is_mikan_host(parsed.netloc):
        return None
    if parsed.netloc.lower() != MIKAN_PRIMARY_HOST:
        url = parsed._replace(netloc=MIKAN_PRIMARY_HOST).geturl()
    return url

def mikan_relative_url(path: str) -> str:
    return urllib.parse.urljoin(MIKAN_BASE_URL, path)

def validate_mikan_id(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("Mikan bangumiId 无效") from None
    if number <= 0 or number > 999999:
        raise ValueError("Mikan bangumiId 无效")
    return number

def mikan_search_queries(query: str) -> list[str]:
    exact = re.sub(r"\s+", " ", str(query or "")).strip()
    if not exact:
        return []
    season_suffix = re.compile(
        r"(?:"
        r"第\s*[一二三四五六七八九十百\d]+\s*季|"
        r"第\s*[一二三四五六七八九十百\d]+\s*期|"
        r"[一二三四五六七八九十百\d]+\s*期|"
        r"(?:season\s*\d+|\d+(?:st|nd|rd|th)\s*season|first\s*season|second\s*season|third\s*season)|"
        r"(?:part|cour)\s*\d+"
        r")\s*$",
        re.IGNORECASE,
    )
    broad = season_suffix.sub("", exact).strip(" \t\r\n-—_:：·・~～")
    return [exact] if not broad or broad == exact else [exact, broad]

def normalize_title(value: str) -> str:
    return re.sub(r"\s+", "", html.unescape(value).lower().replace("：", ":").replace("　", " "))

class MikanHtmlParser:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock

    def parse_calendar(self, raw: str) -> dict[str, Any]:
        days: dict[str, list[dict[str, Any]]] = {key: [] for key in MIKAN_DAY_MAP}
        day_by_number = {value: key for key, value in MIKAN_DAY_MAP.items()}
        section_re = re.compile(r'<div\b[^>]*class="sk-bangumi"[^>]*data-dayofweek="(\d+)"[^>]*>', re.S)
        sections = list(section_re.finditer(raw))
        for index, section in enumerate(sections):
            day_code = day_by_number.get(int(section.group(1)))
            if not day_code:
                continue
            start = section.end()
            next_start = sections[index + 1].start() if index + 1 < len(sections) else -1
            end = next_start if next_start >= 0 else raw.find("</section>", start)
            if end < 0:
                end = len(raw)
            section_html = raw[start:end]
            seen: set[int] = set()
            for item in self.parse_bangumi_cards(section_html):
                item["day"] = day_code
                if item["id"] in seen:
                    continue
                seen.add(item["id"])
                days[day_code].append(item)
        return {
            "generated_at": self.clock.iso(),
            "labels": MIKAN_DAY_LABELS,
            "counts": {key: len(value) for key, value in days.items()},
            "days": days,
        }

    def parse_bangumi_cards(self, raw: str) -> list[dict[str, Any]]:
        cards: list[dict[str, Any]] = []
        seen: set[int] = set()
        blocks = [match.group(0) for match in re.finditer(r"<li\b[^>]*>.*?</li>", raw, re.S | re.I)]
        if not blocks:
            blocks = [raw]
        for block in blocks:
            for match in re.finditer(r"<a\b([^>]*)>(.*?)</a>", block, re.S | re.I):
                attrs = match.group(1)
                href = html_attr(attrs, "href")
                id_match = re.fullmatch(r"/Home/Bangumi/(\d+)", href or "")
                if not id_match:
                    continue
                bangumi_id = int(id_match.group(1))
                break
            else:
                continue
            if bangumi_id in seen:
                continue
            title = compact_text(html_attr(attrs, "title") or match.group(2))
            if not title:
                continue
            image_url = None
            for media_match in re.finditer(r"<(?:span|img)\b([^>]*)>", block, re.S | re.I):
                media_attrs = media_match.group(1)
                media_id = html_attr(media_attrs, "data-bangumiid")
                if media_id and media_id.isdigit() and int(media_id) != bangumi_id:
                    continue
                image_url = html_attr(media_attrs, "data-src") or html_attr(media_attrs, "src")
                if image_url:
                    break
            date_match = re.search(r'<div class="date-text">(.*?)</div>', block, re.S)
            cards.append(
                {
                    "id": bangumi_id,
                    "title": title,
                    "cover": mikan_absolute_url(image_url),
                    "mikan_url": mikan_relative_url(f"/Home/Bangumi/{bangumi_id}"),
                    "updated_text": compact_text(date_match.group(1)) if date_match else "",
                }
            )
            seen.add(bangumi_id)
        return cards

    def parse_detail(self, raw: str, mikan_id: int) -> dict[str, Any]:
        title_match = re.search(r'<p class="bangumi-title">(.*?)</p>', raw, re.S)
        title_block = title_match.group(1) if title_match else ""
        title = compact_text(title_block.split("<a ", 1)[0] if "<a " in title_block else title_block)
        poster_match = re.search(r'background-image:\s*url\([\'"]?([^\'")]+)', raw)
        bgm_match = re.search(r'href="(https://(?:bgm\.tv|bangumi\.tv)/subject/(\d+))"', raw)
        info_lines = [compact_text(match.group(1)) for match in re.finditer(r'<p class="bangumi-info">(.*?)</p>', raw, re.S)]

        group_names: dict[int, dict[str, Any]] = {}
        group_order: list[int] = []
        for item in re.finditer(r'<li class="leftbar-item">(.*?)</li>', raw, re.S):
            block = item.group(1)
            name_match = re.search(r'subgroup-name subgroup-(\d+)"[^>]*>(.*?)</a>', block, re.S)
            if not name_match:
                continue
            group_id = int(name_match.group(1))
            if group_id not in group_order:
                group_order.append(group_id)
            date_match = re.search(r'<span class="date">\s*(.*?)\s*</span>', block, re.S)
            group_names[group_id] = {
                "id": group_id,
                "name": compact_text(name_match.group(2)),
                "updated_text": compact_text(date_match.group(1)) if date_match else "",
            }
        for name_match in re.finditer(r'subgroup-name subgroup-(\d+)"[^>]*>(.*?)</a>', raw, re.S):
            group_id = int(name_match.group(1))
            if group_id not in group_order:
                group_order.append(group_id)
            group_names.setdefault(group_id, {"id": group_id, "name": compact_text(name_match.group(2)), "updated_text": ""})

        rss_by_group: dict[int, str] = {}
        for rss_match in re.finditer(
            rf'href="(/RSS/Bangumi\?bangumiId={mikan_id}(?:&amp;|&)subgroupid=(\d+)[^"]*)"',
            raw,
        ):
            rss_url = mikan_absolute_url(rss_match.group(1))
            if rss_url:
                rss_by_group[int(rss_match.group(2))] = rss_url

        groups = []
        for group_id in group_order:
            group = group_names[group_id]
            rss_url = rss_by_group.get(group_id)
            if not rss_url:
                continue
            entry = dict(group)
            entry["rss_url"] = rss_url
            groups.append(entry)

        subject_id = int(bgm_match.group(2)) if bgm_match else None
        bangumi: dict[str, Any] = {
            "id": subject_id,
            "url": f"https://bangumi.tv/subject/{subject_id}" if subject_id else None,
            "rating_score": None,
            "rating_total": None,
            "rank": None,
        }
        total_episodes = None
        for line in info_lines:
            total_match = re.search(r"总集数[:：]\s*(\d+)", line)
            if total_match:
                total_episodes = int(total_match.group(1))
                break

        return {
            "id": mikan_id,
            "title": title,
            "cover": mikan_absolute_url(poster_match.group(1)) if poster_match else None,
            "mikan_url": mikan_relative_url(f"/Home/Bangumi/{mikan_id}"),
            "bangumi": bangumi,
            "info_lines": info_lines,
            "total_episodes": total_episodes,
            "groups": groups,
            "generated_at": self.clock.iso(),
        }
