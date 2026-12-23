"""Associate repeated text observations with a stable layout inside one shot."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher

from ._lazy_numpy import lazy_numpy
from .ocr import TextBox
from .ocr_quality import STRONG_READ_SCORE, normalize_text

np = lazy_numpy()

_MAX_GAP = 8
MIN_DENSE_ROWS = 6


@dataclass(slots=True)
class Observation:
    box: TextBox
    text: str
    score: float
    dense: bool = False
    protected: bool = False


def subtitle_band(box: TextBox, height: int) -> int:
    y = box.center[1] / max(1, height)
    if box.width < 2 * box.height or abs(box.points[1, 1] - box.points[0, 1]) > max(3, box.height * 0.14):
        return 0
    return 1 if y >= 0.76 else -1 if y <= 0.16 else 0


def _has_kana(text: str) -> bool:
    return any("\u3041" <= char <= "\u30fa" for char in normalize_text(text))


def _has_han(text: str) -> bool:
    return sum("\u3400" <= char <= "\u9fff" for char in text) >= 3


def mark_protected_subtitles(observations: list[Observation], *, image_height: int,
                              language: str) -> list[Observation]:
    """Keep a Chinese dialogue row and its adjacent Japanese mate untouched."""
    if language not in {"japan", "ja", "jpn", "jp"}:
        return observations
    protected: set[int] = set()
    # 底部对白带整体保护: 熟肉双语/单语字幕行都在这里, 逐帧配对在 OCR 读法
    # 抖动(假名被读丢)与背景几何污染下必然漏配(生产三轮实证: 逐帧配对→轨级
    # 假名配对→轨级并存配对全部漏)。字幕带是字幕的家, 一律保留源画面;
    # 生肉对白的翻译交给 AI 字幕(ASR 软字幕), 不走画面替换。
    for index, line in enumerate(observations):
        if subtitle_band(line.box, image_height) == 1:
            protected.add(index)
    for index, line in enumerate(observations):
        band = subtitle_band(line.box, image_height)
        if not band or not _has_han(line.text) or _has_kana(line.text):
            continue
        # A kanji-only Japanese sign has the same script. Require a nearby
        # second line with kana before treating either as an existing pair.
        for other_index, other in enumerate(observations):
            if other_index == index or not _has_kana(other.text) or subtitle_band(other.box, image_height) != band:
                continue
            smaller_height = min(other.box.height, line.box.height)
            larger_height = max(other.box.height, line.box.height)
            x0 = max(line.box.points[:, 0].min(), other.box.points[:, 0].min())
            x1 = min(line.box.points[:, 0].max(), other.box.points[:, 0].max())
            dy = abs(line.box.center[1] - other.box.center[1])
            if (0.65 * larger_height <= dy <= 1.85 * larger_height
                    and smaller_height >= 0.48 * larger_height
                    and x1 - x0 >= 0.65 * min(line.box.width, other.box.width)):
                protected.update((index, other_index))
    dense = sum(not subtitle_band(line.box, image_height) for line in observations) >= MIN_DENSE_ROWS
    # A localized dense panel may contain Han-only UI entries already in
    # Chinese. Require evidence of the localized panel, not Han alone.
    if dense and len(protected) >= 2:
        protected.update(index for index, line in enumerate(observations)
                         if not subtitle_band(line.box, image_height)
                         and _has_han(line.text) and not _has_kana(line.text))
    return [replace(line, protected=True) if index in protected else line
            for index, line in enumerate(observations)]


def merge_subtitle_lines(observations: list[Observation], *, image_height: int) -> list[Observation]:
    """Group the consecutive rows of a screen-aligned top or bottom subtitle."""
    ordered = sorted(observations, key=lambda entry: (entry.box.center[1], entry.box.center[0]))
    merged: list[Observation] = []
    while ordered:
        first = ordered.pop(0)
        upper = first.box.points.max(axis=0)
        lower = first.box.points.min(axis=0)
        bottom = first.box.center[1] > image_height * 0.60
        top = first.box.center[1] < image_height * 0.23
        match = None
        if not first.protected and first.box.width >= 2 * first.box.height and (bottom or top) and abs(first.box.points[1, 1] - first.box.points[0, 1]) <= 2:
            for index, second in enumerate(ordered):
                other = second.box
                gap = other.points[:, 1].min() - upper[1]
                aligned = (abs(first.box.center[0] - other.center[0]) <= first.box.height
                           or abs(lower[0] - other.points[:, 0].min()) <= first.box.height * 0.4)
                if (not second.protected and aligned and -2 <= gap <= first.box.height * 0.55
                        and 0.7 <= other.height / max(1, first.box.height) <= 1.4
                        and other.width >= 2 * other.height
                        and abs(other.points[1, 1] - other.points[0, 1]) <= 2):
                    match = index
                    break
        if match is None:
            merged.append(first)
            continue
        second = ordered.pop(match)
        min_x, min_y = np.minimum(lower, second.box.points.min(axis=0))
        max_x, max_y = np.maximum(upper, second.box.points.max(axis=0))
        points = np.array([[min_x, min_y], [max_x, min_y], [max_x, max_y], [min_x, max_y]])
        merged.append(Observation(TextBox(points, min(first.box.score, second.box.score)),
                                  first.text + "\n" + second.text, min(first.score, second.score)))
    return merged


@dataclass(slots=True)
class TextTrack:
    boxes: dict[int, TextBox]
    text: str
    shot: int
    stationary: bool
    reference_box: TextBox
    kind: str

    def layout_box(self, index: int) -> TextBox:
        if self.stationary:
            return self.reference_box
        nearby = [self.boxes[frame].points for frame in (index - 1, index, index + 1) if frame in self.boxes]
        return TextBox(np.mean(nearby, axis=0), self.boxes[index].score)

    @property
    def vertical(self) -> bool:
        return self.kind == "vertical"

    @property
    def translation_key(self) -> str:
        return f"{self.kind}:{self.text}"


@dataclass(slots=True)
class _TrackDraft:
    shot: int
    boxes: dict[int, TextBox] = field(default_factory=dict)
    votes: dict[str, float] = field(default_factory=dict)
    confirmed_reads: set[str] = field(default_factory=set)
    anchors: dict[int, TextBox] = field(default_factory=dict)
    dense: bool = False
    protected: bool = False

    @property
    def last_frame(self) -> int:
        return next(reversed(self.boxes))

    @property
    def text(self) -> str:
        return max(self.votes, key=self.votes.__getitem__)

    def append(self, frame: int, observation: Observation, *, borrowed_text: bool = False) -> None:
        if self.boxes:
            previous = self.last_frame
            start = self.boxes[previous]
            for index in range(previous + 1, frame):
                fraction = (index - previous) / (frame - previous)
                points = start.points * (1 - fraction) + observation.box.points * fraction
                self.boxes[index] = TextBox(points, min(start.score, observation.box.score))
        self.boxes[frame] = observation.box
        self.anchors[frame] = observation.box
        self.dense = self.dense or observation.dense
        self.protected = self.protected or observation.protected
        if borrowed_text:
            return
        text = observation.text
        if text in self.votes or min(observation.score, observation.box.score) >= STRONG_READ_SCORE:
            self.confirmed_reads.add(text)
        self.votes[text] = self.votes.get(text, 0.0) + observation.score


def _match(previous: TextBox, candidate: TextBox, *, partial_overlap: bool = False) -> float:
    x0, y0 = np.maximum(previous.points.min(axis=0), candidate.points.min(axis=0))
    x1, y1 = np.minimum(previous.points.max(axis=0), candidate.points.max(axis=0))
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    previous_area = float(np.prod(np.ptp(previous.points, axis=0)))
    candidate_area = float(np.prod(np.ptp(candidate.points, axis=0)))
    area = min(previous_area, candidate_area) if partial_overlap else previous_area + candidate_area - intersection
    if area <= 0:
        return 0.0
    return min(1.0, float(intersection / area))


def _similar_read(left: str, right: str) -> bool:
    short, long = sorted((left, right), key=len)
    return (len(short) >= 5 and len(long) <= 1.35 * len(short)
            and SequenceMatcher(None, short, long).ratio() >= 0.72)


def _similar_read_strict(left: str, right: str) -> bool:
    # Numeric counters can be near-identical strings with different meaning.
    left_digits = tuple(char for char in left if char.isdecimal())
    right_digits = tuple(char for char in right if char.isdecimal())
    return left_digits == right_digits and SequenceMatcher(None, left, right).ratio() >= 0.82


def _partial_read(left: str, right: str, left_box: TextBox, right_box: TextBox) -> bool:
    short, long = sorted((left, right), key=len)
    if len(short) < 3 or len(short) >= len(long) or short not in long:
        return False
    narrow, wide = sorted((left_box, right_box), key=lambda box: box.width)
    if narrow.width > 0.84 * wide.width or narrow.height < 0.65 * wide.height:
        return False
    x0 = max(narrow.points[:, 0].min(), wide.points[:, 0].min())
    x1 = min(narrow.points[:, 0].max(), wide.points[:, 0].max())
    return bool(x1 - x0 >= 0.8 * narrow.width
                and abs(narrow.center[1] - wide.center[1]) <= wide.height * 0.35)


class TrackBuilder:
    def __init__(self, *, image_height: int = 180, image_width: int = 320, fps: float = 24,
                 suppress_short_subtitles: bool = False) -> None:
        self._active: list[_TrackDraft] = []
        self._tracks: list[TextTrack] = []
        self._shot = 0
        self._image_height = image_height
        self._image_width = image_width
        self._minimum_screen_frames = max(3, round(fps * 0.17)) if suppress_short_subtitles else 0
        self._logo_frames = max(120, round(fps * 8))
        self._bilingual_lanes: dict[int, dict[int, TextBox]] = {}

    def _finalize(self, track: _TrackDraft) -> None:
        if track.protected or track.text not in track.confirmed_reads:
            return
        if track.dense and (track.votes[track.text] < 1.0 or len(track.boxes) < 6):
            return
        points = np.stack([box.points for box in track.boxes.values()])
        median = np.median(points, axis=0)
        reference = TextBox(median)
        tolerance = max(2.0, reference.height * 0.14)
        displacement = np.linalg.norm(points - median, axis=2).max(axis=1)
        stationary = float(np.percentile(displacement, 85)) <= tolerance
        relative_y = reference.center[1] / self._image_height
        if stationary and subtitle_band(reference, self._image_height):
            # Normalize detector jitter for both erasure and drawing. The
            # interpolation boxes are still used on tracked moving text.
            scores = [box.score for box in track.anchors.values()]
            reference.score = float(np.median(scores))
            track.boxes = dict.fromkeys(track.boxes, reference)
        if (len(track.boxes) < self._minimum_screen_frames
                and (subtitle_band(reference, self._image_height) or track.dense)):
            return
        if reference.height >= 1.65 * reference.width:
            kind = "vertical"
        elif stationary and reference.width >= 2 * reference.height and relative_y >= 0.72:
            kind = "dialogue"
        elif stationary and reference.width >= 2 * reference.height and relative_y <= 0.22:
            kind = "caption"
        else:
            kind = "scene"
        self._tracks.append(TextTrack(track.boxes, track.text, track.shot, stationary, reference, kind))

    def push(self, frame: int, observations: list[Observation], *, cut: bool = False,
             unreadable: Sequence[TextBox] = ()) -> None:
        remaining: list[_TrackDraft] = []
        for track in self._active:
            # Rejected OCR still occupies its region. A cropped fragment can
            # occupy only a small part of the last complete observation.
            if (cut or frame - track.last_frame > _MAX_GAP
                    or any(_match(track.boxes[track.last_frame], box, partial_overlap=True) > 0.58
                           for box in unreadable)):
                self._finalize(track)
            else:
                remaining.append(track)
        self._active = remaining
        if cut:
            self._shot += 1
        for item in observations:
            band = subtitle_band(item.box, self._image_height)
            if item.protected and band:
                self._bilingual_lanes.setdefault(band, {})[frame] = item.box
        dense = sum(not subtitle_band(item.box, self._image_height) for item in observations) >= MIN_DENSE_ROWS
        observations = [Observation(item.box, text, item.score,
                                    item.dense or (dense and not subtitle_band(item.box, self._image_height)),
                                    item.protected)
                        for item in observations if (text := normalize_text(item.text))]
        matches: list[tuple[float, int, int, bool]] = []
        active = self._active.copy()
        for track_index, track in enumerate(active):
            previous = track.boxes[track.last_frame]
            for row_index, observation in enumerate(observations):
                geometry = _match(previous, observation.box)
                same = track.text == observation.text
                partial = _partial_read(track.text, observation.text, previous, observation.box)
                band = subtitle_band(previous, self._image_height)
                similar = (_similar_read(track.text, observation.text)
                           and (not band or observation.score < 0.84)
                           and (not observation.dense or _similar_read_strict(track.text, observation.text)))
                protected_match = (observation.protected or track.protected) and geometry > 0.68
                if geometry >= 0.27 and (same or partial or similar or protected_match):
                    matches.append((geometry + (0.35 if same else 0.0), track_index, row_index, partial))
        used_tracks: set[int] = set()
        used_rows: set[int] = set()
        for _, track_index, row_index, partial in sorted(matches, reverse=True):
            if track_index in used_tracks or row_index in used_rows:
                continue
            track, observation = active[track_index], observations[row_index]
            borrowed_text = partial and len(observation.text) < len(track.text)
            if borrowed_text:
                previous = track.boxes[track.last_frame]
                observation = replace(observation, box=previous)
            track.append(frame, observation, borrowed_text=borrowed_text)
            used_tracks.add(track_index)
            used_rows.add(row_index)
        for row_index, observation in enumerate(observations):
            if row_index in used_rows:
                continue
            for track_index, track in enumerate(active):
                if track_index in used_tracks:
                    continue
                if (subtitle_band(observation.box, self._image_height)
                        and _match(track.boxes[track.last_frame], observation.box) > 0.58):
                    self._finalize(track)
                    self._active = [candidate for candidate in self._active if candidate is not track]
                    used_tracks.add(track_index)
            draft = _TrackDraft(self._shot)
            draft.append(frame, observation)
            self._active.append(draft)

    def finish(self) -> list[TextTrack]:
        for draft in self._active:
            self._finalize(draft)
        self._active.clear()
        ordered = sorted((track for track in self._tracks if not self._in_protected_lane(track)),
                         key=lambda track: next(iter(track.boxes)))
        corner_groups: dict[tuple[str, bool], list[TextTrack]] = {}
        for track in ordered:
            x, y = track.reference_box.center
            relative_x = x / max(1, self._image_width)
            if track.stationary and y < self._image_height * 0.19 and (relative_x < 0.18 or relative_x > 0.82):
                corner_groups.setdefault((track.text, relative_x < 0.5), []).append(track)
        protected: set[int] = set()
        for group in corner_groups.values():
            run: list[TextTrack] = []
            for track in group:
                if run and (next(iter(track.boxes)) - next(reversed(run[-1].boxes)) > _MAX_GAP
                            or _match(run[-1].reference_box, track.reference_box) < 0.68):
                    run = []
                run.append(track)
                if next(reversed(track.boxes)) - next(iter(run[0].boxes)) >= self._logo_frames:
                    protected.update(id(entry) for entry in run)
        # 逐帧配对(纯汉字行+假名行)在个别轨上会因 OCR 读法抖动、行与背景
        # 牌告几何污染而漏配——生产截图实证双语熟肉的日文对白行整轨被替换
        # 重绘。轨级兜底: 锚点=纯汉字对白轨(熟肉中文行必然纯汉字; 日文行的
        # 假名会被 japan OCR 读丢——生产实测「ん?掲示板?」读成「聰?掲示板?」
        # 骗过假名条件), 同一带里与之时间并存的任何对白轨都视为双语字幕对
        # 的漏网, 成对从替换清单移除(源画面保留)。生肉单行对白不受影响。
        han_dialogue: list[TextTrack] = []
        for track in ordered:
            if track.kind == "dialogue" and id(track) not in protected \
                    and _has_han(track.text) and not _has_kana(track.text):
                han_dialogue.append(track)
        drop: set[int] = set()
        for han in han_dialogue:
            h0, h1 = min(han.boxes), max(han.boxes)
            for other in ordered:
                if other is han or id(other) in protected or other.kind != "dialogue":
                    continue
                o0, o1 = min(other.boxes), max(other.boxes)
                # 双语对必须真实同帧并存(行窗口相交); 相邻句只是先后出现
                # 的不算, 否则快速换句的字幕会被整段误保护。
                if o0 <= h1 and h0 <= o1:
                    drop.update((id(han), id(other)))
        return [track for track in ordered if id(track) not in protected and id(track) not in drop]

    def _in_protected_lane(self, track: TextTrack) -> bool:
        # 车道按 y 位置判定, 不要求轨道自身是宽扁行: 短对白行(如「うん?」
        # 宽高比≈2)过不了 subtitle_band 的形状测试, 会查到空车道而漏保护
        # (生产帧 300 实证)。车道成员本身仍是带内受保护的宽扁行。
        y = track.reference_box.center[1]
        band = 1 if y >= self._image_height * 0.76 else -1 if y <= self._image_height * 0.16 else 0
        lane = self._bilingual_lanes.get(band, {})
        if len(lane) < 3:
            return False
        # Require recurring pairs that occupy the same screen row, then
        # preserve unread or single-language OCR results on that row.
        box = track.reference_box
        count = 0
        for candidate in lane.values():
            if (abs(box.center[1] - candidate.center[1]) <= max(box.height, candidate.height) * 1.65
                    and abs(box.center[0] - candidate.center[0]) <= self._image_width * 0.20):
                count += 1
                if count >= 3:
                    return True
        return False
