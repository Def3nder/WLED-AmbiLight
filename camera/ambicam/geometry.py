"""Perspective correction: the four screen corners in the camera image become a flat 16:9 picture."""

from __future__ import annotations

import cv2
import numpy as np

RECT_W, RECT_H = 192, 108


def order_corners(pts) -> np.ndarray:
    """Sort four points as top-left, top-right, bottom-right, bottom-left."""
    p = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = p.sum(axis=1)
    d = p[:, 1] - p[:, 0]
    return np.array([p[np.argmin(s)], p[np.argmin(d)], p[np.argmax(s)], p[np.argmax(d)]], dtype=np.float32)


def homography(corners, size=(RECT_W, RECT_H), oversample: int = 2) -> np.ndarray:
    w, h = size[0] * oversample, size[1] * oversample
    src = np.asarray(corners, dtype=np.float32).reshape(4, 2)
    dst = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    return cv2.getPerspectiveTransform(src, dst)


def rectify(frame: np.ndarray, matrix: np.ndarray, size=(RECT_W, RECT_H), oversample: int = 2) -> np.ndarray:
    """Warp the screen to a flat picture; warping at 2× and area-downscaling avoids aliasing."""
    big = cv2.warpPerspective(frame, matrix, (size[0] * oversample, size[1] * oversample), flags=cv2.INTER_LINEAR)
    if oversample == 1:
        return big
    return cv2.resize(big, size, interpolation=cv2.INTER_AREA)


def detect_screen(frame: np.ndarray, min_area_fraction: float = 0.01) -> np.ndarray | None:
    """Find the bright screen while the TV shows a white (or very bright) picture.

    Returns ordered corners or None. Works best in a dim room.
    """
    gray = _gray(frame)
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    quads = _plausible_quads(mask, min_area_fraction, largest_only=True)
    return refine_corners(gray, quads[0][1]) if quads else None


def detect_white_screen(frame: np.ndarray, min_contrast: float = 40.0,
                        min_level: float = 60.0) -> tuple[np.ndarray, float, float] | None:
    """The screen while the TV shows 100 % white and the camera exposes short: a bright 16:9 area on dark.

    At a short exposure the room is nearly black and only the lit panel remains, so the bright area is the
    screen. Besides the shape it must stand out from its surroundings (`min_contrast` gray levels) and be
    clearly lit itself (`min_level`), otherwise a dark frame's noise could pass for a screen.
    Returns (corners, mean inside, mean around it) or None.
    """
    gray = _gray(frame)
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    quads = _plausible_quads(mask, 0.003, largest_only=True)
    if not quads:
        return None
    quad = quads[0][1]
    inner = np.zeros(gray.shape, np.uint8)
    cv2.fillPoly(inner, [quad.astype(np.int32)], 255)
    width = float(np.linalg.norm(quad[1] - quad[0]))
    k = max(3, int(width * 0.03))
    core = cv2.erode(inner, np.ones((k, k), np.uint8))                    # without the blurred rim
    ring = cv2.dilate(inner, np.ones((4 * k + 1, 4 * k + 1), np.uint8))
    ring = cv2.subtract(ring, cv2.dilate(inner, np.ones((2 * k + 1, 2 * k + 1), np.uint8)))  # a band around the screen
    if not core.any() or not ring.any():
        return None
    inside, around = float(gray[core > 0].mean()), float(gray[ring > 0].mean())
    if inside < min_level or inside - around < min_contrast:
        return None
    return refine_corners(gray, quad), inside, around


def detect_dark_candidates(frame: np.ndarray, min_area_fraction: float = 0.003) -> list[np.ndarray]:
    """All plausible dark 16:9 quadrilaterals, largest first: a switched-off TV in front of a lighter wall.

    Several thresholds are tried, because the black glass is much darker than anything else
    only when the room is lit; speakers, frames and windows fail the 16:9/right-angle test.
    """
    gray = _gray(frame)
    found: list[tuple[float, np.ndarray]] = []
    for threshold in (25, 40, 60, 80):
        mask = (gray < threshold).astype(np.uint8) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))  # cables, wall mounts
        for area, quad in _plausible_quads(mask, min_area_fraction):
            if all(np.abs(quad - q).max() > 6 for _, q in found):  # same TV at another threshold
                found.append((area, quad))
    found.sort(key=lambda aq: -aq[0])
    return [refine_corners(gray, q) for _, q in found]


