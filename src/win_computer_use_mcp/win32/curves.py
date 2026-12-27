"""Pure-math curve and path sampling utilities (polyline, Catmull-Rom spline, Bézier, arc)."""

from __future__ import annotations

import math
from collections.abc import Sequence

CURVE_TYPES = frozenset({"spline", "polyline", "bezier", "arc"})
MAX_CONTROL_POINTS = 500
MIN_AUTO_STEPS = 16
MAX_AUTO_STEPS = 360
MAX_EXPLICIT_STEPS = 1000

_EPS = 1e-9
_DUP_EPS = 1e-6


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _cumulative_lengths(pts: Sequence[tuple[float, float]]) -> list[float]:
    cum = [0.0]
    total = 0.0
    for i in range(1, len(pts)):
        total += _dist(pts[i - 1], pts[i])
        cum.append(total)
    return cum


def _auto_step_count(arc_length: float, steps: int | None) -> int:
    if steps is not None:
        return max(2, min(MAX_EXPLICIT_STEPS, int(steps)))
    return max(MIN_AUTO_STEPS, min(MAX_AUTO_STEPS, round(arc_length / 4.0)))


def _resample_by_arc_length(
    dense: Sequence[tuple[float, float]],
    num_steps: int,
) -> list[tuple[float, float]]:
    """Resample `dense` into `num_steps` evenly spaced points preserving exact endpoints."""
    if not dense:
        return []
    if len(dense) == 1:
        return [dense[0], dense[0]]
    cum = _cumulative_lengths(dense)
    total = cum[-1]
    if total < _EPS or num_steps <= 2:
        return [dense[0], dense[-1]]

    out: list[tuple[float, float]] = [dense[0]]
    j = 0
    last_idx = len(dense) - 1
    for i in range(1, num_steps - 1):
        target = total * (i / (num_steps - 1))
        while j + 1 < last_idx and cum[j + 1] < target:
            j += 1
        seg_start = cum[j]
        seg_len = cum[j + 1] - seg_start
        if seg_len < _EPS:
            out.append(dense[j])
        else:
            t = (target - seg_start) / seg_len
            p0, p1 = dense[j], dense[j + 1]
            out.append((p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t))
    out.append(dense[-1])
    return out


def _dedup_consecutive(
    pts: Sequence[tuple[float, float]],
    *,
    closed: bool = False,
) -> list[tuple[float, float]]:
    if not pts:
        return []
    cleaned: list[tuple[float, float]] = [pts[0]]
    for pt in pts[1:]:
        if _dist(pt, cleaned[-1]) >= _DUP_EPS:
            cleaned.append(pt)
    if closed and len(cleaned) >= 2 and _dist(cleaned[-1], cleaned[0]) < _DUP_EPS:
        cleaned.pop()
    return cleaned


def _catmull_rom_point(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    t: float,
    t0: float,
    t1: float,
    t2: float,
    t3: float,
) -> tuple[float, float]:
    """Evaluate one Barry-Goldman centripetal Catmull-Rom point for `t` in `[t1, t2]`."""
    d10 = t1 - t0
    d21 = t2 - t1
    d32 = t3 - t2
    d20 = t2 - t0
    d31 = t3 - t1
    if min(abs(d10), abs(d21), abs(d32), abs(d20), abs(d31)) < _EPS:
        u = 0.0 if abs(d21) < _EPS else (t - t1) / d21
        return (p1[0] + (p2[0] - p1[0]) * u, p1[1] + (p2[1] - p1[1]) * u)

    a1x = ((t1 - t) / d10) * p0[0] + ((t - t0) / d10) * p1[0]
    a1y = ((t1 - t) / d10) * p0[1] + ((t - t0) / d10) * p1[1]
    a2x = ((t2 - t) / d21) * p1[0] + ((t - t1) / d21) * p2[0]
    a2y = ((t2 - t) / d21) * p1[1] + ((t - t1) / d21) * p2[1]
    a3x = ((t3 - t) / d32) * p2[0] + ((t - t2) / d32) * p3[0]
    a3y = ((t3 - t) / d32) * p2[1] + ((t - t2) / d32) * p3[1]

    b1x = ((t2 - t) / d20) * a1x + ((t - t0) / d20) * a2x
    b1y = ((t2 - t) / d20) * a1y + ((t - t0) / d20) * a2y
    b2x = ((t3 - t) / d31) * a2x + ((t - t1) / d31) * a3x
    b2y = ((t3 - t) / d31) * a2y + ((t - t1) / d31) * a3y

    cx = ((t2 - t) / d21) * b1x + ((t - t1) / d21) * b2x
    cy = ((t2 - t) / d21) * b1y + ((t - t1) / d21) * b2y
    return (cx, cy)


