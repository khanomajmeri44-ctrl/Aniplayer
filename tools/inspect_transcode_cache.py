import collections
import json
import time
from pathlib import Path

root = Path("/opt/ab-bangumi-monitor/transcode-cache")
now = time.time()
states: collections.Counter[str] = collections.Counter()
ages: collections.Counter[str] = collections.Counter()
sources: collections.Counter[str] = collections.Counter()
total_bytes = 0
directories = 0
segments = 0
largest: list[tuple[int, str, str, float]] = []

for directory in root.iterdir():
    if not directory.is_dir() or len(directory.name) != 64:
        continue
    directories += 1
    size = 0
    latest = 0.0
    for entry in directory.iterdir():
        try:
            stat = entry.stat()
        except OSError:
            continue
        size += stat.st_size
        latest = max(latest, stat.st_mtime)
        if entry.name.startswith("seg_") and entry.suffix == ".ts":
            segments += 1
    total_bytes += size
    age_days = max(0.0, (now - latest) / 86400) if latest else 9999
    if age_days < 1:
        ages["<1d"] += 1
    elif age_days < 7:
        ages["1-7d"] += 1
    elif age_days < 30:
        ages["7-30d"] += 1
    else:
        ages[">=30d"] += 1
    status_path = directory / "status.json"
    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        status = {}
    state = str(status.get("status") or "missing")
    states[state] += 1
    source = status.get("source") if isinstance(status.get("source"), dict) else {}
    name = str(source.get("name") or "")
    if name:
        sources[name] += 1
    largest.append((size, directory.name[:12], state, age_days))

print("directories=", directories)
print("segments=", segments)
print("total_gib=", round(total_bytes / 1024**3, 2))
print("states=", dict(states))
print("ages=", dict(ages))
print("sources_with_multiple_variants=", sum(1 for count in sources.values() if count > 1))
print("max_variants_per_source=", max(sources.values(), default=0))
print("largest=")
for size, key, state, age_days in sorted(largest, reverse=True)[:12]:
    print(
        f"  {size / 1024**3:.2f} GiB key={key} state={state} age={age_days:.1f}d"
    )
