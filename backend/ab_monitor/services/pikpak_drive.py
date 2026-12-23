"""Bounded inventory of a single offline task's original output."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .pikpak_verification import KeepOriginal, drive_id, exact_size, normalized_hash

MAX_FILES = 64
MAX_FOLDERS = 32


def account_storage(quota: Any) -> dict[str, int] | None:
    """Manager-only connection snapshot. Missing data or an unlimited account has no usable ratio."""
    if not isinstance(quota, Mapping):
        return None
    limit = exact_size(quota.get("limit"))
    value = str(quota.get("usage"))
    if not limit or not value.isascii() or not value.isdigit() or len(value) > 18:
        return None
    used = int(value)
    return {"used_bytes": used, "limit_bytes": limit, "available_bytes": max(0, limit - used)}


class TaskFiles(list[dict[str, Any]]):
    truncated = False


def _folder(row: Mapping[str, Any]) -> bool:
    return row.get("kind") == "drive#folder" or row.get("file_type") in {"folder", "folders", "drive#folder"}


def _file(row: Mapping[str, Any], parents: tuple[str, ...]) -> dict[str, Any]:
    if row.get("trashed") or (parents and row.get("parent_id") and row["parent_id"] != parents[-1]):
        raise KeepOriginal()
    return {
        "id": drive_id(row.get("id")), "name": str(row.get("name") or ""),
        "size": exact_size(row.get("size")), "hash": normalized_hash(row.get("hash")),
        "parents": list(parents), "parent_id": str(row.get("parent_id") or ""),
        "created_time": str(row.get("created_time") or ""),
        "web_link": str(row.get("web_content_link") or ""),
    }


def inventory(
    file_id: str, root: Mapping[str, Any], list_page: Callable[[str, str], Mapping[str, Any]],
) -> TaskFiles:
    """Return the same flattened view as before, carrying ancestry and partial-list information."""
    output = TaskFiles()
    if root.get("id") != drive_id(file_id) or root.get("trashed"):
        raise KeepOriginal()
    if not _folder(root):
        output.append(_file(root, ()))
        return output
    seen = {file_id}
    pages_left = MAX_FOLDERS * 2

    def walk(parents: tuple[str, ...]) -> None:
        nonlocal pages_left
        token = ""
        tokens: set[str] = set()
        folders: list[str] = []
        while True:
            if not pages_left or token in tokens:
                output.truncated = True
                break
            tokens.add(token)
            pages_left -= 1
            page = list_page(parents[-1], token)
            files = page.get("files")
            if not isinstance(files, list):
                output.truncated = True
                break
            for row in files:
                if not isinstance(row, dict) or not row.get("id"):
                    output.truncated = True
                    continue
                ident = drive_id(row["id"])
                if ident in seen or row.get("trashed"):
                    output.truncated = True
                    continue
                seen.add(ident)
                if _folder(row):
                    if len(parents) >= 4 or len(folders) >= 8:
                        output.truncated = True
                    else:
                        folders.append(ident)
                elif len(output) >= MAX_FILES:
                    output.truncated = True
                    return
                else:
                    output.append(_file(row, parents))
            token = str(page.get("next_page_token") or "")
            if not token:
                break
        for folder in folders:
            if len(output) >= MAX_FILES:
                output.truncated = True
                return
            walk((*parents, folder))

    walk((file_id,))
    return output
