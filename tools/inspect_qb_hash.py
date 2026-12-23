import sys

from ab_bangumi_monitor import QbClient, Settings

target = sys.argv[1].lower()
task = next(
    (row for row in QbClient(Settings.from_env()).torrents() if str(row.get("hash") or "").lower() == target),
    None,
)
if task is None:
    print("not-found")
else:
    print(
        {
            "hash": task.get("hash"),
            "state": task.get("state"),
            "progress": task.get("progress"),
            "dlspeed": task.get("dlspeed"),
        }
    )
