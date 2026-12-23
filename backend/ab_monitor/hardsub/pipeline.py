"""Sample video, associate observations across frames, then render translated tracks."""
from __future__ import annotations

import hashlib
from collections import deque
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

import numpy as np

from .config import HardsubConfig
from .errors import HardsubError
from .frame_packets import FrameStamp
from .frames import FrameReader, FrameWriter
from .inpaint import EraseMask, TextAppearance, inspect_region, prepare_erase_mask
from .ocr import OcrEngine, TextBox
from .ocr_quality import normalize_text, readable_ocr_text
from .render import TextLayout, TextRenderer
from .spans import TextSpan, build_text_spans, filter_eligible_boxes
from .tracking import (
    MIN_DENSE_ROWS,
    Observation,
    TextTrack,
    TrackBuilder,
    mark_protected_subtitles,
    merge_subtitle_lines,
    subtitle_band,
)

_KEYFRAME_INTERVAL = 4
_MAX_RECOGNITION_CACHE = 8192
_LOOKAHEAD_FRAMES = 4
_MAX_REFERENCE_AGE = 8


@dataclass(slots=True)
class PipelineStats:
    scanned_frames: int = 0
    total_frames: int = 0
    detection_frames: int = 0
    text_frames: int = 0
    recognized: int = 0
    cache_hits: int = 0
    replaced_tracks: int = 0
    translated_tracks: int = 0


def crop_cache_key(image: np.ndarray, box: TextBox) -> str:
    """Exact hash of quantized crop pixels, scoped to a video and OCR session."""
    import cv2

    height, width = image.shape[:2]
    points = box.points
    x0 = max(0, int(points[:, 0].min()) - 2)
    x1 = min(width, int(points[:, 0].max()) + 3)
    y0 = max(0, int(points[:, 1].min()) - 2)
    y1 = min(height, int(points[:, 1].max()) + 3)
    if x1 <= x0 or y1 <= y0:
        return ""
    small = cv2.resize(image[y0:y1, x0:x1], (48, 16), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.uint8, copy=False)
    return hashlib.sha256((gray >> 3).tobytes()).hexdigest()[:24]


def _shot_thumbnail(image: np.ndarray) -> np.ndarray:
    import cv2

    return cv2.resize(image, (32, 18), interpolation=cv2.INTER_AREA).astype(np.float32)


@dataclass(slots=True)
class _RenderFrame:
    index: int
    pixels: np.ndarray
    stamp: FrameStamp | None
    shot: int


def _preview_frames(reader: FrameReader) -> Iterator[tuple[_RenderFrame, tuple[_RenderFrame, ...]]]:
    queued: deque[_RenderFrame] = deque()
    previous: np.ndarray | None = None
    shot = 0
    for index, frame in enumerate(reader.frames()):
        thumb = _shot_thumbnail(frame)
        if previous is not None and np.mean(np.abs(thumb - previous)) > 38:
            shot += 1
        previous = thumb
        queued.append(_RenderFrame(index, frame, reader.current_stamp, shot))
        if len(queued) > _LOOKAHEAD_FRAMES:
            yield queued.popleft(), tuple(queued)
    while queued:
        yield queued.popleft(), tuple(queued)


