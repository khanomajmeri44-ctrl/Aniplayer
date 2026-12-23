"""画面文字的字形遮罩与局部背景修复。"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .geometry import TextPlane, plane_corners, text_plane
from .ocr import TextBox


@dataclass(frozen=True, slots=True)
class TextAppearance:
    """The foreground palette estimated once for a tracked region, in RGB."""

    fill: tuple[int, int, int]
    outline: tuple[int, int, int] | None = None
    stroke_ratio: float = 0.0


def _kernel(radius: int) -> np.ndarray:
    import cv2

    return np.asarray(cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * radius + 1, 2 * radius + 1)))


def _near_color(samples: np.ndarray, color: tuple[int, int, int], limit: int) -> np.ndarray:
    return np.max(np.abs(samples.astype(np.int16) - np.asarray(color[::-1], np.int16)), axis=2) <= limit


def _palette(samples: np.ndarray) -> list[tuple[int, int, int]]:
    if not len(samples):
        return []
    values = samples.astype(np.int32) >> 4
    ids = values[:, 0] * 256 + values[:, 1] * 16 + values[:, 2]
    counts = np.bincount(ids, minlength=4096)
    palette: list[tuple[int, int, int]] = []
    for key in np.argsort(counts)[-8:][::-1]:
        if counts[key] < 4:
            break
        b, g, r = map(int, np.median(samples[ids == key], axis=0))
        palette.append((r, g, b))
    return palette


def _glyph_seeds(crop: np.ndarray, fill: tuple[int, int, int], *, limit: int = 32) -> np.ndarray | None:
    """Reject background-colored pixels that span a substantial part of the crop."""
    import cv2

    match = _near_color(crop, fill, limit)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(match.astype(np.uint8), connectivity=8)
    height, width = match.shape
    keep = np.zeros(count, dtype=bool)
    for i in range(1, count):
        _, _, component_width, component_height, area = stats[i]
        if area < 3 or area > match.size * 0.36:
            continue
        if ((component_width > width * 0.85 and component_height > height * 0.6)
                or (component_height > height * 0.95 and component_width > width * 0.4)):
            continue
        keep[i] = True
    seeds = keep[labels]
    occupancy = np.count_nonzero(seeds) / seeds.size
    if not 0.015 <= occupancy <= 0.48:
        return None
    return np.asarray(seeds, dtype=np.uint8)


def _rectified(image: np.ndarray, box: TextBox) -> tuple[TextPlane, np.ndarray, int, int, int] | None:
    if box.points.shape != (4, 2) or not np.all(np.isfinite(box.points)):
        return None
    width, height = round(box.width) + 1, round(box.height) + 1
    thickness = min(width, height)
    if thickness < 7 or width * height > image.shape[0] * image.shape[1] * 0.35:
        return None
    margin = max(5, min(64, round(thickness * 0.45)))
    plane = text_plane(box, image.shape, margin=margin * 2)
    if plane is None:
        return None
    return plane, plane.rectify(image, width, height, margin=margin), width, height, margin


def _antialias_color(color: tuple[int, int, int], fill: tuple[int, int, int],
                     backgrounds: list[tuple[int, int, int]]) -> bool:
    # Antialiasing introduces colors lying between the glyph and a background.
    # A distinct designed outline usually falls outside that color segment.
    origin = np.asarray(fill, dtype=np.float32)
    candidate = np.asarray(color, dtype=np.float32) - origin
    for background in backgrounds:
        segment = np.asarray(background, dtype=np.float32) - origin
        length = float(np.dot(segment, segment))
        fraction = float(np.dot(candidate, segment)) / max(1, length)
        if 0.05 <= fraction <= 1.05 and np.max(np.abs(candidate - fraction * segment)) < 12:
            return True
    return False


def inspect_region(image: np.ndarray, box: TextBox) -> TextAppearance | None:
    """Infer fill and outline from high-contrast glyphs in a reliable OCR crop."""
    import cv2

    sample = _rectified(image, box)
    if sample is None:
        return None
    _, padded, width, height, margin = sample
    crop = padded[margin:margin + height, margin:margin + width]
    lab = cv2.cvtColor(padded, cv2.COLOR_BGR2LAB)
    local_radius = max(2, min(9, round(min(width, height) * 0.13)))
    kernel = _kernel(local_radius)
    peaks = cv2.morphologyEx(lab, cv2.MORPH_TOPHAT, kernel)
    troughs = cv2.morphologyEx(lab, cv2.MORPH_BLACKHAT, kernel)
    contrast = np.max(np.maximum(peaks, troughs), axis=2)[margin:margin + height, margin:margin + width]
    outside = np.ones(padded.shape[:2], dtype=bool)
    outside[margin - 2:margin + height + 2, margin - 2:margin + width + 2] = False
    best_score = 0.0
    best_fill: tuple[int, int, int] | None = None
    best_seeds: np.ndarray | None = None
    for fill in _palette(crop[contrast >= 22]):
        seeds = _glyph_seeds(crop, fill)
        if seeds is None:
            continue
        inside_pixels = contrast[seeds != 0]
        outside_share = float(_near_color(padded, fill, 26)[outside].mean())
        inside_share = float(seeds.mean())
        if outside_share > min(0.34, inside_share * 0.65):
            continue
        strong = float((inside_pixels >= 22).mean())
        if strong < 0.28:
            continue
        # Prefer coherent colors that explain many high-contrast pixels and
        # occur much more often in the OCR crop than in its surroundings.
        score = float(inside_pixels.mean()) * strong * inside_share
        if score > best_score:
            best_score, best_fill, best_seeds = score, fill, seeds
    if best_fill is None or best_seeds is None:
        return None

    ring = (cv2.dilate(best_seeds, _kernel(2)) > 0) & (best_seeds == 0)
    backgrounds = _palette(padded[outside])
    for outline in _palette(crop[ring]):
        if max(abs(a - b) for a, b in zip(outline, best_fill, strict=True)) < 54:
            continue
        if _antialias_color(outline, best_fill, backgrounds):
            continue
        shade_match = _near_color(crop, outline, 24)
        if (float(shade_match[ring].mean()) < 0.23
                or float(_near_color(padded, outline, 24)[outside].mean()) >= 0.16):
            continue
        foreground_match = best_seeds != 0
        # A thick outline can contain more contour pixels than a thin glyph.
        # Pixels nearer the center of the joined strokes are likelier to be fill.
        combined = cv2.morphologyEx(
            (foreground_match | shade_match).astype(np.uint8), cv2.MORPH_CLOSE, _kernel(1),
        )
        distance = cv2.distanceTransform(combined, cv2.DIST_L2, 5)
        if (np.median(distance[shade_match]) > np.median(distance[foreground_match]) * 1.14
                and _glyph_seeds(crop, outline) is not None):
            best_fill, outline = outline, best_fill
        return TextAppearance(best_fill, outline, min(0.13, 2.2 / min(width, height)))
    return TextAppearance(best_fill)


def _glyph_mask(crop: np.ndarray, width: int, height: int, margin: int, appearance: TextAppearance) -> np.ndarray | None:
    import cv2

    view = crop[margin:margin + height, margin:margin + width]
    seeds = _glyph_seeds(view, appearance.fill, limit=36)
    if seeds is None:
        return None
    mask = np.zeros(crop.shape[:2], dtype=np.uint8)
    mask[margin:margin + height, margin:margin + width] = seeds
    if appearance.outline is not None:
        radius = max(2, min(10, round(min(width, height) * appearance.stroke_ratio) + 2))
        near = cv2.dilate(mask, _kernel(radius)) > 0
        mask[near & _near_color(crop, appearance.outline, 76)] = 1
    thickness = min(width, height)
    # A pale, nearly flat interface panel allows a stronger measurement of
    # the gray antialiasing fringe without removing unrelated line art.
    background = _flat_background(crop, margin)
    if background is not None and max(abs(a - b) for a, b in zip(appearance.fill[::-1], background, strict=True)) >= 60:
        delta = np.max(np.abs(crop.astype(np.int16) - background), axis=2)
        near = cv2.dilate(mask, _kernel(max(4, min(8, round(thickness * 0.22))))) != 0
        return np.asarray((near & (delta >= 11)).astype(np.uint8) | mask)
    return np.asarray(cv2.dilate(mask, _kernel(max(1, min(3, round(thickness * 0.055))))))


def _flat_background(crop: np.ndarray, margin: int) -> np.ndarray | None:
    # Compare all four sides so a patch touching a panel edge cannot be
    # mistaken for a single background color.
    sides = (crop[:margin], crop[-margin:], crop[:, :margin], crop[:, -margin:])
    samples = np.concatenate([side.reshape(-1, 3)[::3] for side in sides]).astype(np.int16)
    color = np.median(samples, axis=0)
    deviations = np.max(np.abs(samples - color), axis=1)
    return np.asarray(color, dtype=np.int16) if np.percentile(deviations, 90) <= 10 else None


def _reference_patch(image: np.ndarray, reference: np.ndarray, mask: np.ndarray,
                     appearance: TextAppearance) -> np.ndarray | None:
    import cv2

    edited = mask != 0
    nearby = (cv2.dilate(mask, _kernel(7)) > 0) & ~edited
    if not nearby.any():
        return None

    def differences(candidate: np.ndarray) -> np.ndarray:
        return np.max(np.abs(image.astype(np.int16) - candidate.astype(np.int16)), axis=2)

    def text_differs(candidate: np.ndarray, difference: np.ndarray) -> bool:
        if np.percentile(difference[edited], 75) < 22:
            return False
        original_glyph = edited & _near_color(image, appearance.fill, 26)
        if not original_glyph.any():
            return False
        unchanged = _near_color(candidate, appearance.fill, 26) & original_glyph
        return bool(np.count_nonzero(unchanged) / np.count_nonzero(original_glyph) < 0.35)

    direct_difference = differences(reference)
    direct_error = float(np.percentile(direct_difference[nearby], 90))
    if direct_error <= 12:
        return reference if text_differs(reference, direct_difference) else None

    # Use only pixels outside the glyphs to align small shifts. The ring
    # should contain visible structure and the selected shift must still pass
    # the same color agreement and glyph disappearance checks.
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    if float(np.std(gray[nearby])) < 8:
        return None
    search = 4
    bordered = cv2.copyMakeBorder(reference, search, search, search, search, cv2.BORDER_REFLECT_101)
    match = cv2.matchTemplate(cv2.cvtColor(bordered, cv2.COLOR_BGR2GRAY), gray,
                              cv2.TM_SQDIFF, mask=nearby.astype(np.uint8))
    _, _, (x, y), _ = cv2.minMaxLoc(match)
    candidate = bordered[y:y + image.shape[0], x:x + image.shape[1]]
    difference = differences(candidate)
    if np.percentile(difference[nearby], 90) > min(12, direct_error * 0.55) or not text_differs(candidate, difference):
        return None
    return np.asarray(candidate)


@dataclass(frozen=True, slots=True)
class EraseMask:
    """Projected glyph footprint and a compact color sample for static text."""

    plane: TextPlane
    mask: np.ndarray
    seed_y: np.ndarray
    seed_x: np.ndarray
    reference_error: float

    def supported_by(self, image: np.ndarray, appearance: TextAppearance) -> bool:
        if not self.seed_x.size:
            return False
        sample = self.plane.pixels(image)[self.seed_y, self.seed_x].astype(np.int16)
        fill = np.asarray(appearance.fill[::-1], dtype=np.int16)
        distance = np.max(np.abs(sample - fill), axis=1)
        return bool(np.count_nonzero(distance <= max(55, self.reference_error + 26)) >= distance.size * 0.65)

    def apply(self, image: np.ndarray, appearance: TextAppearance, *,
              clean_reference: np.ndarray | None, temporal: bool = False) -> None:
        import cv2

        roi = self.plane.pixels(image)
        restored = None
        if not temporal and clean_reference is not None and clean_reference.shape == image.shape:
            restored = _reference_patch(roi, self.plane.pixels(clean_reference), self.mask, appearance)
        if restored is None:
            # Use a fixed solver and footprint throughout a static run, so
            # background reconstruction does not switch methods frame to frame.
            restored = cv2.inpaint(roi, self.mask, 4, cv2.INPAINT_TELEA)
        selected = self.mask != 0
        roi[selected] = restored[selected]


def prepare_erase_mask(image: np.ndarray, box: TextBox, appearance: TextAppearance) -> EraseMask | None:
    import cv2

    sample = _rectified(image, box)
    if sample is None:
        return None
    plane, crop, width, height, margin = sample
    mask = _glyph_mask(crop, width, height, margin, appearance)
    if mask is None:
        return None
    rect = plane_corners(width, height) + margin
    matrix = cv2.getPerspectiveTransform(rect, plane.corners)
    roi = plane.pixels(image)
    projected = np.asarray(cv2.warpPerspective(mask, matrix, (roi.shape[1], roi.shape[0]),
                                               flags=cv2.INTER_NEAREST))
    if not projected.any():
        return None
    ys, xs = np.where((projected != 0) & _near_color(roi, appearance.fill, 36))
    step = max(1, len(xs) // 320)
    ys, xs = ys[::step], xs[::step]
    sample_pixels = roi[ys, xs].astype(np.int16)
    fill = np.asarray(appearance.fill[::-1], np.int16)
    error = float(np.median(np.max(np.abs(sample_pixels - fill), axis=1))) if len(xs) else 0.0
    return EraseMask(plane, projected, ys, xs, error)


def erase_region(image: np.ndarray, box: TextBox, appearance: TextAppearance, *,
                 clean_reference: np.ndarray | None = None) -> bool:
    """Remove supported text in place, with a conservative same-shot reference check."""
    prepared = prepare_erase_mask(image, box, appearance)
    if prepared is None:
        return False
    prepared.apply(image, appearance, clean_reference=clean_reference)
    return True
