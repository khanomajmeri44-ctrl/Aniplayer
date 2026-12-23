from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from ab_monitor.hardsub.geometry import plane_corners
from ab_monitor.hardsub.inpaint import erase_region, inspect_region
from ab_monitor.hardsub.ocr import TextBox
from ab_monitor.hardsub.render import TextRenderer
from PIL import Image, ImageDraw, ImageFont

_FONTS = Path(__file__).resolve().parents[1] / "static" / "fonts"
_FONT = "思源黑体 CN Regular"


def _box(x: int, y: int, width: int, height: int) -> TextBox:
    return TextBox(np.array([[x, y], [x + width, y], [x + width, y + height], [x, y + height]], float), 0.9)


def _sample(*, color: tuple[int, int, int] = (248, 243, 232)) -> tuple[np.ndarray, np.ndarray, np.ndarray, TextBox]:
    yy, xx = np.indices((180, 380))
    stripes = 65 + 80 * (((xx + 1.5 * yy) // 24) % 2)
    clean = np.repeat(stripes.astype(np.uint8)[:, :, None], 3, axis=2)
    image = Image.fromarray(clean)
    font = ImageFont.truetype(str(_FONTS / f"{_FONT}.otf"), 30)
    text, position = "画面内の文字です", (60, 80)
    mask = Image.new("L", image.size)
    ImageDraw.Draw(mask).text(position, text, font=font, fill=255, stroke_width=2, stroke_fill=255)
    ImageDraw.Draw(image).text(position, text, font=font, fill=color, stroke_width=2, stroke_fill=(9, 13, 16))
    bbox = mask.getbbox()
    assert bbox is not None
    x0, y0, x1, y1 = bbox
    return np.asarray(image)[:, :, ::-1].copy(), clean, np.asarray(mask) > 0, _box(x0, y0, x1 - x0, y1 - y0)


def test_text_mask_preserves_background_and_recovers_styled_glyphs() -> None:
    frame, clean, original_mask, box = _sample(color=(248, 211, 140))
    appearance = inspect_region(frame, box)
    assert appearance is not None
    assert max(abs(a - b) for a, b in zip(appearance.fill, (248, 211, 140), strict=True)) <= 22

    # Compare against the former filled quadrilateral plus 6px and 4px dilation.
    full_mask = np.zeros(frame.shape[:2], np.uint8)
    cv2.fillConvexPoly(full_mask, box.points.astype(np.int32), 255)
    full_mask = cv2.dilate(full_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13)))
    full_mask = cv2.dilate(full_mask, np.ones((9, 9), np.uint8))
    whole_box = cv2.inpaint(frame, full_mask, 5, cv2.INPAINT_TELEA)
    glyph_only = frame.copy()
    assert erase_region(glyph_only, box, appearance)
    rectangle = np.any(whole_box != frame, axis=2)
    edited = np.any(glyph_only != frame, axis=2)
    assert np.count_nonzero(edited) < np.count_nonzero(rectangle) * 0.75
    np.testing.assert_array_equal(glyph_only[~(rectangle | original_mask)], frame[~(rectangle | original_mask)])
    old_error = np.abs(whole_box.astype(float) - clean)[rectangle].mean()
    new_error = np.abs(glyph_only.astype(float) - clean)[rectangle].mean()
    assert new_error < 0.75 * old_error
    assert np.count_nonzero(original_mask & ~edited) / np.count_nonzero(original_mask) < 0.20


def test_validated_clean_reference_restores_line_art_without_touching_surroundings() -> None:
    frame, clean, original_mask, box = _sample()
    appearance = inspect_region(frame, box)
    assert appearance is not None
    fixed = frame.copy()
    assert erase_region(fixed, box, appearance, clean_reference=clean)
    assert np.abs(fixed.astype(float) - clean)[original_mask].mean() < 5
    np.testing.assert_array_equal(fixed[~original_mask], frame[~original_mask])

    unrelated = np.full_like(clean, 230)
    fallback = frame.copy()
    assert erase_region(fallback, box, appearance, clean_reference=unrelated)
    baseline = frame.copy()
    assert erase_region(baseline, box, appearance)
    np.testing.assert_array_equal(fallback, baseline)

    dirty_reference = frame.copy()
    dirty_reference[original_mask & (np.indices(original_mask.shape)[1] < box.center[0])] = clean[
        original_mask & (np.indices(original_mask.shape)[1] < box.center[0])
    ]
    fallback = frame.copy()
    assert erase_region(fallback, box, appearance, clean_reference=dirty_reference)
    np.testing.assert_array_equal(fallback, baseline)


