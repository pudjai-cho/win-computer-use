"""Desktop/window screenshot capture, optional coordinate grid, cursor overlay, and frame diffing."""

from __future__ import annotations

from collections.abc import Sequence
import io
from typing import Any

import mss
import numpy as np
from PIL import Image, ImageDraw

from ..win32 import (
    VK_LBUTTON,
    VK_RBUTTON,
    get_cursor_pos,
    get_foreground_window_info,
    get_window_rect,
    is_mouse_button_down,
    region_normalized_to_screen,
    resolve_monitor,
    screen_to_normalized,
)


def _clamp_rect_to_monitor(rect: dict[str, int], mon: dict[str, int]) -> dict[str, int] | None:
    ml, mt = int(mon["left"]), int(mon["top"])
    mr, mb = ml + int(mon["width"]), mt + int(mon["height"])
    left = max(ml, int(rect["left"]))
    top = max(mt, int(rect["top"]))
    right = min(mr, int(rect["left"]) + int(rect["width"]))
    bottom = min(mb, int(rect["top"]) + int(rect["height"]))
    if right <= left or bottom <= top:
        return None
    return {"left": left, "top": top, "width": right - left, "height": bottom - top}


def resolve_capture_rect(
    monitor: str = "active",
    hwnd: int | None = None,
    window_only: bool = False,
    region: Sequence[float] | None = None,
) -> tuple[dict[str, Any], dict[str, int], dict[str, Any] | None]:
    """Resolve `(monitor_info, capture_rect, window_info)` clamped to monitor bounds."""
    mon = resolve_monitor(monitor)
    fg = get_foreground_window_info()

    if region is not None:
        return mon, region_normalized_to_screen(region, mon), fg

    if hwnd or window_only:
        target_hwnd = int(hwnd) if hwnd else (int(fg["hwnd"]) if fg else 0)
        if target_hwnd:
            wrect = get_window_rect(target_hwnd)
            if wrect is not None:
                clamped = _clamp_rect_to_monitor(wrect, mon)
                if clamped is not None:
                    win_info = fg if (fg and int(fg["hwnd"]) == target_hwnd) else {"hwnd": target_hwnd, "rect": wrect}
                    return mon, clamped, win_info

    full_rect = {
        "left": int(mon["left"]),
        "top": int(mon["top"]),
        "width": int(mon["width"]),
        "height": int(mon["height"]),
    }
    return mon, full_rect, fg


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


def grab_thumbnail(
    rect: dict[str, int],
    size: tuple[int, int] = (160, 90),
) -> np.ndarray:
    """Capture a tiny grayscale float32 thumbnail (0..1) for fast screen-change detection."""
    mss_cls = getattr(mss, "MSS", mss.mss)
    with mss_cls() as sct:
        shot = sct.grab(rect)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    thumb = img.convert("L").resize(size, Image.Resampling.BILINEAR)
    return np.asarray(thumb, dtype=np.float32) / 255.0


def thumbnail_diff(a: np.ndarray, b: np.ndarray) -> float:
    """Return mean absolute difference in [0.0, 1.0] between two thumbnails."""
    if a.shape != b.shape or a.size == 0:
        return 1.0
    return float(np.mean(np.abs(a - b)))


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
    mss_cls = getattr(mss, "MSS", mss.mss)
    with mss_cls() as sct:
        shot = sct.grab(capture_rect)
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
    img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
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
