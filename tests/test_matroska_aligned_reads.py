"""Reuse bounded aligned header reads without omitting any selected text packets."""
from __future__ import annotations

import math
import time
from pathlib import Path

import pytest
from ab_monitor.matroska_text import extract_matroska_text
from test_matroska_text_extraction import block, document, element, fixture, integer, track


def observe_reads(source, monkeypatch, *, limit=None):
    reads, handles = [], []
    original = Path.open

    class Observed:
        def __init__(self, handle):
            self.handle = handle

        def read(self, count=-1):
            offset = self.handle.tell()
            value = self.handle.read(min(count, limit) if limit and count > 0 else count)
            reads.append((offset, count, len(value)))
            return value

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

    def opened(path, *args, **kwargs):
        handle = original(path, *args, **kwargs)
        if path != source:
            return handle
        handles.append(handle)
        return Observed(handle)

    monkeypatch.setattr(Path, 'open', opened)
    return reads, handles


def test_dense_av_headers_reuse_same_file_pages_while_preserving_last_selected_cue(tmp_path, monkeypatch):
    source = tmp_path / 'dense.mkv'
    frames = b''.join(element(0xA3, b'\x81\x00\x00\x80' + b'video' * 19) for _ in range(300))
    clusters = (element(0x1F43B675, integer(0xE7, 0) + frames + block(2, 125, b'first', 700))
                + element(0x1F43B675, integer(0xE7, 600_000) + block(2, -125, b'last', 2250)))
    source.write_bytes(document(track(1, 1, b'V_MPEG4/ISO/AVC') + track(2, 17, b'S_TEXT/UTF8'), clusters))
    original = source.read_bytes()
    reads, handles = observe_reads(source, monkeypatch)
    result = extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3)
    assert result is not None and b'first' in result and b'last' in result
    assert b'00:09:59,875 --> 00:10:02,125' in result
    # Hundreds of adjacent AV headers should require only one bounded read per
    # 4 KiB region, rather than re-requesting discarded bytes in the same region.
    assert len(reads) <= math.ceil(len(original) / 4096) + 2
    assert sum(count for _, count, _ in reads) <= len(original) + 3 * 4096
    assert all(offset % 4096 == 0 and count <= 8192 for offset, count, _ in reads)
    assert all(handle.closed for handle in handles)
    assert source.read_bytes() == original


@pytest.mark.parametrize('offset', [4093, 4095, 0, 1, 3])
def test_text_packet_across_page_boundary_and_short_eof_keep_full_timeline(tmp_path, monkeypatch, offset):
    source = tmp_path / 'boundary.mkv'
    payload = '独立完整字幕-'.encode() + b'x' * 300
    size = 8192
    for _ in range(3):
        data = fixture(video_bytes=size, payload=payload)
        size += (offset - data.index(payload)) % 4096
    data = fixture(video_bytes=size, payload=payload)
    assert data.index(payload) % 4096 == offset
    source.write_bytes(data)
    reads, handles = observe_reads(source, monkeypatch)
    result = extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3)
    assert result is not None and payload in result and b'later' in result
    assert b'00:00:00,125 --> 00:00:00,825' in result
    assert b'00:09:59,875 --> 00:10:02,125' in result
    assert all(position % 4096 == 0 and count <= 8192 for position, count, _ in reads)
    assert any(actual < requested for _, requested, actual in reads), 'Exercise the short final file region'
    assert all(handle.closed for handle in handles)
    assert source.read_bytes() == data


@pytest.mark.parametrize('limit', [1024, 2048])
def test_non_eof_short_reads_do_not_discard_an_entire_valid_track(tmp_path, monkeypatch, limit):
    source = tmp_path / 'short-read.mkv'
    source.write_bytes(fixture(video_bytes=9216))
    original = source.read_bytes()
    reads, handles = observe_reads(source, monkeypatch, limit=limit)
    result = extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3)
    assert result is not None and '简中'.encode() in result and b'later' in result
    assert b'00:09:59,875 --> 00:10:02,125' in result
    assert any(requested > actual and actual == limit for _, requested, actual in reads)
    assert all(handle.closed for handle in handles)
    assert source.read_bytes() == original


def test_refill_checks_cancellation_before_another_storage_read(tmp_path):
    from ab_monitor.matroska_text import _Reader
    source = tmp_path / 'read.bin'
    source.write_bytes(b'A' * 8192)
    class Canceled(RuntimeError):
        pass
    error = Canceled('canceled during refill')
    with source.open('rb', buffering=0) as handle:
        class Limited:
            calls = 0
            def read(self, count):
                self.calls += 1
                return handle.read(min(count, 1024))
            def __getattr__(self, name): return getattr(handle, name)
        limited = Limited()
        def checkpoint():
            if limited.calls:
                raise error
        reader = _Reader(limited, time.monotonic() + 3, checkpoint)
        reader.seek(2048)
        with pytest.raises(Canceled) as raised:
            reader.read(1)
        assert raised.value is error and limited.calls == 1
    assert handle.closed
