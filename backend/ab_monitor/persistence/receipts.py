"""Whitelist identities for receipts of already accepted external mutations."""
from __future__ import annotations

import base64
import json
import re
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

PIKPAK_FILES_OPERATION = '/drive/v1/files'
MAX_RECEIPT_BODY = 2 * 1024 * 1024
_MAX_CORRELATION_BODY = 32 * 1024
_IDENTITY = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
_HEX_HASH = re.compile(r'[a-fA-F0-9]{40}\Z')
_BASE32_HASH = re.compile(r'[A-Za-z2-7]{32}\Z')


def qb_hashes_identity(value: object) -> str:
    """Only canonical torrent hashes may enter qB completion receipts."""
    if not isinstance(value, str):
        return ''
    hashes = value.split('|')
    if not hashes or any(not re.fullmatch(r'[a-fA-F0-9]{40}|[a-fA-F0-9]{64}', h) for h in hashes):
        return ''
    return '|'.join(h.lower() for h in hashes[:4])


def is_pikpak_files_mutation(request: Request) -> bool:
    url = urlsplit(request.full_url)
    return (request.get_method() == 'POST' and url.scheme == 'https'
            and url.netloc.lower() in {'api-drive.mypikpak.com', 'api-drive.mypikpak.com:443'}
            and url.path == PIKPAK_FILES_OPERATION)


def _correlation_hash(request: Request) -> str:
    body = request.data
    if not isinstance(body, bytes) or len(body) > _MAX_CORRELATION_BODY:
        return ''
    try:
        payload = json.loads(body)
        magnet = payload.get('url') if isinstance(payload, dict) else None
        if isinstance(magnet, dict):
            # PikPak 的 files 接口要求 url 为 {"url": magnet} 对象。
            magnet = magnet.get('url')
        if not isinstance(magnet, str):
            return ''
        url = urlsplit(magnet)
        if url.scheme != 'magnet':
            return ''
        for value in parse_qs(url.query).get('xt', []):
            if not value.lower().startswith('urn:btih:'):
                continue
            torrent_hash = value[9:]
            if _HEX_HASH.fullmatch(torrent_hash):
                return torrent_hash.lower()
            if _BASE32_HASH.fullmatch(torrent_hash):
                return base64.b32decode(torrent_hash.upper()).hex()
    except (ValueError, TypeError, RecursionError):
        pass
    return ''


def pikpak_files_identity(request: Request, body: bytes | None) -> str:
    """Return only task/file ID or a torrent hash; never a URL/body/name/token."""
    if body is not None and len(body) <= MAX_RECEIPT_BODY:
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError, RecursionError):
            payload = None
        if isinstance(payload, dict):
            if payload.get('error') or payload.get('error_code'):
                return ''
            task = payload.get('task')
            identity = task.get('id') if isinstance(task, dict) else None
            identity = identity or payload.get('id')
            if isinstance(identity, str) and _IDENTITY.fullmatch(identity):
                return identity
    return _correlation_hash(request)
