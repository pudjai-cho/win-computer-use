"""Desktop/window screenshot capture, optional coordinate grid, cursor overlay, and frame diffing."""

from __future__ import annotations

import contextlib
import io
import threading
from collections.abc import Sequence
from typing import Any

import mss
import numpy as np
from PIL import Image, ImageDraw

from ..win32 import (
    VK_LBUTTON,
    VK_RBUTTON,
    get_cursor_pos,
    get_display_topology_key,
    is_mouse_button_down,
    screen_to_normalized,
)
from ..win32.geometry import resolve_capture_rect
from ..win32.overlay_capture import ScreenRect, capture_shield, get_visible_overlay_rects

_MSS_LOCAL = threading.local()


def _get_mss() -> Any:
    topo = get_display_topology_key()
    sct = getattr(_MSS_LOCAL, "sct", None)
    if sct is not None and getattr(_MSS_LOCAL, "topo", None) != topo:
        with contextlib.suppress(Exception):
            sct.close()
        sct = None
        _MSS_LOCAL.sct = None
    if sct is None:
        mss_cls = getattr(mss, "MSS", mss.mss)
        sct = mss_cls()
        _MSS_LOCAL.sct = sct
        _MSS_LOCAL.topo = topo
    return sct


def _grab_shot(rect: dict[str, int]) -> Any:
    sct = _get_mss()
    try:
        return sct.grab(rect)
    except Exception:
        with contextlib.suppress(Exception):
            sct.close()
        _MSS_LOCAL.sct = None
        return _get_mss().grab(rect)

__all__ = [
    "capture_screenshot",
    "draw_coordinate_grid",
    "draw_cursor_overlay",
    "grab_thumbnail",
    "resolve_capture_rect",
    "thumbnail_diff",
]


def draw_cursor_overlay(
    draw: ImageDraw.ImageDraw,
    rel_x: int,
    rel_y: int,
    scale: float = 1.0,
    left_down: bool = False,
    right_down: bool = False,
) -> None:
    """Draw a high-contrast cursor pointer and optional click ring onto an RGB image."""
    if left_down or right_down:
        radius = max(10, int(18 * scale))
        ring_color = (255, 59, 48) if left_down else (0, 122, 255)
        draw.ellipse(
            (rel_x - radius, rel_y - radius, rel_x + radius, rel_y + radius),
            outline=ring_color,
            width=max(2, int(3 * scale)),
        )
    s = max(0.65, scale)
    pts = [
        (rel_x, rel_y),
        (rel_x, rel_y + int(18 * s)),
        (rel_x + int(5 * s), rel_y + int(14 * s)),
        (rel_x + int(9 * s), rel_y + int(22 * s)),
        (rel_x + int(12 * s), rel_y + int(20 * s)),
        (rel_x + int(8 * s), rel_y + int(12 * s)),
        (rel_x + int(14 * s), rel_y + int(12 * s)),
    ]
    draw.polygon(pts, fill=(255, 255, 255), outline=(0, 0, 0))