def _de_casteljau(pts: Sequence[tuple[float, float]], t: float) -> tuple[float, float]:
    """Evaluate a Bézier curve of any degree >= 1 at parameter `t` in `[0, 1]`."""
    work = list(pts)
    omt = 1.0 - t
    n = len(work)
    for r in range(1, n):
        for i in range(n - r):
            work[i] = (
                omt * work[i][0] + t * work[i + 1][0],
                omt * work[i][1] + t * work[i + 1][1],
            )
    return work[0]


def sample_polyline(
    points: Sequence[tuple[float, float]],
    *,
    closed: bool = False,
    steps: int | None = None,
) -> list[tuple[float, float]]:
    """Sample straight segments through `points`, preserving every original waypoint exact."""
    if len(points) < 2:
        raise ValueError("polyline requires at least 2 points")
    pts = [(float(x), float(y)) for x, y in points]
    if closed and _dist(pts[-1], pts[0]) >= _DUP_EPS:
        pts.append(pts[0])

    seg_lens = [_dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    total_len = sum(seg_lens)
    total_steps = _auto_step_count(total_len, steps)
    if total_len < _EPS:
        return [pts[0], pts[-1]]

    out: list[tuple[float, float]] = [pts[0]]
    remaining_budget = max(len(seg_lens), total_steps - 1)
    for idx, seg_len in enumerate(seg_lens):
        p0, p1 = pts[idx], pts[idx + 1]
        if idx == len(seg_lens) - 1:
            seg_steps = max(1, remaining_budget)
        else:
            seg_steps = max(1, round((total_steps - 1) * (seg_len / total_len)))
        remaining_budget -= seg_steps
        for s in range(1, seg_steps):
            t = s / seg_steps
            out.append((p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t))
        out.append(p1)
    return out


def sample_spline(
    points: Sequence[tuple[float, float]],
    *,
    closed: bool = False,
    steps: int | None = None,
) -> list[tuple[float, float]]:
    """Sample a centripetal Catmull-Rom spline passing smoothly through all waypoints."""
    if len(points) < 2:
        raise ValueError("spline requires at least 2 points")
    raw = [(float(x), float(y)) for x, y in points]
    pts = _dedup_consecutive(raw, closed=closed)
    if len(pts) < 2:
        return [raw[0], raw[0]]
    if len(pts) == 2:
        return sample_polyline(pts, closed=closed, steps=steps)

    n = len(pts)
    quads: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    if closed:
        for i in range(n):
            quads.append((pts[(i - 1) % n], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]))
    else:
        p_start = (2.0 * pts[0][0] - pts[1][0], 2.0 * pts[0][1] - pts[1][1])
        p_end = (2.0 * pts[-1][0] - pts[-2][0], 2.0 * pts[-1][1] - pts[-2][1])
        ext = [p_start, *pts, p_end]
        for i in range(n - 1):
            quads.append((ext[i], ext[i + 1], ext[i + 2], ext[i + 3]))

    dense_segs: list[list[tuple[float, float]]] = []
    seg_lens: list[float] = []
    subdivs = 32
    for p0, p1, p2, p3 in quads:
        t0 = 0.0
        t1 = t0 + max(_dist(p0, p1), _DUP_EPS) ** 0.5
        t2 = t1 + max(_dist(p1, p2), _DUP_EPS) ** 0.5
        t3 = t2 + max(_dist(p2, p3), _DUP_EPS) ** 0.5
        seg: list[tuple[float, float]] = [p1]
        for s in range(1, subdivs):
            t = t1 + (t2 - t1) * (s / subdivs)
            seg.append(_catmull_rom_point(p0, p1, p2, p3, t, t0, t1, t2, t3))
        seg.append(p2)
        dense_segs.append(seg)
        seg_lens.append(_cumulative_lengths(seg)[-1])

    total_len = sum(seg_lens)
    total_steps = _auto_step_count(total_len, steps)
    if total_len < _EPS:
        return [pts[0], pts[-1]]

    out: list[tuple[float, float]] = [dense_segs[0][0]]
    remaining_intervals = max(len(dense_segs), total_steps - 1)
    for idx, (seg, seg_len) in enumerate(zip(dense_segs, seg_lens, strict=True)):
        if idx == len(dense_segs) - 1:
            intervals = max(1, remaining_intervals)
        else:
            intervals = max(1, round((total_steps - 1) * (seg_len / total_len)))
        remaining_intervals -= intervals
        resampled = _resample_by_arc_length(seg, intervals + 1)
        out.extend(resampled[1:])
    return out


