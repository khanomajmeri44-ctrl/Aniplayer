"""Input/effect recorder only; executes actual injected upload owners."""

import hashlib
import io
import json
from types import SimpleNamespace

from ab_monitor.uploads.finalization import UploadFinalizationService
from ab_monitor.uploads.installation import UploadInstallationService
from upload_installation_parity_scenarios import ManualCache
from upload_planning_parity_scenarios import encode

HASH = "a" * 40
SOURCE_INFO = {b"name": b"01.mkv", b"length": 10}
SOURCE_HASH = hashlib.sha1(encode(SOURCE_INFO), usedforsecurity=False).hexdigest()


def expected_task_receipt(target, save_path="/downloads/Show", *, has_content=True):
    observed = target.stat()
    return {
        "added_on": 101,
        "save_path": save_path,
        **({"content_path": str(target)} if has_content else {}),
        "media": {
            "path": str(target),
            "identity": [observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns],
        },
    }


def make(root, opts):
    from ab_monitor.uploads.execution import UploadExecutionService

    trace = []
    source_hash = opts.get("source_hash", SOURCE_HASH)
    cache = ManualCache()
    settings = SimpleNamespace(downloads_host=root, path_aliases={}, upload_max_bytes=100000000)

    class QB:
        paused = False
        source_mode = False

        def torrents(self):
            trace.append(["torrents"])
            if opts.get("qb_error"):
                raise OSError("qB unavailable")
            if opts.get("missing_qb"):
                return []
            return [
                {
                    "hash": source_hash if self.source_mode else HASH,
                    "name": "Show 01",
                    "content_path": opts.get("content_path", str(root / "Show/01.mkv")),
                    "save_path": "/downloads/Show",
                    "added_on": 101,
                    "size": 0 if opts.get("metadl") else 10,
                    "state": "pausedDL" if self.paused else ("metaDL" if opts.get("metadl") else opts.get("qb_state", "pausedDL")),
                    "dlspeed": 0,
                    "upspeed": 0,
                }
            ]

        def pause(self, value):
            self.paused = True
            trace.append(["pause", value])

        def resume(self, value):
            trace.append(["resume", value])

        def add_torrent_bytes(self, data, name, path, *, tag=None):
            trace.append(["add_torrent", data.hex(), name, path])

    qb = QB()

    def read(url, **kw):
        trace.append(["rss", url, kw])
        if opts.get("rss_error"):
            raise OSError("RSS unavailable")
        return opts.get("torrent_bytes", encode({b"info": SOURCE_INFO}))

    def context(payload):
        trace.append(["source_context", payload])
        qb.source_mode = True
        return {
            "url": "https://fixture.invalid/" + source_hash + ".torrent",
            "hash": source_hash,
            "name": "Show 01",
            "source_type": "rss",
        }, {"save_path": opts.get("save_path", "/downloads/Show")}

    m = SimpleNamespace()
    m.settings = settings
    m.qb = qb
    m.cache = cache
    m.rss = SimpleNamespace(registered_purpose=lambda url: "mikan", fetch_bytes=read)
    m.source_upload_context = context

    def ensure(values):
        trace.append(["ensure", values])
        if opts.get("busy"):
            raise ValueError("target busy")

    m.ensure_upload_targets_available = ensure
    m.upload_finalization = UploadFinalizationService(qb=lambda: qb)
    m.upload_installation = UploadInstallationService(
        cache=cache,
        root=lambda: root,
        timestamp=lambda: "2026-10-06T00:00:00+00:00",
        clock=lambda: 1000,
        token=lambda: "fixed",
        verify_publication_tasks=m.upload_finalization.require_tasks_paused_for_publication,
    )
    item = {
        "id": 7,
        "title": "Show",
        "local": {
            "paths": [str(root / "Show")],
            "files": [
                {"kind": "video", "completed": True, "episode": 1, "relative": "existing.mkv", "name": "existing.mkv"}
            ],
        },
        "episode_statuses": [{"episode": 1, "qb_tasks": [{"hash": HASH}]}],
    }
    m.status_item_by_id = lambda identifier: None if opts.get("missing_item") else item
    m.ab_bangumi_row = lambda identifier: {"save_path": opts.get("save_path", "/downloads/Show")}
    owner = UploadExecutionService(
        configuration=lambda: settings,
        qb=lambda: qb,
        rss=lambda: m.rss,
        planning=SimpleNamespace(source_upload_context=context),
        installation=m.upload_installation,
        finalization=m.upload_finalization,
        conflicts=SimpleNamespace(ensure_available=ensure),
        status=m.status_item_by_id,
        ab_row=m.ab_bangumi_row,
        candidates=lambda item, episode, episode_kind: [{"path": root / "Show/existing.mkv"}] if opts.get("existing") else [],
    )
    return owner, trace, cache


