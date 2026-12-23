from __future__ import annotations

import copy
import hashlib
import urllib.parse
from functools import partial
from types import SimpleNamespace

TORRENT_INFO = b"d6:lengthi1e4:name8:Show.mkve"
TORRENT_BYTES = b"d4:info" + TORRENT_INFO + b"e"
HASH = hashlib.sha1(TORRENT_INFO, usedforsecurity=False).hexdigest()
URL = "https://example.test/" + HASH + ".torrent"
MAGNET = f"magnet:?xt=urn:btih:{HASH}"
SAVE = "/downloads/Show/Season 1"
SP_HASH = "b" * 40
SP_MAGNET = f"magnet:?xt=urn:btih:{SP_HASH}"
SP_URL = f"https://example.test/{SP_HASH}.torrent"
SOURCE = {
    "name": "Show - 01",
    "episode": 1,
    "hash": HASH,
    "url": URL,
    "magnet": MAGNET,
    "group_id": 2,
    "group_name": "Group",
}
ab = {
    "id": 7,
    "official_title": "Show",
    "save_path": SAVE,
    "rss_link": "https://mikanani.me/RSS/Bangumi?bangumiId=7&subgroupid=2",
}


class Clock:
    def __init__(self, trace):
        self.value = 1000.0
        self.trace = trace

    def time(self):
        self.value += 0.1
        return self.value

    monotonic = time

    def sleep(self, delay):
        self.trace.append(["sleep", delay])
        self.value += delay


class Inputs:
    def __init__(self, case=None, trace=None, state=None, reads=None):
        self.case = case or {}
        self.trace = [] if trace is None else trace
        self.state = copy.deepcopy(self.case.get("torrents", [])) if state is None else state
        self.reads = [0] if reads is None else reads
        self.clock = Clock(self.trace)
        self.revoked = False
        self.qb = SimpleNamespace(
            **{
                n: lambda *a, _n=n, **kw: self.call(_n, *a, **kw)
                for n in [
                    "torrents",
                    "torrent_files",
                    "add_url",
                    "add_torrent_bytes",
                    "set_location",
                    "resume",
                    "force_start",
                    "reannounce",
                    "top_priority",
                    "delete",
                ]
            }
        )
        self.rss = SimpleNamespace(
            **{
                n: lambda *a, _n=n, **kw: self.call(_n, *a, **kw)
                for n in ["registered_purpose", "fetch_bytes", "feed_items", "episode_sources"]
            }
        )
        owned_rows = [{"qb_hash": task["hash"], "bangumi_id": 7} for task in self.state if task.get("hash")]
        self.ab = SimpleNamespace(
            torrent_items=lambda: copy.deepcopy(owned_rows),
            bangumi_by_id=lambda value: [copy.deepcopy(ab)],
            torrent_by_id=lambda value: [{"id": value, "name": "Show - 01", "url": URL, "hash": HASH, "bangumi_id": 7}],
            rss_by_id=lambda value: [],
            bangumi_by_rss=lambda value: [],
        )

    def call(self, name, *a, **kw):
        self.trace.append([name, copy.deepcopy(a), copy.deepcopy(kw)])
        if self.case.get("fail") == name:
            raise OSError("controlled " + name + " failure")
        if name == "torrents":
            self.reads[0] += 1
            return copy.deepcopy(self.state) if self.reads[0] >= self.case.get("visible_after", 1) else []
        if name in {"add_url", "add_torrent_bytes"} and self.case.get("becomes_visible"):
            submitted_hash = HASH
            if name == "add_url":
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(a[0]).query)
                submitted_hash = query.get("xt", [""])[0].removeprefix("urn:btih:")
            filename = "Show SP01.mkv" if submitted_hash == SP_HASH else "Show.mkv"
            self.state.append(
                {
                    "hash": submitted_hash,
                    "name": "Show SP01" if submitted_hash == SP_HASH else "Show - 01",
                    "save_path": a[-1],
                    "content_path": a[-1] + "/" + filename,
                    "state": "downloading",
                    "size": 100,
                }
            )
        if name == "torrent_files":
            task = next((row for row in self.state if row["hash"] == a[0]), None)
            if task and task.get("content_path"):
                return [{"name": task["content_path"].rsplit("/", 1)[-1]}]
            return []
        if name == "delete" and (not self.case.get("delete_stuck")):
            self.state[:] = [row for row in self.state if row.get("hash") != a[0]]
        if name == "registered_purpose":
            return "mikan"
        if name == "fetch_bytes":
            return TORRENT_BYTES
        if name in {"feed_items", "episode_sources"}:
            return copy.deepcopy(self.case.get("sources", [SOURCE]))
        return None

    def path(self):
        self.trace.append(["root_path"])
        return "/downloads"

    def refresh(self, **kw):
        self.trace.append(["refresh", kw])

    def begin(self):
        self.checkpoint()
        self.trace.append(["begin_phase"])

    def checkpoint(self):
        if self.revoked:
            raise InterruptedError("revoked")

    def wait(self, seconds):
        self.checkpoint()
        self.clock.sleep(seconds)
        self.checkpoint()

    def commit(self, callback):
        self.checkpoint()
        callback()
        self.checkpoint()


