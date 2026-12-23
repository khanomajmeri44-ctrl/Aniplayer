import sqlite3

connection = sqlite3.connect("/opt/ab-bangumi-monitor/state.db")
print(
    connection.execute(
        "select namespace, count(*) from cache_entries "
        "where namespace in (?, ?, ?) group by namespace",
        ("bangumi_characters", "bangumi_person_subjects", "bangumi_person_characters"),
    ).fetchall()
)
print(
    connection.execute(
        "select key, value from meta_entries where key like ? order by key",
        ("credits_%",),
    ).fetchall()
)
