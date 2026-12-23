"""Strict query-parameter parsing for legacy upload compatibility endpoints."""

from __future__ import annotations

from dataclasses import dataclass

_TRUE_TOKENS = frozenset({"1", "true", "yes"})
_FALSE_TOKENS = frozenset({"0", "false", "no"})


def parse_query_bool(query: dict[str, list[str]], key: str, *, default: bool) -> bool:
    raw_list = query.get(key)
    if not raw_list:
        return default
    raw = str(raw_list[0]).strip().lower()
    if raw in _TRUE_TOKENS:
        return True
    if raw in _FALSE_TOKENS:
        return False
    raise ValueError(f"invalid boolean query parameter: {key}")


@dataclass(frozen=True, slots=True)
class CompatUploadParams:
    overwrite: bool
    confirm_size_mismatch: bool
    confirm_combined_replace: bool
    conflict_policy: str
    episode_kind: str
    episode_kind_explicit: bool


def parse_compat_upload_params(query: dict[str, list[str]]) -> CompatUploadParams:
    overwrite = parse_query_bool(query, "overwrite", default=True)
    confirm_size_mismatch = parse_query_bool(query, "confirm_size_mismatch", default=False)
    confirm_combined_replace = parse_query_bool(query, "confirm_combined_replace", default=False)
    raw_policy_list = query.get("conflict_policy")
    if raw_policy_list:
        conflict_policy = str(raw_policy_list[0]).strip()
        if conflict_policy not in {"replace", "keep_both"}:
            raise ValueError("invalid conflict_policy")
        if not overwrite and conflict_policy == "replace":
            raise ValueError("overwrite=false conflicts with conflict_policy=replace")
    else:
        conflict_policy = "replace"
    raw_kind_list = query.get("episode_kind")
    raw_kind = str(raw_kind_list[0]).strip().lower() if raw_kind_list else ""
    episode_kind_explicit = bool(raw_kind)
    episode_kind = raw_kind or "tv"
    if episode_kind not in {"tv", "sp"}:
        raise ValueError("invalid episode_kind")
    return CompatUploadParams(
        overwrite=overwrite,
        confirm_size_mismatch=confirm_size_mismatch,
        confirm_combined_replace=confirm_combined_replace,
        conflict_policy=conflict_policy,
        episode_kind=episode_kind,
        episode_kind_explicit=episode_kind_explicit,
    )