def canonical(value):
    if isinstance(value, bytes):
        return {"bytes_hex": value.hex()}
    if isinstance(value, dict):
        return {str(k): canonical(v) for (k, v) in value.items()}
    if isinstance(value, (list, tuple)):
        return [canonical(v) for v in value]
    return value


def observations(factory):
    observed = {}

    def observe(name, method, args=(), kwargs=None, case=None):
        case = case or {}
        trace = []
        state = copy.deepcopy(case.get("torrents", []))
        reads = [0]
        inputs = Inputs(case, trace, state, reads)
        owner = factory(inputs)
        owner.torrent_context = lambda identifier: (
            copy.deepcopy({"id": identifier, "name": "Show - 01", "url": URL, "hash": HASH}),
            copy.deepcopy(ab),
        )
        owner.rss_source_context = lambda *a, **kw: (copy.deepcopy(SOURCE), copy.deepcopy(ab))
        args = copy.deepcopy(args)
        kwargs = copy.deepcopy(kwargs or {})
        try:
            operation = getattr(owner, method)
            if method == "prepare_existing_qb_retry":
                operation = partial(operation, before_remove=lambda: None)
            result = {"return": operation(*args, **kwargs)}
        except Exception as exc:
            result = {"error": f"{type(exc).__name__}: {exc}"}
        result.update(trace=trace, args=args, kwargs=kwargs, torrents=state)
        observed[name] = canonical(result)

    base = {"source_url": URL, "magnet": MAGNET, "title": "Show", "info_hash": HASH, "save_path": SAVE}
    for failure in [None, "add_url", "fetch_bytes", "add_torrent_bytes"]:
        observe("add-" + str(failure), "add_download_source_to_qb", kwargs=base, case={"fail": failure})
    observe("add-no-source", "add_download_source_to_qb", kwargs={**base, "source_url": None, "magnet": None})
    for title, rows in [
        ("absent", []),
        (
            "valid",
            [
                {
                    "hash": HASH,
                    "save_path": SAVE,
                    "content_path": SAVE + "/Show.mkv",
                    "state": "downloading",
                    "size": 100,
                }
            ],
        ),
        ("metadata", [{"hash": HASH, "save_path": SAVE, "state": "metaDL"}]),
    ]:
        observe("prepare-retry-" + title, "prepare_existing_qb_retry", (HASH, SAVE), case={"torrents": rows})
        observe("retry-" + title, "retry_download", (81,), case={"torrents": rows, "becomes_visible": True})
        observe(
            "source-retry-" + title,
            "retry_download_from_source",
            (7, 1),
            case={"torrents": rows, "becomes_visible": True},
        )
    for method in ["retry_download", "retry_download_from_source"]:
        observe(method + "-dry", method, (81,) if method == "retry_download" else (7, 1), kwargs={"dry_run": True})
    for suffix, values in [
        ("empty", []),
        ("single", [SOURCE]),
        ("same-episode", [SOURCE, {**SOURCE, "hash": "b" * 40}]),
        ("decimal", [SOURCE, {**SOURCE, "episode": 1.5, "hash": "b" * 40}]),
        ("sp", [SOURCE, {**SOURCE, "episode_kind": "sp", "hash": SP_HASH, "url": SP_URL, "magnet": SP_MAGNET}]),
        ("missing", [{"name": "missing", "episode": 1}]),
    ]:
        for dry in [True, False]:
            observe(
                "initial-" + suffix + "-" + str(dry),
                "ensure_initial_downloads",
                (values, SAVE, dry),
                case={"becomes_visible": True},
            )
    for location in [SAVE, "/downloads", "/other"]:
        observe(
            "initial-existing-" + location,
            "ensure_initial_downloads",
            ([SOURCE], SAVE),
            case={"torrents": [{"hash": HASH, "save_path": location, "name": "Show - 01", "state": "downloading"}]},
        )
    for failure in ["resume", "set_location", "reannounce", "top_priority", "add_url", "fetch_bytes"]:
        observe(
            "initial-fail-" + failure,
            "ensure_initial_downloads",
            ([SOURCE], SAVE),
            case={"fail": failure, "becomes_visible": True},
        )
    for rows in [
        [],
        [{"hash": HASH, "save_path": SAVE, "size": 100, "state": "downloading"}],
        [{"hash": HASH, "save_path": SAVE, "size": 0, "state": "metaDL"}],
    ]:
        observe(
            "metadata-" + str(len(observed)),
            "fallback_metadata_download_with_torrent",
            kwargs={k: v for (k, v) in base.items() if k != "magnet"},
            case={"torrents": rows, "becomes_visible": True},
        )
    for failure in [None, "set_location", "resume", "force_start", "reannounce"]:
        observe(
            "finalize-" + str(failure),
            "finalize_qb_download",
            (HASH, SAVE),
            kwargs={"force_start": True},
            case={"torrents": [{"hash": HASH, "save_path": SAVE}], "fail": failure},
        )
    for dry in [True, False]:
        observe(
            "replacement-" + str(dry), "submit_replacement_source", (SOURCE, SAVE, dry), case={"becomes_visible": True}
        )
    return observed
