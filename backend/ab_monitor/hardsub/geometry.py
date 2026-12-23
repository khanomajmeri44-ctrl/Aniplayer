"""Bound an OCR quadrilateral to a frame ROI and map a rectangular text plane."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .ocr import TextBox


@dataclass(frozen=True, slots=True)
class TextPlane:
    x: int
    y: int
    right: int
    bottom: int
    corners: np.ndarray

    def pixels(self, image: np.ndarray) -> np.ndarray:
        return image[self.y:self.bottom, self.x:self.right]

    def project(self, tile: np.ndarray) -> np.ndarray:
        import cv2

        height, width = tile.shape[:2]
        matrix = cv2.getPerspectiveTransform(plane_corners(width, height), self.corners)
        return np.asarray(cv2.warpPerspective(
            tile, matrix, (self.right - self.x, self.bottom - self.y),
            flags=cv2.INTER_LINEAR,
        ))

    def rectify(self, image: np.ndarray, width: int, height: int, *, margin: int) -> np.ndarray:
        import cv2

        matrix = cv2.getPerspectiveTransform(self.corners, plane_corners(width, height) + margin)
        return np.asarray(cv2.warpPerspective(
            self.pixels(image), matrix, (width + 2 * margin, height + 2 * margin),
            borderMode=cv2.BORDER_REPLICATE,
        ))


def plane_corners(width: int, height: int) -> np.ndarray:
    return np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], np.float32)


def text_plane(box: TextBox, image_shape: tuple[int, ...], *, margin: int = 0) -> TextPlane | None:
    import cv2

    points = np.asarray(box.points, dtype=np.float32)
    if points.shape != (4, 2) or not np.all(np.isfinite(points)) or not cv2.isContourConvex(points):
        return None
    height, width = image_shape[:2]
    raw_left, raw_top = np.floor(points.min(axis=0)).astype(int)
    raw_right, raw_bottom = np.ceil(points.max(axis=0)).astype(int)
    if raw_left < -2 or raw_top < -2 or raw_right > width + 1 or raw_bottom > height + 1:
        return None
    left, top = max(0, raw_left - margin), max(0, raw_top - margin)
    right, bottom = min(width, raw_right + 1 + margin), min(height, raw_bottom + 1 + margin)
    if not left < right or not top < bottom or cv2.contourArea(points) < 20:
        return None
    return TextPlane(left, top, right, bottom, np.asarray(points - np.array([left, top], np.float32)))
