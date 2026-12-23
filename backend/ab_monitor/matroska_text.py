"""Bounded text-track demuxing; seek past AV bytes rather than decoding them.

Only the simple, fully specified S_TEXT/UTF8 and S_TEXT/ASS mappings are handled.
Unknown sizes, compression, lacing or timing rules use the existing FFmpeg path.
This reads every cluster; it does not trust a potentially incomplete cue index.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain, islice
from pathlib import Path
from typing import BinaryIO

from .file_identity import FileVersion, media_file_version
from .media_input import MediaInputChanged, open_media_input

MAX_TEXT = 16 * 1024 * 1024
MAX_NODES = 2_000_000
MAX_CUES = 100_000
# Extra readers across all files are bounded; busy/small files keep the serial path.
_READ_SLOTS = threading.BoundedSemaphore(4)


class _Unsupported(ValueError):
    pass


class _UnknownSize(_Unsupported):
    pass


class _ReadStopped(RuntimeError):
    pass


class _Budget:
    def __init__(self, nodes: int):
        self.lock = threading.Lock()
        self.nodes, self.text, self.blocks = nodes, 0, 0

    def node(self) -> None:
        with self.lock:
            self.nodes += 1
            if self.nodes > MAX_NODES:
                raise _Unsupported('element limit')

    def subtitle(self, size: int) -> None:
        with self.lock:
            self.text += size
            self.blocks += 1
            if self.text > MAX_TEXT or self.blocks > MAX_CUES:
                raise _Unsupported('subtitle limit')


@dataclass(frozen=True)
class _Element:
    tag: int
    start: int
    end: int


class _Reader:
    def __init__(self, handle: BinaryIO, deadline: float, checkpoint: Callable[[], None] | None):
        self.handle, self.deadline, self.checkpoint = handle, deadline, checkpoint
        self.nodes = 0
        self.position = 0
        self.window_start = 0
        self.window = b''
        self.budget: _Budget | None = None

    def seek(self, position: int) -> None:
        self.position = position

    def tell(self) -> int:
        return self.position

    def check(self) -> None:
        if self.checkpoint:
            self.checkpoint()
        if time.monotonic() >= self.deadline:
            raise ValueError('内封字幕提取超时，请稍后重试')

    def read(self, count: int) -> bytes:
        if count == 0:
            return b''
        offset = self.position - self.window_start
        if offset >= 0 and offset + count <= len(self.window):
            value = self.window[offset:offset + count]
        elif count <= 512:
            # Reuse the complete aligned file region instead of discarding most
            # of a fetched page between nearby block headers. At most two 4 KiB
            # regions are needed when these small requested bytes cross a boundary.
            aligned = self.position - self.position % 4096
            offset = self.position - aligned
            length = ((offset + count + 4095) // 4096) * 4096
            self.handle.seek(aligned)
            self.window_start, self.window = aligned, self.handle.read(length)
            # FileIO can legally return a short non-EOF read. Refill only the
            # bytes needed by this request, retaining cancellation/deadline checks.
            needed = offset + count
            while len(self.window) < needed:
                self.check()
                more = self.handle.read(needed - len(self.window))
                if not more:
                    break
                self.window += more
            value = self.window[offset:offset + count]
        else:
            self.handle.seek(self.position)
            value = self.handle.read(count)
        if len(value) != count:
            raise _Unsupported('truncated element')
        self.position += count
        return value

    def vint(self, *, identifier: bool = False) -> int:
        first = self.read(1)[0]
        width = 9 - first.bit_length() if first else 0
        if not width or (identifier and width > 4):
            raise _Unsupported('invalid vint')
        value = int.from_bytes(bytes([first]) + self.read(width - 1), 'big')
        if not identifier:
            value &= (1 << (7 * width)) - 1
            if value == (1 << (7 * width)) - 1:
                raise _UnknownSize('unknown size')
        return value

    def elements(self, start: int, end: int) -> Iterator[_Element]:
        position = start
        while position < end:
            self.nodes += 1
            if self.budget is not None:
                self.budget.node()
            if self.nodes > MAX_NODES:
                raise _Unsupported('element limit')
            self.check()
            self.seek(position)
            tag, size = self.vint(identifier=True), self.vint()
            content = self.tell()
            if size > end - content:
                raise _Unsupported('element exceeds parent')
            position = content + size
            yield _Element(tag, content, position)

    def value(self, element: _Element, maximum: int = 1024 * 1024) -> bytes:
        length = element.end - element.start
        if length > maximum:
            raise _Unsupported('oversized field')
        self.seek(element.start)
        return self.read(length)

    def uint(self, element: _Element) -> int:
        value = self.value(element, 8)
        if not value:
            raise _Unsupported('empty integer')
        return int.from_bytes(value, 'big')


MATROSKA_CONTAINER_SUFFIXES = frozenset({".mkv", ".webm", ".mka", ".mks"})
ISO_BMFF_CONTAINER_SUFFIXES = frozenset({".mp4", ".m4v", ".mov"})
CONTAINER_TRUNCATION_SUFFIXES = MATROSKA_CONTAINER_SUFFIXES | ISO_BMFF_CONTAINER_SUFFIXES
_ISO_BMFF_TOP_BOXES = frozenset({
    b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pdin", b"meta", b"styp", b"moof", b"uuid", b"junk",
})
_MAX_ISO_BMFF_BOXES = 64


def may_have_unwritten_data(info: os.stat_result) -> bool:
    # Allocation is only a cheap filter. Compression and block accounting
    # alone cannot establish that data is missing.
    blocks = getattr(info, "st_blocks", None)
    return blocks is not None and blocks * 512 < info.st_size and hasattr(os, "SEEK_HOLE")


def _next_hole(handle: BinaryIO, start: int = 0) -> int | None:
    """Ask the filesystem for a real unwritten extent, preserving the cursor."""
    try:
        info = os.fstat(handle.fileno())
        if not may_have_unwritten_data(info) or start >= info.st_size:
            return None
        position = handle.tell()
        try:
            offset = handle.seek(start, os.SEEK_HOLE)
        finally:
            handle.seek(position)
    except (OSError, ValueError):
        # Some network mounts support ordinary seeks but not extent queries.
        return None
    return offset if start <= offset < info.st_size else None


def matroska_segment_is_truncated(handle: BinaryIO) -> bool:
    """Check a finite Matroska/WebM segment against the size of the open file.

    Only sparse files need bounded segment inspection. Skip payload bytes
    and leave unrecognized layouts to the normal decoder.
    """
    hole = _next_hole(handle)
    if hole == 0:
        return True
    reader = _Reader(handle, float('inf'), None)
    try:
        if reader.vint(identifier=True) != 0x1A45DFA3:
            return False
        header_size = reader.vint()
        header_start = reader.tell()
        if header_size > 4096:
            return False
        header_end = header_start + header_size
        doctypes = [reader.value(field, 32) for field in reader.elements(header_start, header_end)
                    if field.tag == 0x4282]
        if len(doctypes) != 1 or doctypes[0] not in {b'matroska', b'webm'}:
            return False
        reader.seek(header_end)
        if reader.vint(identifier=True) != 0x18538067:
            return False
        segment_size = reader.vint()
        end = reader.tell() + segment_size
    except _Unsupported:
        return hole is not None
    if end > os.fstat(handle.fileno()).st_size:
        return True
    if hole is None:
        return False
    # EBML Void reserves unused bytes. Holes beyond a finite segment alone
    # do not prove damage, but a stale segment length can also hide broken
    # cluster boundaries. Inspect at most 256 top-level headers, never frames.
    try:
        for element in islice(reader.elements(reader.tell(), end), 256):
            if hole >= element.end:
                continue
            if hole < element.start or element.tag != 0xEC:
                return True
            next_hole = _next_hole(handle, element.end)
            if next_hole is None:
                return False
            hole = next_hole
    except _UnknownSize:
        return hole < end
    except _Unsupported:
        return True
    return hole < end


def mp4_container_is_truncated(handle: BinaryIO) -> bool:
    """Check top-level ISO BMFF (MP4/M4V/MOV) boxes for truncated mdat/moov.

    Performs at most ``_MAX_ISO_BMFF_BOXES`` bounded seeks/reads. Leaves
    non-ISO-BMFF files and test stubs untouched (returns ``False``).
    """
    file_size = os.fstat(handle.fileno()).st_size
    if file_size < 12:
        return False
    hole = _next_hole(handle)
    if hole == 0:
        return True
    pos = 0
    saw_ftyp = False
    saw_moov = False
    for index in range(_MAX_ISO_BMFF_BOXES):
        if pos >= file_size:
            break
        handle.seek(pos)
        header = handle.read(16)
        if len(header) < 8:
            return saw_ftyp
        size = int.from_bytes(header[:4], "big")
        box_type = header[4:8]
        if index == 0 and box_type not in _ISO_BMFF_TOP_BOXES:
            return False
        if box_type == b"ftyp":
            saw_ftyp = True
        elif box_type == b"moov":
            saw_moov = True
        if size == 1:
            if len(header) < 16:
                return saw_ftyp
            size = int.from_bytes(header[8:16], "big")
            if size < 16:
                return False
        elif size == 0:
            size = file_size - pos
        elif size < 8:
            return False
        if pos + size > file_size:
            return True
        if hole is not None and hole < pos + size:
            if box_type not in {b"free", b"skip", b"wide", b"junk"} or hole < pos + 8:
                return True
            hole = _next_hole(handle, pos + size)
        pos += size
    return saw_ftyp and not saw_moov and pos == file_size


def media_container_is_truncated(handle: BinaryIO, suffix: str) -> bool:
    """Check whether an open Matroska/WebM or MP4/M4V/MOV file is truncated."""
    ext = suffix.lower()
    if ext in MATROSKA_CONTAINER_SUFFIXES:
        return matroska_segment_is_truncated(handle)
    if ext in ISO_BMFF_CONTAINER_SUFFIXES:
        return mp4_container_is_truncated(handle)
    return False


def path_container_is_truncated(path: Path, *, require_hole: bool = False) -> bool:
    """Check the container header and allocation map without decoding video."""
    suffix = path.suffix.lower()
    if suffix not in CONTAINER_TRUNCATION_SUFFIXES:
        return False
    try:
        with open(path, "rb", buffering=0) as handle:
            if require_hole and _next_hole(handle) is None:
                return False
            return media_container_is_truncated(handle, suffix)
    except OSError:
        return False


@dataclass
class _Track:
    number: int
    codec: bytes
    header: bytes


def _tracks(reader: _Reader, parent: _Element, index: int, format: str) -> _Track:
    tracks: list[_Track] = []
    seen: set[int] = set()
    for entry in reader.elements(parent.start, parent.end):
        if entry.tag != 0xAE:
            continue
        number, kind, codec, header = 0, 0, b'', b''
        unsupported = False
        for field in reader.elements(entry.start, entry.end):
            if field.tag == 0xD7:
                number = reader.uint(field)
            elif field.tag == 0x83:
                kind = reader.uint(field)
            elif field.tag == 0x86:
                codec = reader.value(field, 128)
            elif field.tag == 0x63A2:
                if len(tracks) == index:
                    header = reader.value(field)
            elif field.tag in {0x6D80, 0x23314F, 0x537F, 0x56AA, 0x56BB}:
                # Encodings, nondefault track timing, offset, codec delay/preroll.
                unsupported = True
        # FFprobe assigns streams in TrackEntry order for these common types.
        # Other types may be skipped by its demuxer, so do not guess their indexes.
        if (number <= 0 or number in seen or kind not in {1, 2, 17} or len(tracks) >= 128
                or not codec.startswith({1: b'V_', 2: b'A_', 17: b'S_'}.get(kind, b'!'))):
            raise _Unsupported('ambiguous track mapping')
        seen.add(number)
        tracks.append(_Track(number, codec, header))
        if len(tracks) - 1 == index and (unsupported or kind != 17):
            raise _Unsupported('unsupported selected track')
    if not 0 <= index < len(tracks):
        raise _Unsupported('missing selected track')
    selected = tracks[index]
    if selected.codec != {'srt': b'S_TEXT/UTF8', 'ass': b'S_TEXT/ASS'}[format]:
        raise _Unsupported('codec mismatch')
    return selected


def _block(reader: _Reader, field: _Element, track: int) -> tuple[int, bytes] | None:
    reader.seek(field.start)
    number = reader.vint()
    if number != track:
        return None
    if field.end - reader.tell() < 3:
        raise _Unsupported('short block')
    timestamp = int.from_bytes(reader.read(2), 'big', signed=True)
    flags = reader.read(1)[0]
    if flags & 0x0F:
        raise _Unsupported('laced or invisible subtitle')
    remaining = field.end - reader.tell()
    if remaining > MAX_TEXT:
        raise _Unsupported('oversized subtitle block')
    if reader.budget is not None:
        # Reserve before reading; concurrent large packets must not multiply
        # the full-track memory ceiling while waiting to merge their results.
        reader.budget.subtitle(remaining)
    return timestamp, reader.read(remaining)


def _cluster(reader: _Reader, parent: _Element, track: int) -> list[tuple[int, int, bytes]]:
    timestamp: int | None = None
    blocks: list[tuple[int, int, bytes]] = []
    text_bytes = 0
    for child in reader.elements(parent.start, parent.end):
        if child.tag == 0xE7:
            if timestamp is not None:
                raise _Unsupported('repeated cluster timestamp')
            timestamp = reader.uint(child)
        elif child.tag == 0xA3:
            if _block(reader, child, track) is not None:
                raise _Unsupported('subtitle without explicit duration')
        elif child.tag == 0xA0:
            block, duration, unusual = None, None, False
            block_count = 0
            for field in reader.elements(child.start, child.end):
                if field.tag == 0xA1:
                    block_count += 1
                    if block_count > 1:
                        raise _Unsupported('multiple blocks')
                    block = _block(reader, field, track)
                elif field.tag == 0x9B:
                    duration = reader.uint(field)
                elif field.tag not in {0xBF, 0xEC}:
                    unusual = True
            if block is not None:
                if duration is None or unusual:
                    raise _Unsupported('unsupported subtitle group')
                blocks.append((block[0], duration, block[1]))
                text_bytes += len(block[1])
                if text_bytes > MAX_TEXT or len(blocks) > MAX_CUES:
                    raise _Unsupported('cluster subtitle limit')
        elif child.tag not in {0xBF, 0xEC, 0x5854, 0xA7, 0xAB}:
            raise _Unsupported('unsupported cluster child')
    if timestamp is None:
        raise _Unsupported('missing cluster timestamp')
    return [(timestamp + relative, duration, text) for relative, duration, text in blocks]


def _serial_clusters(owner: _Reader, clusters: Iterator[_Element], track: int) -> list[tuple[int, int, bytes]]:
    blocks: list[tuple[int, int, bytes]] = []
    size = 0
    for child in clusters:
        fresh = _cluster(owner, child, track)
        size += sum(len(raw) for _, _, raw in fresh)
        if size > MAX_TEXT or len(blocks) + len(fresh) > MAX_CUES:
            raise _Unsupported('subtitle limit')
        blocks.extend(fresh)
    return blocks


@contextmanager
def _open_matroska_input(path: Path, version: FileVersion | None) -> Iterator[BinaryIO]:
    if version is None:
        with path.open('rb', buffering=0) as handle:
            yield handle
        return
    with open_media_input(path, version) as descriptor, os.fdopen(descriptor, 'rb', buffering=0, closefd=False) as handle:
        yield handle


def _parallel_clusters(path: Path, identity: FileVersion, owner: _Reader,
                       clusters: Iterator[_Element], track: int, *, version: FileVersion | None = None) -> list[tuple[int, int, bytes]]:
    """Pipeline bounded discovery and demux; retain the flight until all fds close."""
    prefix = list(islice(clusters, 8))
    clusters = chain(prefix, clusters)
    if len(prefix) < 8:
        return _serial_clusters(owner, clusters, track)
    slots = 0
    # The owner now performs discovery I/O alongside workers. Three extras
    # preserve the existing per-file ceiling of four simultaneous readers.
    while slots < 3 and _READ_SLOTS.acquire(blocking=False):
        slots += 1
    if slots < 2:
        for _ in range(slots):
            _READ_SLOTS.release()
        return _serial_clusters(owner, clusters, track)
    lock, stop, done = threading.Lock(), threading.Event(), threading.Event()
    changed = threading.Condition(lock)
    jobs: deque[tuple[int, _Element]] = deque()
    results: list[list[tuple[int, int, bytes]] | None] = []
    errors: list[BaseException] = []
    budget = _Budget(owner.nodes)
    previous_budget = owner.budget
    owner.budget = budget
    finished = 0
    discovered = False

    def checkpoint() -> None:
        if stop.is_set():
            raise _ReadStopped()

    def worker() -> None:
        nonlocal finished
        try:
            with _open_matroska_input(path, version) as handle:
                opened = os.fstat(handle.fileno())
                if media_file_version(opened) != identity:
                    raise MediaInputChanged('subtitle source changed during extraction')
                reader = _Reader(handle, owner.deadline, checkpoint)
                reader.budget = budget
                while not stop.is_set():
                    with changed:
                        while not jobs and not discovered and not stop.is_set():
                            changed.wait(.025)
                        if stop.is_set() or (not jobs and discovered):
                            break
                        job = jobs.popleft()
                        changed.notify_all()
                    if stop.is_set():
                        break
                    index, cluster = job
                    results[index] = _cluster(reader, cluster, track)
        except _ReadStopped:
            pass
        except BaseException as error:
            with lock:
                if not errors:
                    errors.append(error)
            stop.set()
        finally:
            _READ_SLOTS.release()
            with lock:
                finished += 1
                if finished == slots:
                    done.set()

    threads: list[threading.Thread] = []
    owner_failure: BaseException | None = None
    try:
        owner.check()
        for _ in range(slots):
            thread = threading.Thread(target=worker, name='mkv-subtitle-read', daemon=True)
            thread.start()
            threads.append(thread)
        # The original caller owns generator advancement/checkpoints. Workers
        # never execute caller-context cancellation or metadata validation.
        for index, cluster in enumerate(clusters):
            owner.check()
            with changed:
                while len(jobs) >= 8 and not stop.is_set():
                    changed.wait(.025)
                    owner.check()
                if stop.is_set():
                    break
                results.append(None)
                jobs.append((index, cluster))
                changed.notify_all()
        with changed:
            discovered = True
            changed.notify_all()
        while not done.wait(.025):
            # The caller's checkpoint stays on its original context/thread.
            owner.check()
        owner.check()
        if errors:
            raise errors[0]
        return [block for result in results if result is not None for block in result]
    except BaseException as error:
        owner_failure = error
        raise
    finally:
        stop.set()
        with changed:
            changed.notify_all()
        # An unkillable I/O retains both its slot and the storage flight. The
        # outer guard can time out callers without admitting a duplicate owner.
        for thread in threads:
            thread.join()
        for _ in range(slots - len(threads)):
            _READ_SLOTS.release()
        owner.budget = previous_budget
        # A malformed discovery tail must not turn a concurrent storage error
        # into permission to run FFmpeg. Cancellation/deadline on the owner
        # remain authoritative; choose worker failures only over format fallback.
        if (isinstance(owner_failure, (_Unsupported, UnicodeError)) and errors
                and not isinstance(errors[0], (_Unsupported, UnicodeError))):
            raise errors[0]


def _time(milliseconds: int, *, ass: bool) -> str:
    if milliseconds < 0:
        raise _Unsupported('negative subtitle time')
    seconds, remainder = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return (f'{hours}:{minutes:02}:{seconds:02}.{remainder // 10:02}' if ass
            else f'{hours:02}:{minutes:02}:{seconds:02},{remainder:03}')


def _render(track: _Track, blocks: list[tuple[int, int, bytes]], format: str) -> bytes:
    output: list[str] = []
    if format == 'ass':
        header = track.header.decode('utf-8-sig')
        if '[Script Info]' not in header or '[V4+ Styles]' not in header:
            raise _Unsupported('unsupported ASS header')
        header = header.split('[Events]', 1)[0].rstrip()
        output.append(header + '\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n')
        # ASS packets retain original ReadOrder, independently of mux timestamp order.
        ordered = []
        for start, duration, raw in blocks:
            parts = raw.decode('utf-8').split(',', 8)
            if (len(parts) != 9 or any(not p.isascii() or not p.isdecimal() or len(p) > 9
                                     for p in parts[:2])):
                raise _Unsupported('invalid ASS packet')
            ordered.append((int(parts[0]), start, duration, parts[1:]))
        for _, start, duration, parts in sorted(ordered, key=lambda b: b[0]):
            # FFmpeg's ASS muxer rescales packet PTS and duration independently
            # to centiseconds, rounding halves upwards before adding the end.
            rounded_start = ((start + 5) // 10) * 10
            rounded_end = rounded_start + ((duration + 5) // 10) * 10
            output.append(f'Dialogue: {parts[0]},{_time(rounded_start, ass=True)},{_time(rounded_end, ass=True)},' + ','.join(parts[1:]) + '\n')
    else:
        for number, (start, duration, raw) in enumerate(blocks, 1):
            output.append(f'{number}\n{_time(start, ass=False)} --> {_time(start + duration, ass=False)}\n{raw.decode("utf-8")}\n\n')
    value = ''.join(output).encode('utf-8')
    if len(value) > MAX_TEXT:
        raise _Unsupported('oversized rendered subtitle')
    return value


def extract_matroska_text(path: Path, *, index: int, format: str, deadline: float,
                          checkpoint: Callable[[], None] | None = None, version: FileVersion | None = None) -> bytes | None:
    """Return the entire selected track or None for the established FFmpeg fallback.

    Must run inside the caller's existing storage flight. Cancellation, I/O errors
    and deadline expiry propagate; unsupported structures never return partial text.
    """
    if path.suffix.lower() != '.mkv' or format not in {'srt', 'ass'}:
        return None
    try:
        with _open_matroska_input(path, version) as handle:
            reader = _Reader(handle, deadline, checkpoint)
            info = os.fstat(handle.fileno())
            identity = media_file_version(info)
            end = info.st_size
            try:
                roots = []
                for root in reader.elements(0, end):
                    roots.append(root)
                    if len(roots) > 2:
                        raise _Unsupported('multiple segments')
                if [e.tag for e in roots] != [0x1A45DFA3, 0x18538067]:
                    raise _Unsupported('not a finite Matroska segment')
                header, segment = roots
                doctype = [reader.value(e, 32) for e in reader.elements(header.start, header.end) if e.tag == 0x4282]
                if doctype != [b'matroska']:
                    raise _Unsupported('wrong doctype')
                children = []
                found = set()
                remaining = reader.elements(segment.start, segment.end)
                for child in remaining:
                    if child.tag in {0x1549A966, 0x1654AE6B, 0x1F43B675}:
                        children.append(child)
                        found.add(child.tag)
                    if len(children) > 100_000:
                        raise _Unsupported('cluster limit')
                    if {0x1F43B675, 0x1549A966, 0x1654AE6B} <= found:
                        break
                infos = [e for e in children if e.tag == 0x1549A966]
                tracks = [e for e in children if e.tag == 0x1654AE6B]
                if len(infos) != 1 or len(tracks) != 1:
                    raise _Unsupported('missing or repeated metadata')
                scales = [reader.uint(e) for e in reader.elements(infos[0].start, infos[0].end) if e.tag == 0x2AD7B1]
                if scales and scales != [1_000_000]:
                    raise _Unsupported('non-millisecond scale')
                selected = _tracks(reader, tracks[0], index, format)
                def clusters() -> Iterator[_Element]:
                    count = len(children)
                    yield from (e for e in children if e.tag == 0x1F43B675)
                    for child in remaining:
                        # Even after useful text is found, inspect every top-level
                        # element. A late duplicate or malformed tail rejects all
                        # results; no incomplete Cues index is trusted.
                        if child.tag in {0x1549A966, 0x1654AE6B}:
                            raise _Unsupported('repeated metadata')
                        if child.tag == 0x1F43B675:
                            count += 1
                            if count > 100_000:
                                raise _Unsupported('cluster limit')
                            yield child
                blocks = _parallel_clusters(path, identity, reader, clusters(), selected.number, version=version)
                reader.check()
                value = _render(selected, blocks, format) if blocks else None
                reader.check()
                return value
            finally:
                if version is None and any(media_file_version(value) != identity
                                           for value in (os.fstat(handle.fileno()), path.stat())):
                    raise MediaInputChanged('subtitle source changed during extraction')
    except (_Unsupported, UnicodeError):
        return None
