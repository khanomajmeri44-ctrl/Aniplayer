"""两轮采样: 初筛命中帧 -> 文字片段区间; 片段内逐帧处理。

用户指定策略(2026-11-12): 初筛每 scan_stride 帧抽 1 帧只做"有无文字"检测;
命中的片段向两侧外扩一个采样间隔(覆盖采样间隙内文字的真实起止), 相邻片段
合并; 二轮只在片段内逐帧重检测(移动文字逐帧贴合), 片段外帧原样透传。
"""
from __future__ import annotations

from dataclasses import dataclass

from .ocr import TextBox


@dataclass(slots=True)
class TextSpan:
    """含文字的帧区间; end 为exclusive。"""

    start_frame: int
    end_frame: int

    def contains(self, frame_index: int) -> bool:
        return self.start_frame <= frame_index < self.end_frame


def sampled_frame_indexes(total_frames: int, stride: int) -> list[int]:
    stride = max(1, int(stride))
    return list(range(0, max(0, total_frames), stride))


def build_text_spans(hit_frames: list[int], *, total_frames: int, stride: int,
                     pad_frames: int | None = None,
                     merge_gap: int | None = None) -> list[TextSpan]:
    """初筛命中帧 -> 合并后的处理片段(含外扩与间隙合并)。

    - pad: 命中采样点前后各外扩(默认一个 stride), 文字可能恰好出现在两个
      采样点之间未被发现;
    - merge_gap: 两段命中间隔不超过该值(默认一个 stride)视为同一句持续
      显示, 合并成一段。
    """
    stride = max(1, int(stride))
    pad = stride if pad_frames is None else max(0, int(pad_frames))
    gap = stride if merge_gap is None else max(0, int(merge_gap))
    hits = sorted({int(index) for index in hit_frames if 0 <= int(index) < max(0, total_frames)})
    if not hits:
        return []
    spans: list[TextSpan] = []
    for frame in hits:
        start = max(0, frame - pad)
        end = min(total_frames, frame + pad + 1)
        if spans and start - spans[-1].end_frame <= gap:
            spans[-1].end_frame = max(spans[-1].end_frame, end)
        else:
            spans.append(TextSpan(start, end))
    return spans


def filter_eligible_boxes(boxes: list[TextBox], *, text_score: float,
                          min_box_height: float, image_height: int) -> list[TextBox]:
    """按置信度/高度过滤噪声框; 贴边过小的框(进度条残留等)一并丢弃。"""
    eligible: list[TextBox] = []
    for box in boxes:
        if not text_score <= box.score <= 1.0:
            continue
        if box.height < min_box_height:
            continue
        _, center_y = box.center
        if center_y < 0 or center_y > image_height:
            continue
        eligible.append(box)
    return eligible
