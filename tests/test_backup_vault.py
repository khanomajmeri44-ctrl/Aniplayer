import os

import pytest
from ab_monitor.backup.vault import (
    MIN_PASSWORD_LEN,
    BackupVaultError,
    decrypt_bundle,
    encrypt_bundle,
)

SECRET = "synthetic-export-password"


def _bundle(payload: bytes = b"payload-bytes", password: str = SECRET,
            header: dict | None = None) -> bytes:
    return encrypt_bundle(payload, password, header=header or {"format": "aniplayer-backup", "version": 1})


def test_round_trip_preserves_header_and_payload() -> None:
    blob = _bundle(b"state-snapshot-\x00-bytes", header={"format": "aniplayer-backup", "version": 1, "created_at": "x"})
    header, payload = decrypt_bundle(blob, SECRET)
    assert header["format"] == "aniplayer-backup"
    assert header["created_at"] == "x"
    assert payload == b"state-snapshot-\x00-bytes"


def test_wrong_password_is_rejected_without_leaking_detail() -> None:
    blob = _bundle()
    with pytest.raises(BackupVaultError) as exc:
        decrypt_bundle(blob, "totally-different-pass")
    assert "密码错误" in str(exc.value)


def test_tampered_ciphertext_fails_authentication() -> None:
    blob = bytearray(_bundle())
    blob[-1] ^= 0xFF
    with pytest.raises(BackupVaultError):
        decrypt_bundle(bytes(blob), SECRET)


def test_tampered_header_magic_is_rejected() -> None:
    blob = bytearray(_bundle())
    blob[0] = ord("X")
    with pytest.raises(BackupVaultError):
        decrypt_bundle(bytes(blob), SECRET)


def test_unsupported_version_is_rejected() -> None:
    blob = bytearray(_bundle())
    blob[8] = 0
    blob[9] = 9
    with pytest.raises(BackupVaultError) as exc:
        decrypt_bundle(bytes(blob), SECRET)
    assert "版本" in str(exc.value)


def test_short_export_password_is_refused() -> None:
    with pytest.raises(BackupVaultError) as exc:
        encrypt_bundle(b"x", "short", header={})
    assert str(MIN_PASSWORD_LEN) in str(exc.value)


def test_each_export_uses_fresh_salt_and_nonce() -> None:
    first, second = _bundle(), _bundle()
    assert first != second
    # 两个随机化完整位不同但都可解回同一明文。
    assert decrypt_bundle(first, SECRET)[1] == decrypt_bundle(second, SECRET)[1]


def test_garbage_input_is_rejected() -> None:
    with pytest.raises(BackupVaultError):
        decrypt_bundle(b"not-a-backup-at-all", SECRET)
    with pytest.raises(BackupVaultError):
        decrypt_bundle(b"", SECRET)


def test_scrypt_parameters_are_hardened() -> None:
    from ab_monitor.backup import vault

    assert vault._SCRYPT_N >= 2 ** 15
    assert vault._KEY_LEN == 32
    assert vault._NONCE_LEN == 12
    assert vault._SALT_LEN == 16
    assert os.urandom(1)  # sanity: os imported for randomness


def test_large_payload_round_trip() -> None:
    payload = os.urandom(512 * 1024)
    _, recovered = decrypt_bundle(_bundle(payload), SECRET)
    assert recovered == payload


def test_malformed_container_lengths_are_validation_errors() -> None:
    from ab_monitor.backup import vault

    blob = _bundle()
    salt_offset = len(vault.MAGIC) + 4
    nonce_offset = salt_offset + 2 + vault._SALT_LEN
    for offset in (salt_offset, nonce_offset):
        for length in (0, 1, 0xffff):
            damaged = blob[:offset] + length.to_bytes(2, "big") + blob[offset + 2:]
            with pytest.raises(BackupVaultError):
                decrypt_bundle(damaged, SECRET)
    for index in range(nonce_offset + 2 + vault._NONCE_LEN + 16):
        with pytest.raises(BackupVaultError):
            decrypt_bundle(blob[:index], SECRET)


def test_expanded_payload_limit_is_symmetric_and_inclusive(monkeypatch):
    from ab_monitor.backup import vault

    payload = b"repeated" * 500
    blob = _bundle(payload)
    monkeypatch.setattr(vault, "_CHUNK_BYTES", 37)
    monkeypatch.setattr(vault, "MAX_PAYLOAD_BYTES", len(payload))
    assert decrypt_bundle(_bundle(payload), SECRET)[1] == payload
    monkeypatch.setattr(vault, "MAX_PAYLOAD_BYTES", len(payload) - 1)
    with pytest.raises(BackupVaultError, match="过大"):
        decrypt_bundle(blob, SECRET)
    with pytest.raises(BackupVaultError, match="过大"):
        _bundle(payload)


@pytest.mark.parametrize("kind", ["truncated", "header", "not-gzip"])
def test_malformed_compressed_stream_is_a_validation_error(monkeypatch, kind):
    import gzip

    from ab_monitor.backup import vault

    compressed = {
        "truncated": gzip.compress(vault._pack_plaintext({}, b"test"))[:-2],
        "header": gzip.compress(b"\xff\xff\xff\xff"),
        "not-gzip": b"bad data",
    }[kind]
    monkeypatch.setattr(vault, "_decrypt_compressed", lambda *_: compressed)
    with pytest.raises(BackupVaultError):
        decrypt_bundle(b"opaque", SECRET)
