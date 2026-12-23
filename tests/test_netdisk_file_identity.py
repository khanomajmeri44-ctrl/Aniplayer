import json
from pathlib import Path

import pytest
from ab_monitor.services import netdisk_files
from ab_monitor.services.netdisk_files import NetdiskFile

ETAG = {"ETag": '"original"'}


@pytest.fixture
def transfer(tmp_path: Path) -> NetdiskFile:
    return NetdiskFile(tmp_path / "media" / "episode.mkv", "original", 8)


def replace_part(transfer: NetdiskFile, content: bytes) -> None:
    foreign = transfer.part.with_suffix(".foreign")
    foreign.write_bytes(content)
    foreign.replace(transfer.part)


def test_range_rejects_replaced_prefix(transfer: NetdiskFile) -> None:
    with transfer.open_part(0, ETAG) as stage:
        stage.write(b"good")
    replace_part(transfer, b"fake")
    retry = NetdiskFile(transfer.target, "original", 8)
    with pytest.raises(ValueError, match="暂存"):
        retry.request_range()


def test_reopen_checks_ownership_after_request(transfer: NetdiskFile) -> None:
    with transfer.open_part(0, ETAG) as stage:
        stage.write(b"good")
    offset, _ = transfer.request_range()
    replace_part(transfer, b"fake")
    with pytest.raises(ValueError, match="暂存"), transfer.open_part(offset, ETAG):
        pass
    assert transfer.part.read_bytes() == b"fake"


def test_full_response_cannot_truncate_unowned_part(transfer: NetdiskFile) -> None:
    transfer.part.write_bytes(b"keep")
    transfer.receipt.write_text(json.dumps({"etag": ETAG["ETag"]}))
    with pytest.raises(ValueError, match="暂存"), transfer.open_part(0, ETAG):
        pass
    assert transfer.part.read_bytes() == b"keep"


def test_replacement_during_write_cannot_publish(transfer: NetdiskFile) -> None:
    with pytest.raises(ValueError, match="暂存"):
        with transfer.open_part(0, ETAG) as stage:
            stage.write(b"original")
            replace_part(transfer, b"unwanted")
        transfer.publish(8)
    assert not transfer.target.exists()
    assert transfer.part.read_bytes() == b"unwanted"


def test_replacement_after_publication_receipt_cannot_publish(
    transfer: NetdiskFile, monkeypatch: pytest.MonkeyPatch
) -> None:
    with transfer.open_part(0, ETAG) as stage:
        stage.write(b"original")
    write_receipt = netdisk_files.atomic_write_json

    def replace_after_receipt(path, payload, **options):
        write_receipt(path, payload, **options)
        if "identity" in payload:
            replace_part(transfer, b"unwanted")

    monkeypatch.setattr(netdisk_files, "atomic_write_json", replace_after_receipt)
    with pytest.raises(ValueError, match="暂存"):
        transfer.publish(8)
    assert not transfer.target.exists()
    assert transfer.part.read_bytes() == b"unwanted"


def test_discard_preserves_replacement_and_receipt(transfer: NetdiskFile) -> None:
    with transfer.open_part(0, ETAG) as stage:
        stage.write(b"good")
    receipt = transfer.receipt.read_bytes()
    replace_part(transfer, b"fake")
    transfer.discard_part()
    assert transfer.part.read_bytes() == b"fake"
    assert transfer.receipt.read_bytes() == receipt


def test_interrupted_owned_part_resumes_and_publishes(transfer: NetdiskFile) -> None:
    with pytest.raises(ConnectionError), transfer.open_part(0, ETAG) as stage:
        stage.write(b"good")
        raise ConnectionError("interrupted")
    retry = NetdiskFile(transfer.target, "original", 8)
    assert retry.request_range() == (4, ETAG["ETag"])
    with retry.open_part(4, ETAG) as stage:
        stage.write(b"file")
    assert retry.publish(8) == 8
    assert retry.target.read_bytes() == b"goodfile"


def test_discard_removes_owned_part_after_interruption(transfer: NetdiskFile) -> None:
    with pytest.raises(InterruptedError), transfer.open_part(0, ETAG) as stage:
        stage.write(b"good")
        raise InterruptedError
    transfer.discard_part()
    assert not transfer.part.exists()
    assert not transfer.receipt.exists()
