import json
import sqlite3
import sys

path = sys.argv[1]
item_id = int(sys.argv[2])
if path.endswith(".db"):
    connection = sqlite3.connect(path)
    row = connection.execute(
        "SELECT value_json FROM status_snapshots ORDER BY generated_at DESC LIMIT 1"
    ).fetchone()
    connection.close()
    payload = json.loads(row[0]) if row else {}
else:
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
root = payload.get("payload") or payload
item = next((row for row in root.get("items", []) if int(row.get("id", 0)) == item_id), None)
if len(sys.argv) > 3 and sys.argv[3] == "compact" and item:
    item = {
        "generated_at": root.get("generated_at"),
        "id": item.get("id"),
        "status": item.get("status"),
        "active_count": (item.get("qb") or {}).get("active_count"),
        "episode_qb_states": {
            str(row.get("episode")): [task.get("state") for task in row.get("qb_tasks") or []]
            for row in item.get("episode_statuses", [])
            if row.get("qb_tasks")
        },
    }
elif len(sys.argv) > 3 and sys.argv[3] == "summary" and item:
    item = {
        "generated_at": root.get("generated_at"),
        "id": item.get("id"),
        "title": item.get("title"),
        "status": item.get("status"),
        "qb": item.get("qb"),
        "episodes": [
            {
                "episode": row.get("episode"),
                "status": row.get("status"),
                "completed_files": row.get("completed_files"),
                "qb_tasks": row.get("qb_tasks"),
            }
            for row in item.get("episode_statuses", [])
            if row.get("qb_tasks")
        ],
    }
print(json.dumps(item, ensure_ascii=False, indent=2))
