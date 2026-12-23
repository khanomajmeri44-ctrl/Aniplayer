"""Real temporary-file and cache effects of the original upload transaction."""

from __future__ import annotations

import copy
import json
from contextlib import suppress
from typing import Any


class ManualCache:
    def __init__(self):
        self.value: Any = {"extension": {"keep": True}}
        self.fail = False

    def get_any(self, namespace, key):
        assert (namespace, key) == ("manual_uploads", "files")
        return copy.deepcopy(self.value)

    def set(self, namespace, key, value):
        assert (namespace, key) == ("manual_uploads", "files")
        if self.fail:
            raise RuntimeError("cache unavailable")
        self.value = copy.deepcopy(value)

    def update(self, namespace, key, mutation):
        value = mutation(self.get_any(namespace, key))
        self.set(namespace, key, value)
        return copy.deepcopy(value)


def observations(make, root):
    results = {}
    for name in [
        "new",
        "replace",
        "hardlink",
        "symlink",
        "outside",
        "other-directory",
        "missing-temp",
        "record-failure-recovery",
        "record-failure-manual-change",
        "restore-backup",
        "install-after-backup",
        "prepared-recovery",
        "changed-original",
        "changed-temporary",
        "unsupported-version",
        "bad-backup",
        "unsafe-journal",
        "short-stream",
        "complete-stream",
    ]:
        case_root = (root / name).resolve()
        case_root.mkdir()
        target = case_root / "Show.mkv"
        temporary = case_root / ".upload.part"
        temporary.write_bytes(b"uploaded-video")
        if name not in {"new", "missing-temp", "complete-stream", "short-stream"}:
            target.write_bytes(b"original-video")
        cache = ManualCache()
        owner = make(case_root, cache)
        error = None
        value = None
        try:
            if name in {"complete-stream", "short-stream"}:
                import io

                temporary.unlink()
                value = owner.write_uploaded_stream(
                    temporary, 3 if name == "complete-stream" else 8, io.BytesIO(b"abc")
                )
            else:
                if name == "hardlink":
                    import os

                    os.link(target, case_root / "same.mkv")
                if name == "symlink":
                    target.unlink()
                    target.symlink_to(temporary)
                if name == "outside":
                    target = case_root.parent / "outside.mkv"
                if name == "other-directory":
                    (case_root / "other").mkdir()
                    target = case_root / "other/Show.mkv"
                if name == "missing-temp":
                    temporary.unlink()
                if name.startswith("record-failure"):
                    cache.fail = True
                    with suppress(RuntimeError):
                        owner.install_uploaded_media(
                            target, temporary, "../Show.mkv", torrent_hash="A" * 40, validation={"keep": True}
                        )
                    cache.fail = False
                    if name.endswith("manual-change"):
                        target.write_bytes(b"manually-changed")
                    value = owner.recover_interrupted_media_uploads()
                elif name in {
                    "restore-backup",
                    "install-after-backup",
                    "prepared-recovery",
                    "changed-original",
                    "changed-temporary",
                    "unsupported-version",
                    "bad-backup",
                    "unsafe-journal",
                }:
                    backup = target.with_name(".Show.mkv.abupl-backup-fixed")
                    journal = {
                        "version": 2 if name == "unsupported-version" else 1,
                        "phase": "prepared",
                        "target": str(target),
                        "temporary": str(temporary),
                        "backup": str(backup),
                        "had_target": True,
                        "original_identity": list(owner.media_file_identity(target)),
                        "temporary_identity": list(owner.media_file_identity(temporary)),
                        "record": {"size": 14, "filename": "Show.mkv", "torrent_hash": "a" * 40},
                    }
                    if name in {"restore-backup", "install-after-backup"}:
                        target.replace(backup)
                    if name == "restore-backup":
                        temporary.unlink()
                    if name == "changed-original":
                        target.write_bytes(b"manually-changed")
                    if name == "changed-temporary":
                        temporary.write_bytes(b"foreign-temporary")
                    if name == "bad-backup":
                        journal["backup"] = str(case_root / "unrelated.mkv")
                    if name == "unsafe-journal":
                        journal["temporary"] = str(case_root.parent / "outside.part")
                    path = owner.media_upload_journal_dir / "case.json"
                    owner.write_media_upload_journal(path, journal)
                    value = owner.recover_media_upload_journal(path)
                else:
                    value = owner.install_uploaded_media(
                        target, temporary, "../Show.mkv", torrent_hash="A" * 40, validation={"keep": True}
                    )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        files = {}
        for path in sorted(case_root.rglob("*")):
            if path.is_file() and not path.is_symlink() and ".ab-media-locks" not in path.parts:
                relative = path.relative_to(case_root).as_posix()
                if ".abupl-backup-" in relative:
                    relative = relative.split(".abupl-backup-")[0] + ".abupl-backup-<token>"
                if path.suffix == ".json":
                    content = json.loads(path.read_text())
                    for field in ["original_identity", "temporary_identity", "uploaded_identity"]:
                        if field in content:
                            content[field] = "<identity>" if content[field] is not None else None
                    content.pop("created_at", None)
                    for field in ["target", "temporary", "backup"]:
                        content[field] = (
                            str(content[field])
                            .replace(str(case_root), "<root>")
                            .replace(str(case_root.parent), "<sandbox>")
                        )
                        if ".abupl-backup-" in content[field]:
                            content[field] = content[field].split(".abupl-backup-")[0] + ".abupl-backup-<token>"
                    relative = ".ab-upload-journals/case.json"
                else:
                    content = path.read_bytes().hex()
                files[relative] = content
        stored = copy.deepcopy(cache.value)
        if isinstance(stored, dict):
            normalized = {}
            for key, entry in stored.items():
                key = key.replace(str(case_root), "<root>")
                if isinstance(entry, dict) and "path" in entry:
                    entry["path"] = entry["path"].replace(str(case_root), "<root>")
                    entry["updated_at"] = "<timestamp>"
                normalized[key] = entry
            stored = normalized
        results[name] = {"return": value, "error": error, "files": files, "stored": stored}
    return results
