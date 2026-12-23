"""Resolve model selections against retrieved evidence, never model-authored metadata."""
from __future__ import annotations

import math
from typing import Any


def positive_id(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        result = int(str(value))
        return result if result > 0 else 0
    except (TypeError, ValueError):
        return 0


def rating_number(value: Any) -> float | None:
    try:
        result = float(value)
        return result if math.isfinite(result) and 0 < result <= 10 else None
    except (TypeError, ValueError):
        return None


class RecommendationEvidence:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def record(self, tool: str, payload: dict[str, Any]) -> None:
        if not payload.get("ok"):
            return
        source = {
            "lookup_work": "bangumi",
            "search_bangumi": "bangumi",
            "get_bangumi_subject": "bangumi",
            "find_related_bangumi": "bangumi",
            "browse_airing_calendar": "bangumi",
            "search_bangumi_by_tag": "bangumi",
            "find_person_works": "bangumi",
            "search_mikan": "mikan",
            "search_local_library": "local",
            "list_user_library": "local",
        }.get(tool)
        if not source:
            return
        allowed = {"bangumi", "mikan", "local"}
        rows = payload.get("results") or [payload.get("subject")]
        for row in rows:
            if isinstance(row, dict):
                declared = [value for value in row.get("_evidence_sources") or [] if value in allowed]
                self.rows.append({**row, "source": declared[0] if declared else source})

    def resolve(self, selection: dict[str, Any]) -> dict[str, Any] | None:
        ids = {key: positive_id(selection.get(key)) for key in ("bangumi_subject_id", "mikan_id", "local_id")}
        if not any(ids.values()):
            return None
        # Each supplied identifier is observed somewhere in the evidence; a
        # completely unobserved primary id is a model invention and is dropped.
        key = next(key for key, value in ids.items() if value)
        matches = [row for row in self.rows if positive_id(row.get(key)) == ids[key]]
        if not matches:
            return None
        # A secondary id must co-occur with the primary id to be attached.
        # Mikan entries frequently carry no bangumi link (e.g. mikan 4015
        # "再见,拉拉" vs bangumi 495291 "再见菈菈"), so a correct merge of the
        # two providers can never be proven. Degrade to the verified primary
        # identity instead of erasing the whole work: an unproven secondary id
        # is discarded (never attached), which keeps wrong-source actions
        # impossible while "我想看X" still returns X.
        proven = dict(ids)
        for other, value in ids.items():
            if other != key and value and not any(positive_id(row.get(other)) == value for row in matches):
                proven[other] = 0
        # Enrich through provider IDs only, never approximate model-written names.
        subject_ids = {positive_id(row.get("bangumi_subject_id")) for row in matches} - {0}
        if subject_ids:
            matches = [row for row in self.rows if row in matches or positive_id(row.get("bangumi_subject_id")) in subject_ids]
        primary = next((row for row in reversed(matches) if row["source"] == "bangumi"), matches[0])
        def pick(field: str) -> Any:
            return primary.get(field) or next((row.get(field) for row in matches if row.get(field) is not None), None)
        subject_id = positive_id(pick("bangumi_subject_id"))
        # Only attach a download source that is linked by evidence to this item.
        mikan_id = proven["mikan_id"] or positive_id(pick("mikan_id"))
        # A merged evidence row that carries a local id is itself proof of a
        # library match; attach it even when the model omitted local_id.
        local_id = proven["local_id"] or positive_id(pick("local_id"))
        title = str(primary.get("name_cn") or primary.get("title") or primary.get("name") or "").strip()[:240]
        if not title:
            return None
        sources = list(
            dict.fromkeys(
                value
                for row in matches
                for value in (row.get("_evidence_sources") or [row["source"]])
            )
        )
        citations = []
        if subject_id:
            citations.append({"label": "Bangumi", "url": f"https://bangumi.tv/subject/{subject_id}"})
        if mikan_id:
            citations.append({"label": "Mikan", "url": f"https://mikanani.me/Home/Bangumi/{mikan_id}"})
        return {
            "key": f"bangumi:{subject_id}" if subject_id else f"mikan:{mikan_id}" if mikan_id else f"local:{local_id}",
            "_total": positive_id(pick("eps")) or None,
            "title": title, "original_title": str(primary.get("name") or "")[:240],
            "summary": str(pick("summary") or "")[:600], "cover": str(pick("cover") or ""),
            "year": positive_id(pick("year")) or None, "rating_score": rating_number(pick("rating")),
            "rating_total": pick("rating_total"), "confidence": 0.9,
            "reason": str(selection.get("reason") or "检索到的资料与本轮需求相关。")[:400],
            "sources": sources, "locally_available": bool(local_id), "local_bangumi_id": local_id or None,
            "bangumi_subject_id": subject_id or None, "mikan_id": mikan_id or None, "citations": citations,
        }