def sample_bezier(
    points: Sequence[tuple[float, float]],
    *,
    closed: bool = False,
    steps: int | None = None,
) -> list[tuple[float, float]]:
    """Sample a Bézier curve of any degree >= 1 using De Casteljau's algorithm."""
    if len(points) < 2:
        raise ValueError("bezier requires at least 2 control points")
    pts = [(float(x), float(y)) for x, y in points]
    poly_len = sum(_dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))
    if steps is not None:
        dense_n = max(64, min(MAX_EXPLICIT_STEPS * 4, int(steps) * 4))
    else:
        dense_n = max(64, min(MAX_AUTO_STEPS * 4, round(poly_len)))
    dense = [_de_casteljau(pts, i / (dense_n - 1)) for i in range(dense_n)]
    total_len = _cumulative_lengths(dense)[-1]
    target_steps = _auto_step_count(total_len, steps)
    out = _resample_by_arc_length(dense, target_steps)

    if closed and _dist(pts[-1], pts[0]) >= _DUP_EPS:
        close_len = _dist(pts[-1], pts[0])
        close_steps = max(2, round(target_steps * (close_len / max(total_len, _EPS))))
        close_seg = sample_polyline([pts[-1], pts[0]], closed=False, steps=close_steps)
        out.extend(close_seg[1:])
    return out


def sample_arc(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    *,
    start_angle_deg: float = 0.0,
    end_angle_deg: float = 360.0,
    steps: int | None = None,
) -> list[tuple[float, float]]:
    """Sample a circle or ellipse arc in screen coordinates (0°=+X right, 90°=+Y down, +sweep=CW)."""
    cx_f, cy_f, rx_f, ry_f = float(cx), float(cy), float(rx), float(ry)
    if rx_f <= 0.0 or ry_f <= 0.0:
        raise ValueError("arc radii must be positive")
    sweep_deg = float(end_angle_deg) - float(start_angle_deg)
    if abs(sweep_deg) < _DUP_EPS:
        raise ValueError("arc sweep angle must be non-zero")

    dense_n = max(128, round(abs(sweep_deg) * 2.0))
    start_rad = math.radians(float(start_angle_deg))
    sweep_rad = math.radians(sweep_deg)
    dense = [
        (
            cx_f + rx_f * math.cos(start_rad + sweep_rad * (i / (dense_n - 1))),
            cy_f + ry_f * math.sin(start_rad + sweep_rad * (i / (dense_n - 1))),
        )
        for i in range(dense_n)
    ]
    total_len = _cumulative_lengths(dense)[-1]
    target_steps = _auto_step_count(total_len, steps)
    return _resample_by_arc_length(dense, target_steps)


def finalize_pixel_path(
    samples: Sequence[tuple[float, float]],
    *,
    bounds: tuple[int, int, int, int] | None = None,
) -> list[tuple[int, int]]:
    """Round floats to integer screen pixels, optionally clamp to bounds, and dedup consecutive repeats."""
    if not samples:
        return []
    out: list[tuple[int, int]] = []
    for x, y in samples:
        px = int(round(x))
        py = int(round(y))
        if bounds is not None:
            left, top, right, bottom = bounds
            px = max(left, min(right, px))
            py = max(top, min(bottom, py))
        pt = (px, py)
        if not out or pt != out[-1]:
            out.append(pt)
    return out
