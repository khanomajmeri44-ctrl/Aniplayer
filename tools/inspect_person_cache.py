from __future__ import annotations

import json
import sqlite3
import sys

person_id = str(int(sys.argv[1]))
connection = sqlite3.connect("/opt/ab-bangumi-monitor/state.db")
payloads: dict[str, object] = {}
for namespace in ("bangumi_person", "bangumi_person_subjects", "bangumi_person_characters"):
    row = connection.execute(
        "select value_json from cache_entries where namespace = ? and cache_key = ?",
        (namespace, person_id),
    ).fetchone()
    value = json.loads(row[0]) if row else None
    payloads[namespace] = value or []
    preview = (value or [])[:5] if isinstance(value, list) else value
    print(namespace, json.dumps(preview, ensure_ascii=False))

print("person", json.dumps(payloads["bangumi_person"], ensure_ascii=False))
subjects = payloads["bangumi_person_subjects"]
characters = payloads["bangumi_person_characters"]
assert isinstance(subjects, list)
assert isinstance(characters, list)
subject_ids = {int(row.get("id") or 0) for row in subjects}
character_ids = {int(row.get("subject_id") or 0) for row in characters}
print("counts", len(subjects), len(characters), "overlap", len(subject_ids & character_ids))
for keyword in ("甘神", "スパイ教室", "间谍教室"):
    print(
        keyword,
        json.dumps(
            [
                row
                for row in subjects + characters
                if keyword in str(row.get("name") or "")
                or keyword in str(row.get("name_cn") or "")
                or keyword in str(row.get("subject_name") or "")
                or keyword in str(row.get("subject_name_cn") or "")
            ],
            ensure_ascii=False,
        ),
    )