def test_flat_or_uncertain_region_is_left_alone() -> None:
    frame = np.full((120, 230, 3), 155, np.uint8)
    assert inspect_region(frame, _box(20, 20, 170, 60)) is None


def test_stable_layout_fits_on_perspective_plane_and_rejects_excessive_text() -> None:
    renderer = TextRenderer(fonts_dir=_FONTS, family=_FONT)
    reference = _box(45, 42, 145, 31)
    layout = renderer.prepare("请稍候。", reference)
    assert layout is not None
    assert layout.lines == ("请稍候。",)
    assert renderer.prepare("字" * 120, reference) is None
    assert renderer.prepare("测试", _box(40, 35, 8, 6)) is None
    frame = np.full((120, 250, 3), 32, np.uint8)
    skewed = TextBox(np.array([[45., 32.], [198., 51.], [193., 86.], [53., 72.]]))
    assert renderer.draw_layout(frame, skewed, layout)
    edited = np.any(frame != 32, axis=2).astype(np.uint8)
    bounds = np.zeros(frame.shape[:2], np.uint8)
    cv2.fillConvexPoly(bounds, skewed.points.astype(np.int32), 1)
    assert int(np.sum(edited & bounds)) > 100
    assert not np.any((edited > 0) & (bounds == 0))


def test_vertical_plaque_is_rendered_in_place() -> None:
    renderer = TextRenderer(fonts_dir=_FONTS, family=_FONT)
    reference = _box(25, 20, 24, 100)
    layout = renderer.prepare("使用方法", reference, vertical=True)
    assert layout is not None and layout.vertical
    frame = np.full((150, 90, 3), 32, np.uint8)
    assert renderer.draw_layout(frame, reference, layout)
    ys, xs = np.nonzero(np.any(frame != 32, axis=2))
    assert np.ptp(ys) > 2 * np.ptp(xs)
    assert min(xs) >= 25 and max(xs) <= 49


def test_replacement_is_atomic_for_uncertain_mask_and_invalid_destination() -> None:
    renderer = TextRenderer(fonts_dir=_FONTS, family=_FONT)
    frame, clean, mask, box = _sample()
    appearance = inspect_region(frame, box)
    assert appearance is not None
    layout = renderer.prepare("画面里的文字", box, appearance=appearance)
    assert layout is not None
    original = frame.copy()
    assert not renderer.replace(frame, box, _box(-20, 20, 120, 40), appearance, layout)
    np.testing.assert_array_equal(frame, original)
    blank = clean.copy()
    assert not renderer.replace(blank, box, box, appearance, layout)
    np.testing.assert_array_equal(blank, clean)

    assert renderer.replace(frame, box, box, appearance, layout, clean_reference=clean)
    assert np.any(frame[mask] != original[mask])
    np.testing.assert_array_equal(frame[:40], original[:40])


def test_antialiased_edges_of_unoutlined_sign_do_not_become_an_outline() -> None:
    image = Image.new("RGB", (330, 150), (174, 150, 123))
    font = ImageFont.truetype(str(_FONTS / f"{_FONT}.otf"), 33)
    draw = ImageDraw.Draw(image)
    pos = (40, 43)
    original = "ご使用の前に"
    draw.text(pos, original, font=font, fill=(38, 57, 69))
    x0, y0, x1, y1 = draw.textbbox(pos, original, font=font)
    target = np.array([[14., 39.], [350., 12.], [349., 138.], [16., 164.]], np.float32)
    perspective = cv2.getPerspectiveTransform(plane_corners(*image.size), target)
    frame = cv2.warpPerspective(np.asarray(image)[:, :, ::-1], perspective, (380, 180))
    glyph_box = _box(x0, y0, x1 - x0, y1 - y0).points.astype(np.float32)
    box = TextBox(cv2.perspectiveTransform(glyph_box[None], perspective)[0])
    appearance = inspect_region(frame, box)
    assert appearance is not None
    assert appearance.outline is None


def test_reference_is_aligned_for_small_camera_motion() -> None:
    frame, clean, source_glyphs, box = _sample()
    appearance = inspect_region(frame, box)
    assert appearance is not None
    reference = cv2.warpAffine(clean, np.array([[1, 0, 3], [0, 1, 0]], np.float32),
                               (frame.shape[1], frame.shape[0]), borderMode=cv2.BORDER_REFLECT)
    restored = frame.copy()
    assert erase_region(restored, box, appearance, clean_reference=reference)
    assert np.abs(restored.astype(float) - clean)[source_glyphs].mean() < 5
