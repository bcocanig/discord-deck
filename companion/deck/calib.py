"""Touch calibration: an affine map from raw XPT2046 readings to screen pixels.

    sx = a*rx + b*ry + c
    sy = d*rx + e*ry + f

Fitted by least squares from 5 taps, so it also absorbs axis swaps and mirroring
from the panel's orientation.
"""

import json
import os

TARGETS = [(32, 24), (296, 24), (296, 216), (32, 216), (164, 120)]


def _solve3(m, v):
    """Solve a 3x3 linear system by Gaussian elimination with partial pivoting."""
    a = [row[:] + [v[i]] for i, row in enumerate(m)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-9:
            raise ValueError("calibration points are degenerate")
        a[col], a[piv] = a[piv], a[col]
        for r in range(3):
            if r != col:
                f = a[r][col] / a[col][col]
                for k in range(col, 4):
                    a[r][k] -= f * a[col][k]
    return [a[i][3] / a[i][i] for i in range(3)]


def fit(raw_points, screen_points):
    m = [[0.0] * 3 for _ in range(3)]
    vx, vy = [0.0] * 3, [0.0] * 3
    for (rx, ry), (sx, sy) in zip(raw_points, screen_points):
        row = (rx, ry, 1.0)
        for i in range(3):
            for j in range(3):
                m[i][j] += row[i] * row[j]
            vx[i] += row[i] * sx
            vy[i] += row[i] * sy
    return _solve3(m, vx) + _solve3(m, vy)


def residual(cal, raw_points, screen_points):
    """Worst distance, in pixels, between a target and where its tap maps to."""
    worst = 0.0
    for (rx, ry), (sx, sy) in zip(raw_points, screen_points):
        mx, my = apply(cal, rx, ry, clamp=False)
        worst = max(worst, ((mx - sx) ** 2 + (my - sy) ** 2) ** 0.5)
    return worst


def apply(cal, rx, ry, w=320, h=240, clamp=True):
    a, b, c, d, e, f = cal
    x, y = a * rx + b * ry + c, d * rx + e * ry + f
    if clamp:
        x, y = min(max(x, 0), w - 1), min(max(y, 0), h - 1)
    return x, y


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        cal = data["affine"]
        return cal if len(cal) == 6 else None
    except (OSError, ValueError, KeyError):
        return None


def save(path, cal, madctl):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"affine": cal, "madctl": madctl}, fh, indent=2)
