"""LED strip layout around the TV and the matching sampling zones.

The perimeter is walked clockwise from the top-left corner (as seen from the sofa):
top (left→right), right (top→bottom), bottom (right→left), left (bottom→top).
`start`, `clockwise` and `offset` say where LED 1 of the strip sits on that walk.
Same model as the Android probe (probe/.../core/LedLayout.kt).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

CORNERS = ("top-left", "top-right", "bottom-right", "bottom-left")
SIDES = ("top", "right", "bottom", "left")

BALANCE_MIN, BALANCE_MAX = -1.0, 1.0
BALANCE_STEP = 0.02  # 100 steps from -1 to 1


def balance_weights(heights: np.ndarray, balance: float) -> np.ndarray:
    """Brightness factor (0..1) of every LED for the top/bottom balance.

    `heights` is 0 at the top edge of the TV and 1 at the bottom edge. Balance 0: all LEDs the same. Balance 1: the top
    edge keeps its full brightness, the bottom edge goes dark (100 % top, 0 % bottom); in between, along the sides, the
    brightness changes in a straight line. Balance -1 is the other way round. A value outside -1..1 counts as the limit.
    """
    b = float(np.clip(balance, BALANCE_MIN, BALANCE_MAX))
    y = np.clip(np.asarray(heights, dtype=np.float64), 0.0, 1.0)
    return np.clip(1.0 - max(b, 0.0) * y - max(-b, 0.0) * (1.0 - y), 0.0, 1.0)


@dataclass(frozen=True)
class LedLayout:
    top: int
    right: int
    bottom: int
    left: int
    start: str = "bottom-left"
    clockwise: bool = True
    offset: int = 0

    def __post_init__(self) -> None:
        if self.start not in CORNERS:
            raise ValueError(f"unknown start corner {self.start!r}")
        if min(self.top, self.right, self.bottom, self.left) < 0:
            raise ValueError("LED counts must not be negative")

    @property
    def count(self) -> int:
        return self.top + self.right + self.bottom + self.left

    def perimeter_index(self, led: int) -> int:
        n = self.count
        if n <= 0:
            raise ValueError("layout has no LEDs")
        s = {
            "top-left": 0,
            "top-right": self.top,
            "bottom-right": self.top + self.right,
            "bottom-left": self.top + self.right + self.bottom,
        }[self.start]
        p = s + self.offset + led if self.clockwise else s - 1 - self.offset - led
        return p % n

    def led_to_zone(self) -> np.ndarray:
        """Perimeter zone index for every strip LED."""
        return np.array([self.perimeter_index(i) for i in range(self.count)], dtype=np.int64)

    def perimeter_heights(self) -> np.ndarray:
        """Vertical position of every perimeter zone: 0 at the top edge of the TV, 1 at the bottom edge.

        The top row is 0, the bottom row is 1, the zones of the sides run in a straight line in between.
        """
        out = np.zeros(self.count, dtype=np.float64)
        for p in range(self.count):
            if p < self.top:
                out[p] = 0.0
            elif p < self.top + self.right:
                out[p] = (p - self.top + 0.5) / self.right  # right side: top → bottom
            elif p < self.top + self.right + self.bottom:
                out[p] = 1.0
            else:
                out[p] = 1.0 - (p - self.top - self.right - self.bottom + 0.5) / self.left  # left side: bottom → top
        return out

    def led_heights(self) -> np.ndarray:
        """Vertical position (0 top … 1 bottom) of every strip LED."""
        if self.count == 0:
            return np.zeros(0, dtype=np.float64)
        return self.perimeter_heights()[self.led_to_zone()]

    def side_of(self, perimeter_index: int) -> str:
        if perimeter_index < self.top:
            return "top"
        if perimeter_index < self.top + self.right:
            return "right"
        if perimeter_index < self.top + self.right + self.bottom:
            return "bottom"
        return "left"

    def zones(
        self,
        width: int,
        height: int,
        depth_percent: float,
        active: tuple[int, int, int, int] | None = None,
        inset_percent: float = 0.0,
    ) -> np.ndarray:
        """Sampling rectangles (x0, y0, x1, y1), end-exclusive, in perimeter order.

        `active` limits the zones to the visible picture (letterbox/pillarbox),
        `inset_percent` skips a thin margin at the border (bezel, glare).
        """
        x0, y0, x1, y1 = active if active is not None else (0, 0, width, height)
        ix = int(round((x1 - x0) * inset_percent / 100.0))
        iy = int(round((y1 - y0) * inset_percent / 100.0))
        x0, x1, y0, y1 = x0 + ix, x1 - ix, y0 + iy, y1 - iy
        x1, y1 = max(x1, x0 + 1), max(y1, y0 + 1)
        aw, ah = x1 - x0, y1 - y0
        d = max(1, min(int(round(ah * depth_percent / 100.0)), ah, aw))

        def span(length: int, i: int, n: int) -> tuple[int, int]:
            s = length * i // n
            return s, max(length * (i + 1) // n, s + 1)

        out: list[tuple[int, int, int, int]] = []
        for i in range(self.top):
            s, e = span(aw, i, self.top)
            out.append((x0 + s, y0, x0 + e, y0 + d))
        for i in range(self.right):
            s, e = span(ah, i, self.right)
            out.append((x1 - d, y0 + s, x1, y0 + e))
        for i in range(self.bottom):
            s, e = span(aw, i, self.bottom)
            out.append((x1 - e, y1 - d, x1 - s, y1))
        for i in range(self.left):
            s, e = span(ah, i, self.left)
            out.append((x0, y1 - e, x0 + d, y1 - s))
        z = np.array(out, dtype=np.int64).reshape(-1, 4)
        z[:, [0, 2]] = np.clip(z[:, [0, 2]], 0, width)
        z[:, [1, 3]] = np.clip(z[:, [1, 3]], 0, height)
        return z