def draw_coordinate_grid(
    img: Image.Image,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    step: int = 100,
) -> Image.Image:
    """Overlay subtle monitor-normalized 0..1000 grid lines and edge tick labels."""
    w, h = img.size
    span_x = max(1e-6, x1 - x0)
    span_y = max(1e-6, y1 - y0)

    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    line_col = (0, 212, 126, 95)
    bg_col = (0, 0, 0, 175)
    txt_col = (255, 255, 255, 240)

    first_x = int(x0 // step) * step
    if first_x < x0:
        first_x += step
    for gx in range(first_x, int(x1) + 1, step):
        if gx <= 0 or gx >= 1000:
            continue
        px = int(round(((gx - x0) / span_x) * (w - 1)))
        if 0 <= px < w:
            od.line([(px, 0), (px, h)], fill=line_col, width=1)
            label = str(gx)
            lw = len(label) * 6 + 6
            lx = max(0, min(w - lw, px - lw // 2))
            od.rectangle([lx, 1, lx + lw, 14], fill=bg_col)
            od.text((lx + 3, 2), label, fill=txt_col)

    first_y = int(y0 // step) * step
    if first_y < y0:
        first_y += step
    for gy in range(first_y, int(y1) + 1, step):
        if gy <= 0 or gy >= 1000:
            continue
        py = int(round(((gy - y0) / span_y) * (h - 1)))
        if 0 <= py < h:
            od.line([(0, py), (w, py)], fill=line_col, width=1)
            label = str(gy)
            lw = len(label) * 6 + 6
            ly = max(0, min(h - 13, py - 6))
            od.rectangle([1, ly, 1 + lw, ly + 13], fill=bg_col)
            od.text((4, ly + 1), label, fill=txt_col)

    return Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")


_OVERLAY_MASK_FALLBACK_RATIO = 0.85


def _compute_overlay_mask(
    rect: dict[str, int],
    xs: np.ndarray,
    ys: np.ndarray,
    overlay_rects: Sequence[ScreenRect],
    pad_px: int = 2,
) -> np.ndarray | None:
    if not overlay_rects or xs.size == 0 or ys.size == 0:
        return None
    sx = rect["left"] + xs
    sy = rect["top"] + ys
    mask = np.zeros((ys.size, xs.size), dtype=bool)
    for left, top, right, bottom in overlay_rects:
        xh = (sx >= (left - pad_px)) & (sx < (right + pad_px))
        yh = (sy >= (top - pad_px)) & (sy < (bottom + pad_px))
        if np.any(xh) and np.any(yh):
            mask |= np.outer(yh, xh)
    return mask if np.any(mask) else None


def _shot_to_gray(
    shot: Any,
    out_w: int,
    out_h: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    arr = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    ys = np.linspace(0, shot.height - 1, out_h, dtype=np.intp)
    xs = np.linspace(0, shot.width - 1, out_w, dtype=np.intp)
    sub = arr[np.ix_(ys, xs)]
    gray = (
        0.114 * sub[:, :, 0].astype(np.float32)
        + 0.587 * sub[:, :, 1].astype(np.float32)
        + 0.299 * sub[:, :, 2].astype(np.float32)
    ) / 255.0
    return gray, xs, ys


def grab_thumbnail(
    rect: dict[str, int],
    size: tuple[int, int] = (160, 90),
) -> np.ndarray:
    """Capture a tiny grayscale float32 thumbnail (0..1), masking visible overlay rects as NaN."""
    out_w, out_h = max(1, int(size[0])), max(1, int(size[1]))
    rects_before = get_visible_overlay_rects()
    if rects_before:
        xs_est = np.linspace(0, max(0, int(rect["width"]) - 1), out_w, dtype=np.intp)
        ys_est = np.linspace(0, max(0, int(rect["height"]) - 1), out_h, dtype=np.intp)
        pre_mask = _compute_overlay_mask(rect, xs_est, ys_est, rects_before)
        if pre_mask is not None and float(np.mean(pre_mask)) >= _OVERLAY_MASK_FALLBACK_RATIO:
            with capture_shield():
                shot = _grab_shot(rect)
            gray, _, _ = _shot_to_gray(shot, out_w, out_h)
            return gray

    shot = _grab_shot(rect)
    gray, xs, ys = _shot_to_gray(shot, out_w, out_h)
    rects_after = get_visible_overlay_rects()
    all_rects = (*rects_before, *rects_after) if (rects_before or rects_after) else ()
    if all_rects:
        mask = _compute_overlay_mask(rect, xs, ys, all_rects)
        if mask is not None:
            if float(np.mean(mask)) >= _OVERLAY_MASK_FALLBACK_RATIO:
                with capture_shield():
                    shot = _grab_shot(rect)
                gray, _, _ = _shot_to_gray(shot, out_w, out_h)
                return gray
            gray[mask] = np.nan
    return gray


def thumbnail_diff(a: np.ndarray, b: np.ndarray) -> float:
    """Return mean absolute difference in [0.0, 1.0] between two thumbnails (ignoring NaN masks)."""
    if a.shape != b.shape or a.size == 0:
        return 1.0
    diff = np.abs(a - b)
    valid = ~np.isnan(diff)
    if not np.any(valid):
        return 0.0
    return float(np.mean(diff[valid]))


def capture_screenshot(
    monitor: str = "active",
    draw_cursor: bool = True,
    max_width: int = 1280,
    jpeg_quality: int = 85,
    region: Sequence[float] | None = None,
    hwnd: int | None = None,
    window_only: bool = False,
    grid: bool = False,
) -> tuple[bytes, dict[str, Any]]:
    """Capture monitor, window, or normalized `[x, y, w, h]` region crop as JPEG."""
    mon, capture_rect, win_info = resolve_capture_rect(
        monitor=monitor, hwnd=hwnd, window_only=window_only, region=region
    )

    cx, cy = get_cursor_pos()
    with capture_shield():
        shot = _grab_shot(capture_rect)
    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")

    if draw_cursor:
        rel_x = cx - capture_rect["left"]
        rel_y = cy - capture_rect["top"]
        if 0 <= rel_x < capture_rect["width"] and 0 <= rel_y < capture_rect["height"]:
            draw = ImageDraw.Draw(img)
            draw_cursor_overlay(
                draw,
                rel_x,
                rel_y,
                scale=1.2,
                left_down=is_mouse_button_down(VK_LBUTTON),
                right_down=is_mouse_button_down(VK_RBUTTON),
            )

    orig_w, orig_h = img.size
    if max_width > 0 and orig_w > max_width:
        ratio = max_width / float(orig_w)
        img = img.resize((max_width, max(1, int(round(orig_h * ratio)))), Image.Resampling.BILINEAR)

    x0, y0 = screen_to_normalized(capture_rect["left"], capture_rect["top"], mon)
    x1, y1 = screen_to_normalized(
        capture_rect["left"] + capture_rect["width"] - 1,
        capture_rect["top"] + capture_rect["height"] - 1,
        mon,
    )
    if grid:
        img = draw_coordinate_grid(img, x0, y0, x1, y1, step=100)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=jpeg_quality, optimize=False)
    nx, ny = screen_to_normalized(cx, cy, mon)
    meta: dict[str, Any] = {
        "monitor": mon,
        "image_size": {"width": img.size[0], "height": img.size[1]},
        "coordinate_space": "normalized_0_1000",
        "cursor_screen": {"x": cx, "y": cy},
        "cursor_normalized": {"x": nx, "y": ny},
        "active_window": win_info,
    }
    if region is not None:
        meta["region_normalized"] = [float(v) for v in region]
        meta["region_screen"] = capture_rect
    elif hwnd or window_only:
        meta["window_rect_screen"] = capture_rect
        meta["window_rect_normalized"] = [x0, y0, round(x1 - x0, 1), round(y1 - y0, 1)]
    if grid:
        meta["grid"] = True
    return buf.getvalue(), meta