def observations(root, maker=make, conflict_factory=None):
    results = {}
    cases = [
        ("new", {}),
        ("existing", {"existing": True}),
        ("keep", {"existing": True, "policy": "keep_both"}),
        ("reject", {"existing": True, "overwrite": False}),
        ("short", {"short": True}),
        ("empty", {"length": 0}),
        ("limit", {"length": 100000001}),
        ("suffix", {"filename": "01.exe"}),
        ("busy", {"busy": True}),
        ("qb-error", {"qb_error": True}),
        ("missing-qb", {"missing_qb": True}),
        ("metadl", {"metadl": True}),
        ("rss-error", {"rss_error": True}),
        ("torrent-bad", {"torrent_bytes": b"bad"}),
        ("torrent-escape", {"torrent_bytes": encode({b"info": {b"name": b"../outside.mkv", b"length": 10}})}),
        ("save-outside", {"save_path": "/outside"}),
        ("content-directory", {"content_path": "/downloads/Show"}),
        ("size-reject", {"length": 10000000}),
        ("size-confirm", {"length": 10000000, "confirm": True, "short": True}),
        ("missing-item", {"missing_item": True}),
    ]
    for method in ["upload_for_torrent", "upload_for_source", "upload_for_episode_file"]:
        for name, opts in cases:
            folder = (root / (method + "-" + name)).resolve()
            folder.mkdir()
            (folder / "Show").mkdir()
            if opts.get("existing"):
                (folder / "Show/01.mkv").write_bytes(b"old-original")
                (folder / "Show/existing.mkv").write_bytes(b"old-original")
            owner, trace, cache = maker(folder, opts)
            if opts.get("record_error"):
                cache.fail = True
            length = opts.get("length", 10)
            content = b"abc" if opts.get("short") else b"0123456789"
            common = dict(
                filename=opts.get("filename", "01.mkv"),
                content_length=length,
                stream=io.BytesIO(content),
                conflict_policy=opts.get("policy", "replace"),
                validation={"method": "fixture"},
            )
            try:
                if method == "upload_for_torrent":
                    value = getattr(owner, method)(
                        torrent_hash=HASH,
                        overwrite=opts.get("overwrite", True),
                        confirm_size_mismatch=opts.get("confirm", False),
                        **common,
                    )
                elif method == "upload_for_source":
                    value = getattr(owner, method)(
                        payload={"bangumi_id": 7, "episode": 1},
                        overwrite=opts.get("overwrite", True),
                        confirm_size_mismatch=opts.get("confirm", False),
                        **common,
                    )
                else:
                    value = getattr(owner, method)(bangumi_id=7, episode=1, **common)
                for receipt in value.get("_qb_finalize", {}).get("expected_tasks", {}).values():
                    if "media" in receipt:
                        receipt["media"]["identity"] = "<file-identity>"
                result = {"return": value}
            except Exception as error:
                result = {"exception": type(error).__name__, "message": str(error)}
            result.update(
                trace=trace,
                cache=cache.value,
                files={
                    str(p.relative_to(folder)): p.read_bytes().hex()
                    for p in sorted(folder.rglob("*"))
                    if p.is_file() and ".media-locks" not in p.parts and ".media-upload-journal" not in p.parts
                },
            )
            # Lock filenames derive only from the canonical temp root and do not describe media.
            result["files"] = {
                k: v
                for k, v in result["files"].items()
                if not k.startswith((".ab-media-locks/", ".ab-media-upload-journal/"))
            }
            results[method + "-" + name] = json.loads(
                json.dumps(result, ensure_ascii=False, default=str).replace(str(folder), "$ROOT")
            )
    for status in ["queued", "running", "canceling", "waiting_input", "failed", "succeeded", "canceled"]:
        rows = {
            "fixture": {
                "id": "fixture",
                "type": "upload_finalize",
                "status": status,
                "payload": {"torrent_hashes": [HASH]},
                "updated_at": "2026-10-06T00:00:00+00:00",
            }
        }
        if conflict_factory:
            check = conflict_factory(rows)
        else:
            from ab_monitor.uploads.conflicts import UploadConflictService

            check = UploadConflictService(
                lambda predicate, rows=rows: [job for job in rows.values() if predicate(job)]
            ).ensure_available
        try:
            check([" " + HASH.upper() + " ", "invalid"])
            value = {"return": None}
        except Exception as error:
            value = {"exception": type(error).__name__, "message": str(error)}
        results["conflict-" + status] = value
    return results