def detect_dark_screen(frame: np.ndarray, min_area_fraction: float = 0.003) -> np.ndarray | None:
    candidates = detect_dark_candidates(frame, min_area_fraction)
    return candidates[0] if candidates else None


def detect_screen_auto(frame: np.ndarray) -> tuple[np.ndarray, str] | tuple[None, None]:
    """TV showing a bright picture, otherwise TV switched off. Returns (corners, method)."""
    corners = detect_screen(frame)
    if corners is not None:
        return corners, "hell"
    corners = detect_dark_screen(frame)
    if corners is not None:
        return corners, "dunkel"
    return None, None


def detect_screen_from_difference(white_frame: np.ndarray, black_frame: np.ndarray,
                                  min_area_fraction: float = 0.003) -> np.ndarray | None:
    """Screen = what changes between a white and a black test picture. Independent of room and light."""
    diff = cv2.absdiff(_gray(white_frame), _gray(black_frame))
    _, mask = cv2.threshold(diff, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    quads = _plausible_quads(mask, min_area_fraction, largest_only=True)
    return refine_corners(diff, quads[0][1]) if quads else None


def refine_corners(gray: np.ndarray, corners: np.ndarray, max_shift: float = 4.0) -> np.ndarray:
    """Sub-pixel corners; a corner that would move further than `max_shift` keeps its first estimate."""
    start = np.asarray(corners, dtype=np.float32).reshape(-1, 1, 2)
    refined = cv2.cornerSubPix(gray, start.copy(), (5, 5), (-1, -1),
                               (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.01))
    shift = np.linalg.norm(refined - start, axis=2).ravel()
    out = np.where((shift <= max_shift)[:, None], refined.reshape(4, 2), start.reshape(4, 2))
    return out.astype(np.float32)


def _gray(frame: np.ndarray) -> np.ndarray:
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
    return cv2.GaussianBlur(g, (5, 5), 0)


def _plausible_quads(mask: np.ndarray, min_area_fraction: float,
                     largest_only: bool = False) -> list[tuple[float, np.ndarray]]:
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    h, w = mask.shape[:2]
    min_area, max_area = min_area_fraction * w * h, 0.7 * w * h

    def inside(c) -> bool:
        # the TV is fully in view: regions touching the image border are wall, floor or ceiling
        x, y, cw, ch = cv2.boundingRect(c)
        return x > 2 and y > 2 and x + cw < w - 2 and y + ch < h - 2

    contours = sorted((c for c in contours if min_area <= cv2.contourArea(c) <= max_area and inside(c)),
                      key=cv2.contourArea, reverse=True)
    if largest_only:
        contours = contours[:1]
    out = []
    for c in contours:
        area = cv2.contourArea(c)
        peri = cv2.arcLength(c, True)
        for eps in (0.01, 0.02, 0.03, 0.05):
            approx = cv2.approxPolyDP(c, eps * peri, True)
            if len(approx) == 4 and cv2.isContourConvex(approx):
                quad = order_corners(approx)
                if plausible_screen(quad, area):
                    out.append((area, quad))
                break
    return out


def plausible_screen(quad: np.ndarray, contour_area: float | None = None) -> bool:
    """Roughly 16:9, corners near 90°, and (if given) the bright area fills the quad."""
    q = np.asarray(quad, dtype=np.float64)
    top, right = np.linalg.norm(q[1] - q[0]), np.linalg.norm(q[2] - q[1])
    bottom, left = np.linalg.norm(q[2] - q[3]), np.linalg.norm(q[3] - q[0])
    aspect = (top + bottom) / max(left + right, 1e-6)
    if not 1.3 < aspect < 2.3:
        return False
    for i in range(4):
        a, b = q[i - 1] - q[i], q[(i + 1) % 4] - q[i]
        cos = abs(a @ b) / max(np.linalg.norm(a) * np.linalg.norm(b), 1e-6)
        if cos > 0.35:  # more than ~20° away from a right angle
            return False
    if contour_area is not None:
        quad_area = cv2.contourArea(q.astype(np.float32))
        if quad_area <= 0 or contour_area / quad_area < 0.9:
            return False
    return True


def default_corners(width: int, height: int) -> np.ndarray:
    """A centred guess (TV ≈ a quarter of the image width) until the user calibrates."""
    w, h = width * 0.25, width * 0.25 * 9 / 16
    cx, cy = width / 2, height / 2
    return np.array([[cx - w / 2, cy - h / 2], [cx + w / 2, cy - h / 2], [cx + w / 2, cy + h / 2], [cx - w / 2, cy + h / 2]], dtype=np.float32)