class HardsubPipeline:
    def __init__(self, config: HardsubConfig, det_engine: OcrEngine,
                 rec_engine: OcrEngine, renderer: TextRenderer, *,
                 checkpoint: Callable[[], None]) -> None:
        self._config = config
        self._det = det_engine
        self._rec = rec_engine
        self._renderer = renderer
        self._checkpoint = checkpoint
        self._recognitions: dict[str, tuple[str, float]] = {}
        self._unreadable_frames: set[int] = set()
        self.stats = PipelineStats()

    def _boxes(self, frame: np.ndarray, *, text_score: float) -> list[TextBox]:
        height = frame.shape[0]
        return filter_eligible_boxes(
            self._det.detect(frame), text_score=text_score,
            min_box_height=self._config.min_box_height * height / 1080,
            image_height=height,
        )

    def scan_pass(self, reader: FrameReader, *, stride: int) -> list[TextSpan]:
        """Find candidate intervals in the sparse frames emitted by FFmpeg."""
        hit_frames: list[int] = []
        final_index = -1
        for frame in reader.frames():
            final_index = reader.current_index
            self.stats.scanned_frames += 1
            if self._boxes(frame, text_score=self._config.text_score):
                hit_frames.append(final_index)
        if final_index < 0:
            # 无任何解码帧(空流): 不再以 max(0, -1+stride) 造假区间。
            return []
        # The last emitted sample may precede EOF by up to one sample interval.
        spans = build_text_spans(hit_frames, total_frames=max(0, final_index + stride), stride=stride)
        return spans

    def _recognize(self, frame: np.ndarray, box: TextBox) -> Observation | None:
        key = crop_cache_key(frame, box)
        cached = self._recognitions.get(key) if key else None
        if cached is None:
            text, score = self._rec.recognize(frame, box)
            text = readable_ocr_text(text) if self._config.text_score <= score <= 1.0 else ""
            self.stats.recognized += 1
            if key and len(self._recognitions) < _MAX_RECOGNITION_CACHE:
                self._recognitions[key] = text, score
        else:
            text, score = cached
            self.stats.cache_hits += 1
        return Observation(box, text, score) if text else None

    def _detect(self, index: int, image: np.ndarray) -> tuple[list[Observation], list[TextBox]]:
        self.stats.detection_frames += 1
        entries: list[Observation] = []
        unreadable: list[TextBox] = []
        for box in self._boxes(image, text_score=0.0):
            entry = self._recognize(image, box) if box.score >= self._config.text_score else None
            if entry is None:
                unreadable.append(box)
            else:
                entries.append(entry)
        if unreadable:
            self._unreadable_frames.add(index)
        height = image.shape[0]
        eligible = mark_protected_subtitles(entries, image_height=height, language=self._config.detect_language)
        return merge_subtitle_lines(eligible, image_height=height), unreadable

    def analyze_pass(self, reader: FrameReader, spans: list[TextSpan], *,
                     on_progress: Callable[[int], None]) -> list[TextTrack]:
        """Run full detection on keys and refine the frames around text transitions."""
        self._unreadable_frames.clear()
        builder = TrackBuilder(image_height=reader.meta.height, image_width=reader.meta.width, fps=reader.meta.fps,
                               suppress_short_subtitles=True)
        previous: np.ndarray | None = None
        previous_subtitles: tuple[str, ...] = ()
        previous_has_text = False
        previous_dense = False
        waiting: list[tuple[int, np.ndarray]] = []
        cursor = 0
        last_detection = -_KEYFRAME_INTERVAL

        def refine() -> None:
            for frame_index, pending_frame in waiting:
                self._checkpoint()
                found, unreadable = self._detect(frame_index, pending_frame)
                builder.push(frame_index, found, unreadable=unreadable)
            waiting.clear()

        for index, frame in enumerate(reader.frames()):
            self.stats.total_frames = index + 1
            on_progress(index)
            thumb = _shot_thumbnail(frame)
            cut = previous is not None and np.mean(np.abs(thumb - previous)) > 38
            previous = thumb
            while cursor < len(spans) and index >= spans[cursor].end_frame:
                cursor += 1
            in_span = cursor < len(spans) and spans[cursor].contains(index)
            interval = _KEYFRAME_INTERVAL if in_span else min(self._config.scan_stride, 8)
            if not cut and index - last_detection < interval:
                waiting.append((index, frame))
                continue
            found, unreadable = self._detect(index, frame)
            subtitles = tuple(sorted(normalize_text(entry.text) for entry in found
                                     if not entry.protected and subtitle_band(entry.box, reader.meta.height)))
            # A short sign can appear and disappear between two blank keys.
            # Motion or OCR jitter in a dense prop must not trigger full-frame
            # OCR for every intervening frame.
            has_text = any(not entry.protected for entry in found)
            dense = sum(not subtitle_band(entry.box, reader.meta.height) for entry in found) >= MIN_DENSE_ROWS
            changed_subtitles = subtitles != previous_subtitles and not (dense or previous_dense)
            if cut or changed_subtitles or (has_text != previous_has_text and not (dense or previous_dense)) or (in_span and not found):
                refine()
            waiting.clear()
            builder.push(index, found, cut=bool(cut), unreadable=unreadable)
            previous_subtitles = subtitles
            previous_has_text = has_text
            previous_dense = dense
            last_detection = index
        if previous_has_text:
            refine()
        return builder.finish()

    def render_pass(self, reader: FrameReader, writer: FrameWriter, tracks: list[TextTrack],
                    translations: Mapping[str, str], *,
                    shorten: Callable[[TextTrack, str], str],
                    on_progress: Callable[[int], None]) -> None:
        """Render a stable layout; only commit a frame edit after erase and draw succeed."""
        ordered = [(track, translations[track.translation_key])
                   for track in tracks if translations.get(track.translation_key)]
        self.stats.translated_tracks = len(ordered)
        layouts: dict[int, tuple[TextAppearance, TextLayout]] = {}
        active: list[int] = []
        stable_masks: dict[int, EraseMask] = {}
        rejected_masks: set[int] = set()
        short_cache: dict[tuple[str, int, int], str] = {}
        attempted_shortening: set[int] = set()
        cursor = 0
        replaced: set[int] = set()
        previous_clean: _RenderFrame | None = None
        occupied = np.zeros(self.stats.total_frames, dtype=np.bool_)
        for track in tracks:
            start, end = next(iter(track.boxes)), next(reversed(track.boxes))
            occupied[start:end + 1] = True
        for index in self._unreadable_frames:
            occupied[index] = True
        frame_count = 0
        for current, upcoming in _preview_frames(reader):
            index, frame = current.index, current.pixels
            frame_count = index + 1
            if index >= len(occupied):
                raise HardsubError("渲染读到分析轮之外的视频帧，已停止发布", kind="encode")
            on_progress(index)
            clean = next((candidate for candidate in upcoming
                          if candidate.shot == current.shot and candidate.index < len(occupied)
                          and not occupied[candidate.index]), None)
            if (previous_clean is not None and previous_clean.shot == current.shot
                    and index - previous_clean.index <= _MAX_REFERENCE_AGE
                    and (clean is None or index - previous_clean.index < clean.index - index)):
                clean = previous_clean
            expired = [position for position in active if index > next(reversed(ordered[position][0].boxes))]
            for position in expired:
                layouts.pop(position, None)
                stable_masks.pop(position, None)
            active = [position for position in active if position not in expired]
            while cursor < len(ordered) and next(iter(ordered[cursor][0].boxes)) <= index:
                active.append(cursor)
                cursor += 1
            changed = False
            for position in active:
                self._checkpoint()
                track, text = ordered[position]
                box = track.boxes.get(index)
                if box is None or position in rejected_masks:
                    continue
                if position not in layouts:
                    appearance = inspect_region(frame, box)
                    if appearance is None:
                        continue
                    layout = self._renderer.prepare(text, track.reference_box, appearance=appearance,
                                                    vertical=track.vertical)
                    if layout is None and position not in attempted_shortening:
                        attempted_shortening.add(position)
                        size = (track.translation_key, round(track.reference_box.width / 16),
                                round(track.reference_box.height / 8))
                        if size not in short_cache and len(short_cache) < 24:
                            short_cache[size] = shorten(track, text)
                        shorter = short_cache.get(size, "")
                        if shorter:
                            ordered[position] = track, shorter
                            layout = self._renderer.prepare(shorter, track.reference_box, appearance=appearance,
                                                            vertical=track.vertical)
                    if layout is None:
                        continue
                    layouts[position] = appearance, layout
                appearance, layout = layouts[position]
                if track.stationary and position not in stable_masks:
                    stable_mask = prepare_erase_mask(frame, box, appearance)
                    if stable_mask is not None:
                        # Match the footprint through the available lead-in.
                        # Inconsistent onset gets no replacement.
                        if any(not stable_mask.supported_by(item.pixels, appearance)
                               for item in upcoming if item.index in track.boxes):
                            rejected_masks.add(position)
                            continue
                        stable_masks[position] = stable_mask
                if self._renderer.replace(frame, box, track.layout_box(index), appearance, layout,
                                          clean_reference=clean.pixels if clean is not None else None,
                                          stable_mask=stable_masks.get(position)):
                    changed = True
                    replaced.add(position)
                elif position in stable_masks:
                    # Do not oscillate between an original and translated
                    # line after a stationary footprint loses verification.
                    rejected_masks.add(position)
            if changed:
                self.stats.text_frames += 1
            elif not occupied[index]:
                previous_clean = current
            writer.write(frame, stamp=current.stamp)
        if self.stats.total_frames and frame_count != self.stats.total_frames:
            raise HardsubError("两轮读取的视频帧数不一致，已停止发布", kind="encode")
        self.stats.replaced_tracks = len(replaced)
