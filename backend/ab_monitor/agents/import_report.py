"""Ground netdisk completion notices in the files actually published and indexed."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..catalog.root_scan import regular_scan_file, scan_file_fingerprint
from ..rules.video_extras import video_extra

LOG = logging.getLogger("uvicorn.error.agent.import_report")


def indexed_tracks(library: Any, result: dict[str, Any]) -> dict[str, int]:
    paths = {
        Path(p)
        for p in result.get("webdav_files") or result.get("files") or []
        if isinstance(p, str) and Path(p).is_absolute() and not video_extra(p)
    }
    if not paths or not library:
        return {}
    counts = dict(main=len(paths), indexed=0, checked=0, embedded=0, zh=0)
    items: set[int] = set()
    try:
        for root in library.repository.list_roots(enabled_only=True):
            base = Path(root["host_path"])
            relative = {p.relative_to(base) for p in paths if p.is_relative_to(base)}
            if not relative:
                continue
            dirs = {str(parent) for p in relative for parent in p.parents}
            for (folder, name), row in library.repository.scan_index(root["id"], sorted(dirs)).items():
                path = base / folder / name
                if path not in paths or not row["available"] or row["missing_scans"]:
                    continue
                observed = regular_scan_file(path, base)
                if observed is None or scan_file_fingerprint(name, observed) != row["fingerprint"]:
                    continue
                items.add(int(row.get("item_id") or 0))
                paths.remove(path)
                counts["indexed"] += 1
                languages = row["media_info"].get("subtitle_languages")
                if isinstance(languages, list):
                    counts["checked"] += 1
                    counts["embedded"] += int(bool(languages))
                    counts["zh"] += int(
                        any(
                            str(lang).lower().split("-")[0] in {"zh", "zho", "chi", "chs", "cht", "cmn"}
                            for lang in languages
                        )
                    )
    except InterruptedError:
        raise
    except Exception:
        LOG.warning("No verified subtitle inventory for netdisk completion")
        return {}
    if not paths and len(items) == 1 and 0 not in items:
        counts["media_item_id"] = items.pop()
    return counts


def _detail_card(result: dict[str, Any], runtime: Any, principal: Any, ids: set[int]) -> str:
    if len(ids) != 1 or not runtime or not principal:
        return ""
    if not principal.get("is_admin") and "monitor.view" not in (principal.get("permissions") or ()):
        return ""
    from .ui_schema import normalize_ui_document

    try:
        rows = (runtime.research.catalog.snapshot() or {}).get("items") or []
        matches = [r for r in rows if r.get("media_item_id") in ids and r.get("scrape_state") == "matched"]
        if len(matches) != 1 or not matches[0].get("title"):
            return ""
        row = matches[0]
        key = int(row["id"])
        if key <= 0 or sum(r.get("id") == key for r in rows) != 1:
            return ""
        title = str(row["title"])[:120]
        path = f"/library/{key}"
        card = normalize_ui_document(
            {
                "version": 1,
                "root": {
                    "id": "library",
                    "type": "card",
                    "props": {"title": title},
                    "children": [
                        {
                            "id": "details",
                            "type": "button",
                            "props": {"label": "打开剧集详情"},
                            "action": {"type": "navigate", "path": path},
                        }
                    ],
                },
            }
        )

        def links(node: dict[str, Any]) -> bool:
            return (node.get("action") or {}).get("path") == path or any(links(c) for c in node.get("children") or [])

        docs = result.get("ui") or []
        if not any(links(doc.get("root") or {}) for doc in docs):
            result["ui"] = [card, *docs]
        return title
    except InterruptedError:
        raise
    except Exception:
        LOG.warning("Catalog detail unavailable after import")
        return ""


def ground_answer(
    result: dict[str, Any],
    context: dict[str, Any],
    runtime: Any = None,
    principal: Any = None,
    accepted: set[int] | None = None,
) -> None:
    ids = set(accepted or ())
    stats = context.get("track_report") or {}
    if stats.get("media_item_id") and stats.get("indexed") == stats.get("main"):
        ids.add(stats["media_item_id"])
    matched = _detail_card(result, runtime, principal, ids)
    if "track_report" in context:
        stats = context["track_report"]
        from ..services.fetch_intake import normalize_fetch_title

        title = str(context.get("title") or "").strip()
        name = matched or (normalize_fetch_title(title)[:100] if title else "")
        report = (f"《{name}》" if name else "") + f"网盘实际取回 {context.get('files_downloaded') or 0} 个视频。"
        if stats:
            report += f"排除明确附件后，{stats['indexed']}/{stats['main']} 个视频已建立片库索引，可能包含特别篇。"
            report += "已核对片库条目。" if matched else "作品归属仍需核对。"
        if stats and stats["checked"]:
            report += f"已核验字幕轨的 {stats['checked']} 个文件中，{stats['embedded']} 个含内封字幕，{stats['zh']} 个带中文语言标记。"
        else:
            report += "暂未取得内封字幕轨信息。"
        result["answer"] = report + "外挂字幕、画面硬字幕和实际播放情况仍需单独确认。"
    elif any(
        op.get("tool") == "quark_netdisk_fetch" and op.get("status") == "submitted"
        for op in result.get("operations") or []
    ):
        notes = [
            str(op.get("message") or "").strip()
            for op in result["operations"]
            if op.get("message") and op.get("tool") != "quark_netdisk_fetch"
        ]
        result["answer"] = "\n".join(
            [
                "已提交网盘取回，完成后会自动安排扫描。实际文件数、入库情况和字幕以核验结果为准，可在任务页查看进度。",
                *notes,
            ]
        )
