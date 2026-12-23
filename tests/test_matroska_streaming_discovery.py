"""Discover all clusters while already discovered clusters are being demuxed."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from ab_monitor.matroska_text import extract_matroska_text
from test_matroska_parallel_reads import source_with_clusters
from test_matroska_text_extraction import block, document, element, integer, track


def test_discovery_overlaps_cluster_io_and_keeps_last_cue(tmp_path, monkeypatch):
    source = source_with_clusters(tmp_path, count=24)
    original = source.read_bytes()
    positions = []
    pos = 0
    while (pos := original.find(b'\x1f\x43\xb6\x75', pos)) >= 0:
        positions.append(pos)
        pos += 4
    boundary = positions[12] // 4096 * 4096
    entered = threading.Event()
    handles = []
    opened = Path.open
    class Observed:
        def __init__(self, handle): self.handle = handle
        def __getattr__(self, key): return getattr(self.handle, key)
        def __enter__(self): return self
        def __exit__(self, *args): self.handle.close()
        def read(self, count=-1):
            if threading.current_thread().name.startswith('mkv-subtitle'):
                entered.set()
            elif self.handle.tell() >= boundary:
                assert entered.wait(.5), 'Owner scans the entire file before any cluster demux can begin'
            return self.handle.read(count)
    def open_source(path, *args, **kwargs):
        handle = opened(path, *args, **kwargs)
        if path != source:
            return handle
        handles.append(handle)
        return Observed(handle)
    monkeypatch.setattr(Path, 'open', open_source)
    value = extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3)
    assert value is not None and b'cue-0' in value and b'cue-23' in value
    assert b'00:00:23,125 --> 00:00:23,825' in value
    assert all(handle.closed for handle in handles)
    assert source.read_bytes() == original


def test_late_duplicate_metadata_discards_already_processed_clusters(tmp_path):
    source = source_with_clusters(tmp_path, count=24)
    data = source.read_bytes()
    # Rebuild the finite segment with a duplicate Info after the cluster body.
    body = data[data.index(b'\x15\x49\xa9\x66'):]
    source.write_bytes(element(0x1A45DFA3, element(0x4282, b'matroska')) +
                       element(0x18538067, body + element(0x1549A966, integer(0x2AD7B1, 1_000_000))))
    assert extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3) is None


def test_metadata_after_clusters_keeps_complete_existing_behavior(tmp_path):
    source = tmp_path / 'late-tracks.mkv'
    clusters = b''.join(element(0x1F43B675, integer(0xE7, i * 1000) +
                                block(2, 125, f'cue-{i}'.encode(), 700)) for i in range(16))
    data = document(track(1, 1, b'V_MPEG4/ISO/AVC') + track(2, 17, b'S_TEXT/UTF8'), b'')
    metadata = data[data.index(b'\x15\x49\xa9\x66'):]
    source.write_bytes(element(0x1A45DFA3, element(0x4282, b'matroska')) +
                       element(0x18538067, clusters + metadata))
    value = extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3)
    assert value is not None and b'cue-15' in value


def test_malformed_discovery_tail_does_not_hide_concurrent_storage_error(tmp_path, monkeypatch):
    import ab_monitor.matroska_text as demux
    source = source_with_clusters(tmp_path, count=8)
    data = source.read_bytes()
    body = data[data.index(b'\x15\x49\xa9\x66'):]
    source.write_bytes(element(0x1A45DFA3, element(0x4282, b'matroska')) +
                       element(0x18538067, body + b'\xec\x85x'))
    failed = threading.Event()
    error = OSError('storage disconnected while discovery rejected tail')
    original_elements = demux._Reader.elements
    def storage_error(*args):
        failed.set()
        raise error
    def ordered_tail(reader, start, end):
        for child in original_elements(reader, start, end):
            yield child
            if reader.budget is not None and child.tag == 0x1F43B675:
                assert failed.wait(1)
                # Make the competing storage failure fully recorded before
                # advancing the real malformed Segment tail, without sleeping.
                for thread in threading.enumerate():
                    if thread.name.startswith('mkv-subtitle'):
                        thread.join(1)
    monkeypatch.setattr(demux, '_cluster', storage_error)
    monkeypatch.setattr(demux._Reader, 'elements', ordered_tail)
    with pytest.raises(OSError) as caught:
        demux.extract_matroska_text(source, index=1, format='srt', deadline=time.monotonic() + 3)
    assert caught.value is error
