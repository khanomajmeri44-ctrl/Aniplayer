from __future__ import annotations

import copy
import hashlib
import io
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


def make_owner(settings, cache, preferences, system_roots):
    from ab_monitor.playback.fonts import FontCatalogService

    def select(family):
        preferences.data.setdefault("subtitles", {})["font_family"] = family
        preferences.save()

    return FontCatalogService(
        configuration=lambda: settings, cache=cache, select_family=select, system_roots=system_roots
    )


def archive(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in files:
            z.writestr(name, data)
    return b.getvalue()


def observations(base, owner_factory=None):
    owner_factory = owner_factory or make_owner
    base = base.resolve()
    result = {}
    cases = [
        ("single", "font.ttf", b"font", 4, "error"),
        ("single-spaces", "font with 空格.otf", b"font", 4, "error"),
        ("single-empty", "font.ttf", b"", 0, "error"),
        ("single-too-large", "font.ttf", b"font", 30 * 1024 * 1024 + 1, "error"),
        ("single-incomplete", "font.ttf", b"f", 4, "error"),
        ("unsupported", "font.exe", b"font", 4, "error"),
        ("invalid-conflict", "font.ttf", b"font", 4, "invalid"),
        ("duplicate-error", "font.ttf", b"new", 3, "error"),
        ("duplicate-keep", "font.ttf", b"new", 3, "keep"),
        ("duplicate-replace", "font.ttf", b"new", 3, "replace"),
        ("bad-zip", "fonts.zip", b"bad", 3, "error"),
        ("empty-zip", "fonts.zip", archive([("readme.txt", b"foo")]), None, "error"),
        (
            "zip-nested",
            "fonts.zip",
            archive([("../one.ttf", b"one"), ("sub/two.otf", b"two"), ("readme.txt", b"foo")]),
            None,
            "error",
        ),
        ("zip-same-name", "fonts.zip", archive([("a/font.ttf", b"one"), ("b/font.ttf", b"two")]), None, "error"),
        ("zip-duplicate-error", "fonts.zip", archive([("font.ttf", b"new"), ("new.otf", b"new")]), None, "error"),
        ("zip-duplicate-keep", "fonts.zip", archive([("font.ttf", b"new"), ("new.otf", b"new")]), None, "keep"),
        ("zip-duplicate-replace", "fonts.zip", archive([("font.ttf", b"new"), ("new.otf", b"new")]), None, "replace"),
    ]
    original_stat = Path.stat

    def stat(path, *a, **kw):
        s = original_stat(path, *a, **kw)
        if str(path).startswith(str(base)):
            row = list(s)
            row[7] = row[8] = row[9] = 1000000000.0
            s = os.stat_result(row)
        return s

    for name, filename, data, length, conflict in cases:
        root = base / name
        root.mkdir(parents=True)
        settings = SimpleNamespace(static_dir=root / "static")
        settings.static_dir.mkdir()
        fontdir = settings.static_dir / "fonts"
        fontdir.mkdir()
        if "duplicate" in name:
            (fontdir / "font.ttf").write_bytes(b"old")
        trace = []
        stored = {}
        app = SimpleNamespace(data={"subtitles": {"font_family": "old", "unknown": "keep"}}, save=None)
        app.save = lambda trace=trace, app=app: trace.append(["save", copy.deepcopy(app.data)])
        cache = SimpleNamespace(
            get=lambda ns, key, ttl, *, stored=stored, trace=trace: (
                trace.append(["get", ns, key, ttl]) or copy.deepcopy(stored.get((ns, key)))
            ),
            set=lambda ns, key, value, *, stored=stored, trace=trace: (
                trace.append(["set", ns, key, copy.deepcopy(value)]),
                stored.__setitem__((ns, key), copy.deepcopy(value)),
            ),
        )
        mon = owner_factory(settings, cache, app, lambda: [])
        with mock.patch.object(Path, "stat", stat):
            try:
                payload = mon.upload_subtitle_font_payload(
                    filename, len(data) if length is None else length, io.BytesIO(data), conflict
                )
                value = {"payload": payload}
            except Exception as e:
                value = {"error": type(e).__name__, "message": str(e), "duplicates": getattr(e, "duplicates", None)}
        value["trace"] = trace
        value["settings"] = app.data
        value["files"] = {
            str(p.relative_to(root)): p.read_bytes().hex() for p in sorted(root.rglob("*")) if p.is_file()
        }
        ids = {
            hashlib.sha256(str(p.resolve()).encode("utf-8", "surrogateescape")).hexdigest()[:n]: "$ID:"
            + str(p.relative_to(root))
            for p in root.rglob("*")
            for n in [16, 24]
        }

        def normalize(value, *, ids=ids, root=root):
            if isinstance(value, dict):
                return {k: normalize(v) for k, v in value.items()}
            if isinstance(value, list):
                return [normalize(v) for v in value]
            if isinstance(value, str):
                for k, v in sorted(ids.items(), key=lambda row: len(row[0]), reverse=True):
                    value = value.replace(k, v)
                return value.replace(str(root), "$ROOT")
            return value

        result[name] = normalize(value)
    return result


def extra_observations(base, owner_factory=None):
    owner_factory = owner_factory or make_owner
    from unittest import mock

    base = base.resolve()
    rows = {}
    original_stat = Path.stat

    def stable(path, *args, **kwargs):
        value = original_stat(path, *args, **kwargs)
        if str(path).startswith(str(base)):
            values = list(value)
            values[7] = values[8] = values[9] = 1000000000.0
            value = os.stat_result(values)
        return value

    for case in [
        "uploaded-list",
        "uploaded-limit",
        "system-list",
        "system-cache-hit",
        "resolve-system-valid",
        "resolve-system-invalid",
        "resolve-system-unknown",
        "resolve-system-symlink-escape",
    ]:
        root = base / case
        root.mkdir(parents=True)
        static = root / "static"
        static.mkdir()
        fonts = static / "fonts"
        fonts.mkdir()
        system = root / "system"
        system.mkdir()
        other = root / "other"
        other.mkdir()
        for name, data in [
            ("One_Font.ttf", b"one"),
            ("one-Font.otf", b"duplicate-family"),
            ("Other.otf", b"other"),
            ("not-font.txt", b"ignored"),
        ]:
            (system / name).write_bytes(data)
        (other / "Outside.ttf").write_bytes(b"outside")
        (system / "Escape.ttf").symlink_to(other / "Outside.ttf")
        for name, data in [("uploaded.ttf", b"uploaded"), ("notfont.txt", b"ignored")]:
            (fonts / name).write_bytes(data)
        if case == "uploaded-limit":
            for i in range(85):
                (fonts / f"font-{i:03d}.ttf").write_bytes(b"font")
        trace = []
        cached = (
            [{"id": "historical-id", "family": "Old Family", "unknown": "preserve"}]
            if case == "system-cache-hit"
            else None
        )
        cache = SimpleNamespace(
            get=lambda ns, key, ttl, *, cached=cached, trace=trace: (
                trace.append(["get", ns, key, ttl]) or copy.deepcopy(cached)
            ),
            set=lambda ns, key, value, *, trace=trace: trace.append(["set", ns, key, copy.deepcopy(value)]),
        )
        mon = owner_factory(SimpleNamespace(static_dir=static), cache, None, lambda *, system=system: [system])
        with mock.patch.object(Path, "stat", stable):
            try:
                if case.startswith("uploaded"):
                    value = mon.subtitle_font_entries()
                elif case.startswith("system"):
                    value = mon.system_subtitle_font_entries()
                else:
                    selected = system / "One_Font.ttf"
                    wanted = hashlib.sha256(str(selected.resolve()).encode("utf-8", "surrogateescape")).hexdigest()[:24]
                    if case == "resolve-system-invalid":
                        wanted = "../not-valid"
                    if case == "resolve-system-unknown":
                        wanted = "0" * 24
                    if case == "resolve-system-symlink-escape":
                        wanted = hashlib.sha256(
                            str((other / "Outside.ttf").resolve()).encode("utf-8", "surrogateescape")
                        ).hexdigest()[:24]
                    value = mon.resolve_system_font_path(wanted)
                value = {"value": value}
            except Exception as error:
                value = {"error": type(error).__name__, "message": str(error)}
        value["trace"] = trace
        ids = {
            hashlib.sha256(str(p.resolve()).encode("utf-8", "surrogateescape")).hexdigest()[:n]: "$ID:"
            + str(p.relative_to(root))
            for p in root.rglob("*")
            if not p.is_symlink()
            for n in [16, 24]
        }

        def normalize(value, *, ids=ids, root=root):
            if isinstance(value, dict):
                return {k: normalize(v) for k, v in value.items()}
            if isinstance(value, (tuple, list)):
                return [normalize(v) for v in value]
            if isinstance(value, Path):
                value = str(value)
            if isinstance(value, str):
                for key, item in sorted(ids.items(), key=lambda row: len(row[0]), reverse=True):
                    value = value.replace(key, item)
                return value.replace(str(root), "$ROOT")
            return value

        rows[case] = normalize(value)
    return rows


def rule_observations(base, rules=None):
    if rules is None:
        from ab_monitor.playback import font_rules as rules
    base = base.resolve()
    base.mkdir(parents=True, exist_ok=True)
    rows = {}
    for operation in ["safe_font_upload_name", "safe_font_archive_name"]:
        for raw in [
            "Demo.ttf",
            "../Demo.ttf",
            "font with 中文.otf",
            ".ttf",
            "font.exe",
            "sub/fonts.zip",
            "fonts.rar",
            "unknown",
            "long" * 50 + ".woff2",
        ]:
            try:
                value = {"value": getattr(rules, operation)(raw)}
            except Exception as error:
                value = {"error": type(error).__name__, "message": str(error)}
            rows[operation + ":" + raw] = value
    for case in [
        "font-target",
        "font-target-escape",
        "unique-empty",
        "unique-collision",
        "catalog-empty",
        "catalog-supported-only",
        "catalog-change",
    ]:
        root = base / case
        root.mkdir()
        static = root / "static"
        static.mkdir()
        settings = SimpleNamespace(static_dir=static)
        fonts = static / "fonts"
        if case == "font-target-escape":
            outside = root / "outside"
            outside.mkdir()
            fonts.symlink_to(outside, target_is_directory=True)
        else:
            fonts.mkdir()
        if case == "unique-collision":
            (fonts / "font.ttf").write_bytes(b"first")
            (fonts / "font.2.ttf").write_bytes(b"second")
        if case.startswith("catalog-") and case != "catalog-empty":
            (fonts / "Font.ttf").write_bytes(b"font")
            (fonts / "NotFont.txt").write_bytes(b"ignored")
            os.utime(fonts / "Font.ttf", ns=(1000000000000000000, 1000000000000000000))
        try:
            if case.startswith("font-target"):
                value = rules.font_target(settings, "font.ttf")
            elif case.startswith("unique"):
                value = rules.unique_font_target(settings, "font.ttf")
            elif case == "catalog-change":
                first = rules.subtitle_font_catalog_stamp(fonts)
                (fonts / "Font.ttf").write_bytes(b"changed-font")
                os.utime(fonts / "Font.ttf", ns=(1000000000000000000, 1000000000000000000))
                value = [first, rules.subtitle_font_catalog_stamp(fonts)]
            else:
                value = rules.subtitle_font_catalog_stamp(fonts)
            value = {"value": str(value).replace(str(root), "$ROOT") if isinstance(value, Path) else value}
        except Exception as error:
            value = {"error": type(error).__name__, "message": str(error)}
        rows[case] = value
    return rows


def all_observations(root, owner_factory=None, rules=None):
    rows = observations(root, owner_factory)
    rows.update(extra_observations(root, owner_factory))
    rows.update(rule_observations(root / "rules", rules))
    return rows
