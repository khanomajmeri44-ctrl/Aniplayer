from __future__ import annotations

import copy
import hashlib
import json
from types import SimpleNamespace

HASH = "a" * 40
OTHER = "b" * 40


def encode(value):
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return str(len(value)).encode() + b":" + value
    if isinstance(value, list):
        return b"l" + b"".join(encode(x) for x in value) + b"e"
    return b"d" + b"".join(encode(k) + encode(v) for k, v in sorted(value.items())) + b"e"


class Inputs:
    def __init__(self, root, options):
        self.root = root
        self.options = options
        self.trace = []
        self.settings = SimpleNamespace(downloads_host=root, path_aliases={}, upload_max_bytes=1024**3)
        self.item = {
            "title": "Test Show",
            "raw_title": "Test Show S1",
            "season": 1,
            "episode_statuses": [
                {
                    "episode": n,
                    "status": "downloading",
                    "qb_tasks": [
                        {
                            "hash": HASH if n == 1 else OTHER,
                            "name": f"Show {n:02}.mkv",
                            "content_path": f"/downloads/Show/{n:02}.mkv",
                            "size": 50000000,
                        }
                    ],
                }
                for n in (1, 2)
            ],
            "local": {
                "files": [
                    {
                        "name": "01.mkv",
                        "relative": "Show/01.mkv",
                        "kind": "video",
                        "episode": 1,
                        "size": 50000000,
                        "completed": True,
                    }
                ]
            },
        }
        self.source = {
            "url": "https://fixture.invalid/a.torrent",
            "hash": HASH,
            "name": "Show 01",
            "source_type": "torrent",
        }

    def call(self, name, *args, **kw):
        self.trace.append([name, args, kw])
        error = self.options.get(name + "_error")
        if error:
            raise OSError(error)
        if name == "torrents":
            return [
                {
                    "hash": HASH,
                    "name": "Show 01",
                    "content_path": self.options.get("content_path", "/downloads/Show/01.mkv"),
                    "size": 50000000,
                }
            ]
        if name == "source":
            return self.source, {"save_path": "/downloads/Show"}
        if name == "torrent_context":
            return (
                {"hash": HASH, "url": self.source["url"], "name": "Show 01"}
                if not self.options.get("missing_source")
                else {}
            ), (None if self.options.get("missing_ab") else {"save_path": "/downloads/Show"})
        if name == "purpose":
            return "mikan"
        if name == "fetch_bytes":
            return self.options.get("torrent_bytes", encode({b"info": {b"name": b"01.mkv", b"length": 50000000}}))
        if name == "status":
            return None if self.options.get("missing_item") else copy.deepcopy(self.item)

    def available(self):
        return not self.options.get("unavailable")

    def chat_json(self, messages, **options):
        self.trace.append(["model", messages, options])
        if self.options.get("model_error"):
            raise OSError("model offline")
        return copy.deepcopy(self.options.get("result", {}))


