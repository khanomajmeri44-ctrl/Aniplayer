"""Encrypted bundle format for full-state backups.

File layout (all integers big-endian):

    MAGIC(8) | version(u16) | kdf_id(u8) | cipher_id(u8)
    | salt_len(u16) | salt | nonce_len(u16) | nonce | ciphertext

- KDF: scrypt (N=2**15, r=8, p=1, 32-byte key); the memory cost pins brute
  force on the password well above what a leaked export file allows cheaply.
- Cipher: AES-256-GCM; the magic+version bytes are the AAD so format or
  version tampering fails authentication.
- Plaintext (before gzip): u32 header length + header JSON + inner payload.
  Everything — including the descriptive header — stays encrypted; a wrong
  password surfaces as a single "password wrong or file damaged" error.
"""
from __future__ import annotations

import contextlib
import gzip
import io
import json
import os
import struct
import zlib
from collections.abc import Iterator
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"ANIPLBK1"
FORMAT_VERSION = 1
KDF_SCRYPT = 1
CIPHER_AES256_GCM = 1

_SCRYPT_N = 2 ** 15
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_MAXMEM = 128 * 1024 * 1024
_KEY_LEN = 32
_SALT_LEN = 16
_NONCE_LEN = 12
MIN_PASSWORD_LEN = 8
MAX_BUNDLE_BYTES = 2 * 1024**3
# The export may compress substantially. Bound the *expanded* stream as
# well, independently of the upload size and any lengths in the manifest.
MAX_PAYLOAD_BYTES = 8 * 1024**3
_MAX_HEADER_BYTES = 1024**2
_CHUNK_BYTES = 1024**2


class BackupVaultError(ValueError):
    """Password mismatch, damaged file or unsupported format."""


def _pack_plaintext(header: dict[str, Any], payload: bytes) -> bytes:
    header_bytes = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(header_bytes) > _MAX_HEADER_BYTES or len(payload) > MAX_PAYLOAD_BYTES:
        raise BackupVaultError("备份内容过大")
    return struct.pack(">I", len(header_bytes)) + header_bytes + payload


def _read_header(stream: gzip.GzipFile) -> dict[str, Any]:
    prefix = stream.read(4)
    if len(prefix) != 4:
        raise BackupVaultError("备份文件已损坏")
    (header_len,) = struct.unpack(">I", prefix)
    if not 0 < header_len <= _MAX_HEADER_BYTES:
        raise BackupVaultError("备份文件头长度无效")
    data = stream.read(header_len)
    if len(data) != header_len:
        raise BackupVaultError("备份文件已损坏")
    try:
        header = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise BackupVaultError("备份文件已损坏") from exc
    if not isinstance(header, dict):
        raise BackupVaultError("备份文件已损坏")
    return header


def _derive_key(password: str, salt: bytes) -> bytes:
    params: dict[str, Any] = {
        "salt": salt,
        "length": _KEY_LEN,
        "n": _SCRYPT_N,
        "r": _SCRYPT_R,
        "p": _SCRYPT_P,
    }
    with_ceiling: dict[str, Any] = dict(params, maxmem=_SCRYPT_MAXMEM)
    try:
        # cryptography>=50 dropped maxmem (the OpenSSL ceiling went with it).
        kdf = Scrypt(**with_ceiling)
    except TypeError:
        kdf = Scrypt(**params)
    return kdf.derive(password.encode("utf-8"))


def encrypt_bundle(payload: bytes, password: str, *, header: dict[str, Any]) -> bytes:
    if len(password) < MIN_PASSWORD_LEN:
        raise BackupVaultError(f"导出密码至少需要 {MIN_PASSWORD_LEN} 个字符")
    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    key = _derive_key(password, salt)
    plaintext = gzip.compress(_pack_plaintext(header, payload), compresslevel=6)
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, MAGIC + struct.pack(">H", FORMAT_VERSION))
    blob = (
        MAGIC
        + struct.pack(">HBB", FORMAT_VERSION, KDF_SCRYPT, CIPHER_AES256_GCM)
        + struct.pack(">H", len(salt))
        + salt
        + struct.pack(">H", len(nonce))
        + nonce
        + ciphertext
    )
    if len(blob) > MAX_BUNDLE_BYTES:
        raise BackupVaultError("备份文件过大")
    return blob


def _decrypt_compressed(blob: bytes, password: str) -> bytes:
    if len(blob) > MAX_BUNDLE_BYTES:
        raise BackupVaultError("备份文件过大")
    prefix_len = len(MAGIC) + 4 + 2 + _SALT_LEN + 2 + _NONCE_LEN + 16
    if len(blob) < prefix_len or blob[: len(MAGIC)] != MAGIC:
        raise BackupVaultError("不是有效的 AniPlayer 备份文件")
    version, kdf_id, cipher_id = struct.unpack(">HBB", blob[len(MAGIC): len(MAGIC) + 4])
    if version != FORMAT_VERSION:
        raise BackupVaultError(f"不支持的备份格式版本 {version}")
    if kdf_id != KDF_SCRYPT or cipher_id != CIPHER_AES256_GCM:
        raise BackupVaultError("不支持的备份加密参数")
    offset = len(MAGIC) + 4
    (salt_len,) = struct.unpack(">H", blob[offset: offset + 2])
    offset += 2
    if salt_len != _SALT_LEN:
        raise BackupVaultError("备份文件已损坏")
    salt = blob[offset: offset + salt_len]
    offset += salt_len
    (nonce_len,) = struct.unpack(">H", blob[offset: offset + 2])
    offset += 2
    if nonce_len != _NONCE_LEN:
        raise BackupVaultError("备份文件已损坏")
    nonce = blob[offset: offset + nonce_len]
    offset += nonce_len
    ciphertext = memoryview(blob)[offset:]
    key = _derive_key(password, salt)
    try:
        return AESGCM(key).decrypt(
            nonce, ciphertext, MAGIC + struct.pack(">H", FORMAT_VERSION)
        )
    except InvalidTag as exc:
        raise BackupVaultError("密码错误或备份文件已损坏") from exc


@contextlib.contextmanager
def open_bundle(blob: bytes, password: str) -> Iterator[tuple[dict[str, Any], gzip.GzipFile]]:
    """Authenticate first. Only the compressed bytes need to stay in memory."""
    with io.BytesIO(_decrypt_compressed(blob, password)) as compressed:
        try:
            with gzip.GzipFile(fileobj=compressed, mode="rb") as stream:
                yield _read_header(stream), stream
        except (gzip.BadGzipFile, EOFError, zlib.error) as exc:
            raise BackupVaultError("备份文件已损坏") from exc


def payload_chunks(stream: gzip.GzipFile, consumed: int = 0) -> Iterator[bytes]:
    remaining = MAX_PAYLOAD_BYTES - consumed
    if remaining < 0:
        raise BackupVaultError("备份内容过大")
    while chunk := stream.read(min(_CHUNK_BYTES, remaining + 1)):
        remaining -= len(chunk)
        if remaining < 0:
            raise BackupVaultError("备份内容过大")
        yield chunk


def decrypt_bundle(blob: bytes, password: str) -> tuple[dict[str, Any], bytes]:
    with open_bundle(blob, password) as (header, stream):
        return header, b"".join(payload_chunks(stream))
