"""Fit Chinese glyphs on the source text plane and project a stable tile per frame."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .geometry import TextPlane, text_plane
from .inpaint import EraseMask, TextAppearance, erase_region
from .ocr import TextBox

Alignment = Literal["left", "center", "right"]

_MIN_FONT_SIZE = 12
_DEFAULT_APPEARANCE = TextAppearance((255, 255, 255), (0, 0, 0), 0.055)
_NO_LINE_START = "、，。．！？…」』）】〕,.;:!?)]}"
_NO_LINE_END = "「『（【〔([{"
_VERTICAL_FORMS = str.maketrans("，。、：！？（）「」『』【】—…", "︐︒︑︓︕︖︵︶﹁﹂﹃﹄︻︼︱︙")


def resolve_font_file(fonts_dir: Path, family: str) -> Path | None:
    if not fonts_dir.is_dir():
        return None
    candidates = sorted(path for path in fonts_dir.iterdir()
                        if path.is_file() and path.suffix.lower() in {".otf", ".ttf", ".ttc"})
    requested = family.strip().casefold()
    for path in candidates:
        if path.stem.casefold() == requested:
            return path
    for path in candidates:
        if requested and requested in path.stem.casefold():
            return path
    matched = []
    for path in candidates:
        try:
            name, style = ImageFont.truetype(str(path), 12).getname()
        except OSError:
            continue
        if name and requested in (name.casefold(), f"{name} {style}".casefold()):
            matched.append(path)
    if matched:
        return matched[0]
    preferred = fonts_dir / "思源黑体 CN Regular.otf"
    return preferred if preferred in candidates else next(iter(candidates), None)


@dataclass(frozen=True, slots=True)
class TextLayout:
    lines: tuple[str, ...]
    font_size: int
    vertical: bool
    premultiplied: np.ndarray


class TextRenderer:
    def __init__(self, *, fonts_dir: Path, family: str) -> None:
        self._font_path = resolve_font_file(fonts_dir, family)
        if self._font_path is None:
            raise FileNotFoundError("画面翻译找不到可用字体")
        self._cache: dict[int, ImageFont.FreeTypeFont] = {}

    def _font(self, size: int) -> ImageFont.FreeTypeFont:
        font = self._cache.get(size)
        if font is None:
            font = ImageFont.truetype(str(self._font_path), size)
            self._cache[size] = font
        return font

    @staticmethod
    def _wrap(text: str, font: ImageFont.FreeTypeFont, max_width: float) -> list[str]:
        lines: list[str] = []
        rest = text
        while rest:
            boundary = 0
            eligible = 0
            for index in range(1, len(rest) + 1):
                if font.getlength(rest[:index]) > max_width:
                    break
                boundary = index
                if index == len(rest) or (rest[index] not in _NO_LINE_START and rest[index - 1] not in _NO_LINE_END):
                    eligible = index
            end = eligible or boundary or 1
            lines.append(rest[:end].rstrip())
            rest = rest[end:].lstrip()
        return lines

    def prepare(self, text: str, box: TextBox, *, appearance: TextAppearance | None = None,
                vertical: bool = False, alignment: Alignment = "center") -> TextLayout | None:
        """Retain the exact line breaks and style for the lifetime of a text track."""
        cleaned = tuple(" ".join(line.split()) for line in text.splitlines() if line.strip())
        if not cleaned or sum(map(len, cleaned)) > 350 or len(cleaned) > 3:
            return None
        if box.points.shape != (4, 2) or not np.all(np.isfinite(box.points)):
            return None
        width, height = round(box.width) + 1, round(box.height) + 1
        if min(width, height) < _MIN_FONT_SIZE or width * height > 2_000_000:
            return None
        style = appearance if appearance is not None else _DEFAULT_APPEARANCE
        inset = max(1, min(3, round(min(width, height) * 0.04)))
        upper = min(128, round((width if vertical else height) * 1.15))
        for size in range(upper, _MIN_FONT_SIZE - 1, -1):
            font = self._font(size)
            stroke = max(1, round(size * style.stroke_ratio)) if style.outline else 0
            if vertical:
                layout = self._vertical_lines(cleaned, font, width - inset * 2, height - inset * 2, stroke)
            else:
                layout = self._horizontal_lines(cleaned, font, width - inset * 2, height - inset * 2, stroke)
            if layout is not None:
                lines, placements = layout
                return self._paint(width, height, size, lines, placements, style, stroke, vertical, alignment)
        return None

    def _horizontal_lines(self, cleaned: tuple[str, ...], font: ImageFont.FreeTypeFont, width: int, height: int,
                          stroke: int) -> tuple[tuple[str, ...], list[tuple[float, float, float, float]]] | None:
        lines = tuple(line for paragraph in cleaned for line in self._wrap(paragraph, font, width - 2 * stroke))
        if len(lines) > 3:
            return None
        bounds = [font.getbbox(line, stroke_width=stroke) for line in lines]
        if any(right - left > width for left, _, right, _ in bounds):
            return None
        above = min(top for _, top, _, _ in bounds)
        below = max(bottom for _, _, _, bottom in bounds)
        line_height = below - above
        line_step = line_height + max(1, round(font.size * 0.14))
        if line_height + (len(lines) - 1) * line_step > height:
            return None
        placements = [(left, index * line_step - above, right - left, line_height)
                      for index, (left, _, right, _) in enumerate(bounds)]
        return lines, placements

    @staticmethod
    def _vertical_lines(cleaned: tuple[str, ...], font: ImageFont.FreeTypeFont, width: int, height: int,
                        stroke: int) -> tuple[tuple[str, ...], list[tuple[float, float, float, float]]] | None:
        converted = tuple(line.replace(" ", "").translate(_VERTICAL_FORMS) for line in cleaned)
        row_step = round(font.size * 1.12)
        rows = height // row_step
        if not rows:
            return None
        columns = tuple(line[start:start + rows] for line in converted for start in range(0, len(line), rows))
        if len(columns) > 3 or len(columns) * row_step > width:
            return None
        chars = []
        placements: list[tuple[float, float, float, float]] = []
        for column, line in enumerate(columns):
            for row, char in enumerate(line):
                left, top, right, bottom = font.getbbox(char, stroke_width=stroke)
                glyph_width, glyph_height = right - left, bottom - top
                if max(glyph_width, glyph_height) > row_step:
                    return None
                x = (len(columns) - 1 - column) * row_step + (row_step - glyph_width) // 2 - left
                y = row * row_step + (row_step - glyph_height) // 2 - top
                chars.append(char)
                placements.append((x, y, len(columns) * row_step, row_step * max(map(len, columns))))
        return tuple(chars), placements

    def _paint(self, width: int, height: int, size: int, lines: tuple[str, ...],
               placements: list[tuple[float, float, float, float]], style: TextAppearance, stroke: int,
               vertical: bool, alignment: Alignment) -> TextLayout:
        tile = Image.new("RGBA", (width, height))
        drawer = ImageDraw.Draw(tile)
        font = self._font(size)
        total_height = (placements[0][3] if vertical else
                        placements[-1][1] - placements[0][1] + placements[0][3])
        top = (height - total_height) // 2
        inset = max(1, min(3, round(min(width, height) * 0.04)))
        for line, (offset_x, offset_y, block_width, _) in zip(lines, placements, strict=True):
            anchor_x: float
            if alignment == "left":
                anchor_x = inset
            elif alignment == "right":
                anchor_x = width - block_width - inset
            else:
                anchor_x = (width - block_width) // 2
            drawer.text((anchor_x + offset_x if vertical else anchor_x - offset_x, top + offset_y),
                        line, font=font, fill=(*style.fill, 255), stroke_width=stroke,
                        stroke_fill=(*style.outline, 255) if style.outline else None)
        rgba = np.asarray(tile, dtype=np.float32) / 255
        rgba[:, :, :3] *= rgba[:, :, 3:4]
        return TextLayout(lines, size, vertical, rgba)

    @staticmethod
    def _project(image: np.ndarray, box: TextBox, layout: TextLayout) -> tuple[TextPlane, np.ndarray] | None:
        plane = text_plane(box, image.shape)
        if plane is None:
            return None
        rgba = plane.project(layout.premultiplied)
        if not np.any(rgba[:, :, 3] > 0):
            return None
        return plane, rgba

    @staticmethod
    def _blend(image: np.ndarray, plane: TextPlane, rgba: np.ndarray) -> None:
        opacity = rgba[:, :, 3:4]
        selected = opacity[:, :, 0] > 0
        roi = plane.pixels(image)
        bgr = rgba[:, :, 2::-1]
        blended = bgr[selected] * 255 + roi[selected] * (1 - opacity[selected])
        roi[selected] = np.clip(np.rint(blended), 0, 255).astype(np.uint8)

    def draw_layout(self, image: np.ndarray, box: TextBox, layout: TextLayout) -> bool:
        projection = self._project(image, box, layout)
        if projection is None:
            return False
        self._blend(image, *projection)
        return True

    def replace(self, image: np.ndarray, source_box: TextBox, layout_box: TextBox, appearance: TextAppearance,
                layout: TextLayout, *, clean_reference: np.ndarray | None = None,
                stable_mask: EraseMask | None = None) -> bool:
        # Validate the projection before removing anything. The eraser computes
        # and validates its mask and repair before touching the frame.
        projection = self._project(image, layout_box, layout)
        if projection is None:
            return False
        if stable_mask is not None:
            if not stable_mask.supported_by(image, appearance):
                return False
            stable_mask.apply(image, appearance, clean_reference=None, temporal=True)
        elif not erase_region(image, source_box, appearance, clean_reference=clean_reference):
            return False
        self._blend(image, *projection)
        return True
