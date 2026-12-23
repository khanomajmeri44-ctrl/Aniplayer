"""Resumable HTTPS downloads. Partial files are private to the expected digest."""
from __future__ import annotations

import hashlib
import re
import time
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_BYTES = 2 * 1024 ** 3


class TransferError(Exception):
    pass


class SecureRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise TransferError("拒绝非 HTTPS 跳转。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _store(part: Path, offset: int, response) -> bool:
    if not response.url.startswith("https://"):
        raise TransferError("下载连接不安全。")
    if response.status == 206:
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
        if not match or int(match[1]) != offset or not offset <= int(match[2]) < int(match[3]):
            raise TransferError("服务器返回了错误的文件偏移。")
        length = int(match[3])
    elif response.status == 200:
        offset = 0  # The host may not support byte ranges.
        length = int(response.headers.get("Content-Length", "0"))
    else:
        raise TransferError("下载请求失败。")
    if length < 0 or length > MAX_BYTES:
        raise TransferError("镜像大小超出限制。")
    with part.open("ab" if offset else "wb") as f:
        while chunk := response.read(256 * 1024):
            if f.tell() + len(chunk) > (length or MAX_BYTES):
                raise TransferError("镜像数据长度异常。")
            f.write(chunk)
        return not length or f.tell() == length


def receive(target: Path, sha: str, url: str, *, fetch=None, pause=time.sleep, attempts=6) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or not url.startswith("https://"):
        raise TransferError("镜像信息无效。")
    part = target.parent / f".{target.name}.{sha[:16]}.part"
    if part.is_symlink() or (part.exists() and (not part.is_file() or part.stat().st_nlink > 1)):
        raise TransferError("不安全的下载缓存文件。")
    fetch = fetch or build_opener(SecureRedirect()).open
    for attempt in range(attempts):
        offset = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={offset}-"} if offset else {}
        try:
            request = Request(url, headers=headers)
            with fetch(request, timeout=90) as response:
                complete = _store(part, offset, response)
            if complete:
                if digest(part) != sha:
                    part.unlink()
                    raise TransferError("镜像 SHA-256 不匹配，请重新下载。")
                if target.exists() or target.is_symlink():
                    raise TransferError("目标已存在，请确认没有其他安装进程。")
                part.rename(target)
                return
        except HTTPError as exc:
            exc.close()
            if exc.code == 416 and offset:
                part.unlink()
            elif exc.code not in {408, 429, 500, 502, 503, 504}:
                raise TransferError(f"发行包下载失败 (HTTP {exc.code})。") from None
        except (OSError, HTTPException):
            pass
        if attempt + 1 < attempts:
            size = part.stat().st_size if part.exists() else 0
            print(f"网络传输中断，已保存 {size // 1048576} MiB，正在重试…", flush=True)
            pause(min(16, 2 ** attempt))
    raise TransferError("网络传输未完成。重新运行可断点续传，也可以手动下载离线镜像。")
