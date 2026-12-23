from __future__ import annotations

import json
import sqlite3
import sys

query = sys.argv[1].strip()
connection = sqlite3.connect("/opt/ab-bangumi-monitor/state.db")
matches: dict[int, str] = {}
for (value_json,) in connection.execute(
    "select value_json from cache_entries where namespace = 'bangumi_characters'"
):
    for character in json.loads(value_json):
        for actor in character.get("actors") or []:
            name = str(actor.get("name_cn") or actor.get("name") or "")
            if query.casefold() in name.casefold():
                matches[int(actor["id"])] = name

print("people", json.dumps(matches, ensure_ascii=False))
for person_id, name in matches.items():
    payloads: dict[str, object] = {}
    for namespace in ("bangumi_person", "bangumi_person_subjects", "bangumi_person_characters"):
        row = connection.execute(
            "select value_json from cache_entries where namespace = ? and cache_key = ?",
            (namespace, str(person_id)),
        ).fetchone()
        payloads[namespace] = json.loads(row[0]) if row else None
    print("person", person_id, name, json.dumps(payloads["bangumi_person"], ensure_ascii=False))
    subjects = payloads["bangumi_person_subjects"] or []
    characters = payloads["bangumi_person_characters"] or []
    assert isinstance(subjects, list)
    assert isinstance(characters, list)
    print(
        "anime subjects",
        json.dumps(
            [
                (row.get("id"), row.get("name_cn") or row.get("name"), row.get("staff"))
                for row in subjects
                if int(row.get("type") or 0) == 2
            ],
            ensure_ascii=False,
        ),
    )
    print(
        "anime characters",
        json.dumps(
            [
                (
                    row.get("subject_id"),
                    row.get("subject_name_cn") or row.get("subject_name"),
                    row.get("name"),
                )
                for row in characters
                if int(row.get("subject_type") or 0) == 2
            ],
            ensure_ascii=False,
        ),
    )
    anime_subject_ids = {
        int(row.get("subject_id") or 0)
        for row in characters
        if int(row.get("subject_type") or 0) == 2
    }
    cached_subject_ids = {
        int(row[0])
        for row in connection.execute(
            "select cache_key from cache_entries where namespace = 'subjects'"
        )
        if str(row[0]).isdigit()
    }
    print(
        "subject detail coverage",
        len(anime_subject_ids & cached_subject_ids),
        "/",
        len(anime_subject_ids),
        "missing",
        sorted(anime_subject_ids - cached_subject_ids, reverse=True)[:20],
    )
    for keyword in ("Unnamed Memory", "无名记忆", "超かぐや姫", "超辉夜姬"):
        rows = [
            row
            for row in subjects + characters
            if keyword.casefold()
            in " ".join(
                str(row.get(field) or "")
                for field in ("name", "name_cn", "subject_name", "subject_name_cn")
            ).casefold()
        ]
        if rows:
            print(keyword, json.dumps(rows, ensure_ascii=False))