def observations(root, make, rules):
    result = {}

    def run(name, method, payload, options=None, prepare=None):
        folder = root / name
        folder.mkdir()
        i = Inputs(folder, options or {})
        m = make(i)
        if prepare:
            prepare(i)
        try:
            value = {
                "return": (
                    type(m).source_upload_context(m, copy.deepcopy(payload))
                    if method == "source_upload_context"
                    else getattr(m, method)(copy.deepcopy(payload))
                )
            }
        except Exception as e:
            value = {"exception": type(e).__name__, "message": str(e)}
        value["trace"] = i.trace
        result[name] = json.loads(
            json.dumps(
                value, ensure_ascii=False, default=lambda x: x.hex() if isinstance(x, bytes) else str(x)
            ).replace(str(folder.resolve()), "$ROOT")
        )

    base = {"filename": "Show 01.mkv", "title": "Show", "episode": 1, "target_hint": "Show", "mode": "hash"}
    for name, opts in [
        ("unavailable", {"unavailable": True}),
        ("error", {"model_error": True}),
        ("empty", {}),
        (
            "wrong",
            {
                "result": {
                    "judgement": "wrong_file",
                    "warn": True,
                    "confidence": 0.9,
                    "reason": "Wrong",
                    "detected_episode": 2,
                    "risk_flags": ["title"],
                }
            },
        ),
        ("low", {"result": {"judgement": "wrong_file", "warn": True, "confidence": 0.54}}),
        ("threshold", {"result": {"judgement": "wrong_file", "warn": True, "confidence": 0.55}}),
        ("badconf", {"result": {"judgement": "wrong_file", "warn": True, "confidence": "bad"}}),
        ("match", {"result": {"judgement": "match", "warn": True, "confidence": 2}}),
        ("unknown", {"result": {"judgement": "unsupported", "confidence": -0.1}}),
        ("decimal", {"result": {"detected_episode": 1.5}}),
        ("limits", {"result": {"reason": "x" * 600, "detected_title": "x" * 200, "risk_flags": ["x" * 90] * 9}}),
    ]:
        run("filename-" + name, "upload_filename_check_payload", base, opts)
    for name, p in [
        ("missing-title", {"title": ""}),
        ("missing-episode", {"episode": None}),
        ("decimal-target", {"episode": 1.5}),
        ("encoded-file", {"filename": "%2FShow%2001.mkv"}),
        ("invalid-file", {"filename": ".."}),
        ("bad-episode", {"episode": "bad"}),
    ]:
        run("filename-" + name, "upload_filename_check_payload", {**base, **p})
    files = [
        {"name": "Show 01.mkv", "index": 0, "size": 50000000},
        {"name": "Show 02.mkv", "index": 1, "size": 50000000},
        {"name": "unknown.mkv", "index": 2, "size": 50000000},
        {"name": "notes.txt", "index": 3, "size": 20},
    ]
    bulk = {"bangumi_id": 1, "files": files}
    valid = {
        "matches": [
            {"file_index": 0, "episode": 1, "confidence": 0.9, "reason": "ok"},
            {"file_index": 1, "episode": 2, "confidence": 0.8},
        ],
        "unrecognized": [{"file_index": 2, "reason": "unknown"}],
    }
    for name, opts in [
        ("unavailable", {"unavailable": True}),
        ("error", {"model_error": True}),
        ("empty", {}),
        ("valid", {"result": valid}),
        ("duplicates", {"result": {"matches": valid["matches"] + [valid["matches"][0]]}}),
        ("invalid-target", {"result": {"matches": [{"file_index": 0, "episode": 99, "confidence": 0.9}]}}),
        ("invalid-index", {"result": {"matches": [{"file_index": 99, "episode": 1, "confidence": 0.9}]}}),
        ("low", {"result": {"matches": [{"file_index": 0, "episode": 1, "confidence": 0.54}]}}),
        ("threshold", {"result": {"matches": [{"file_index": 0, "episode": 1, "confidence": 0.55}]}}),
        (
            "malformed",
            {
                "result": {
                    "matches": [None, "bad", {"file_index": "bad"}],
                    "unrecognized": [None, {"file_index": 0, "reason": "no"}],
                }
            },
        ),
        ("missing-item", {"missing_item": True}),
    ]:
        run("bulk-" + name, "bulk_upload_plan_payload", bulk, opts)
    run("bulk-selected", "bulk_upload_plan_payload", {**bulk, "selected_episodes": [1]}, {"result": valid})
    run("bulk-selected-empty", "bulk_upload_plan_payload", {**bulk, "selected_episodes": []})
    run("bulk-no-video", "bulk_upload_plan_payload", {**bulk, "files": [files[-1]]})
    run("bulk-one-target", "bulk_upload_plan_payload", bulk, {}, lambda i: i.item["episode_statuses"].pop())
    run(
        "bulk-direct",
        "bulk_upload_plan_payload",
        {**bulk, "selected_episodes": [1]},
        {"unavailable": True},
        lambda i: i.item["episode_statuses"][0].update(qb_tasks=[]),
    )
    run(
        "bulk-source",
        "bulk_upload_plan_payload",
        {**bulk, "selected_episodes": [1]},
        {"unavailable": True},
        lambda i: i.item["episode_statuses"][0].update(
            qb_tasks=[], retry_source_url=i.source["url"], retry_source_hash=HASH
        ),
    )
    run(
        "bulk-fallback-hash",
        "bulk_upload_plan_payload",
        bulk,
        {"unavailable": True},
        lambda i: i.item["episode_statuses"][0].update(qb_tasks=[], primary_qb_hash=HASH),
    )
    run(
        "bulk-existing",
        "bulk_upload_plan_payload",
        bulk,
        {"unavailable": True},
        lambda i: (i.root / "Show").mkdir() or (i.root / "Show/01.mkv").write_bytes(b"original"),
    )
    def prepare_source(inputs):
        info = {b"name": b"01.mkv", b"length": 50000000}
        inputs.source["hash"] = hashlib.sha1(encode(info), usedforsecurity=False).hexdigest()

    pre = {"mode": "hash", "hash": HASH, "filename": "Show 01.mkv", "episode": 1, "content_length": 50000000}
    for name, p, opts in [
        ("hash", {}, {}),
        ("source", {"mode": "source"}, {}),
        ("empty", {"content_length": 0}, {}),
        ("too-large", {"content_length": 2**31}, {}),
        ("bad-size", {"content_length": "bad"}, {}),
        ("bad-mode", {"mode": "other"}, {}),
        ("bad-hash", {"hash": "bad"}, {}),
        ("subtitle", {"filename": "Show 02.ass", "content_length": 20}, {}),
        ("suffix", {"filename": "Show.txt"}, {}),
        ("size", {"content_length": 100000000}, {}),
        ("directory", {}, {"content_path": "/downloads/Show"}),
        ("outside", {}, {"content_path": "/outside/01.mkv"}),
        ("network", {}, {"torrents_error": "offline"}),
        ("busy", {}, {"ensure_error": "busy"}),
        ("parse", {"mode": "source"}, {"torrent_bytes": b"bad"}),
    ]:
        run(
            "preflight-" + name, "upload_preflight_payload", {**pre, **p}, opts,
            prepare_source if name == "source" else None,
        )
    for name, p, opts in [
        ("torrent", {"torrent_id": 7}, {}),
        ("missing-ab", {"torrent_id": 7}, {"missing_ab": True}),
        ("missing-source", {"torrent_id": 7}, {"missing_source": True}),
        (
            "rss",
            {"bangumi_id": 1, "episode": 2, "source_url": "https://fixture.invalid/a.torrent", "source_hash": HASH},
            {},
        ),
        ("invalid-id", {"torrent_id": "bad"}, {}),
        ("decimal", {"bangumi_id": 1, "episode": 1.5}, {}),
        ("context-error", {"torrent_id": 7}, {"torrent_context_error": "offline"}),
    ]:
        run("source-context-" + name, "source_upload_context", p, opts)
    for name, fn, args in [
        ("torrent-one", rules.torrent_content_entries, [encode({b"info": {b"name": b"01.mkv", b"length": 50000000}})]),
        (
            "torrent-many",
            rules.torrent_content_entries,
            [
                encode(
                    {
                        b"info": {
                            b"name": b"Show",
                            b"files": [{b"path": [b"01.mkv"], b"length": 50}, {b"path": [b"02.ass"], b"length": 20}],
                        }
                    }
                )
            ],
        ),
        ("torrent-no-info", rules.torrent_content_entries, [encode({b"foo": b"value"})]),
        ("torrent-invalid", rules.torrent_content_entries, [b"bad"]),
        (
            "torrent-path-escape",
            rules.torrent_content_entries,
            [encode({b"info": {b"name": b"../outside.mkv", b"length": 1}})],
        ),
        (
            "choose-exact",
            rules.choose_torrent_content_entry,
            [[{"path": "Show/01.mkv", "size": 50}, {"path": "Show/02.mkv", "size": 60}], "01.mkv"],
        ),
        ("choose-single", rules.choose_torrent_content_entry, [[{"path": "Show/01.mkv", "size": 50}], "renamed.mkv"]),
        (
            "choose-ambiguous",
            rules.choose_torrent_content_entry,
            [[{"path": "Show/01.mkv", "size": 50}, {"path": "Show/02.mkv", "size": 60}], "unknown.mkv"],
        ),
        (
            "choose-suffix",
            rules.choose_torrent_content_entry,
            [[{"path": "Show/01.mkv", "size": 50}, {"path": "Show/01.ass", "size": 60}], "unknown.ass"],
        ),
        ("size-empty", rules.upload_size_mismatch, [0, 100]),
        ("size-tolerance", rules.upload_size_mismatch, [50000000, 50000001]),
        ("size-mismatch", rules.upload_size_mismatch, [50000000, 100000000]),
    ]:
        try:
            result[name] = {"return": fn(*args)}
        except Exception as e:
            result[name] = {"exception": type(e).__name__, "message": str(e)}
    return result
