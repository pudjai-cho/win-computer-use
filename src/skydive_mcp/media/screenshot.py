"""Desktop screenshot capture (with optional zoomed native-res region crop) and cursor overlay."""

from __future__ import annotations

from collections.abc import Sequence
import io
from typing import Any

import mss
from PIL import Image, ImageDraw

from ..win32 import (
    VK_LBUTTON,
    VK_RBUTTON,
    get_cursor_pos,
    get_foreground_window_info,
    is_mouse_button_down,
    region_normalized_to_screen,
    resolve_monitor,
    screen_to_normalized,
)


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


def capture_screenshot(
    monitor: str = "active",
    draw_cursor: bool = True,
    max_width: int = 1280,
    jpeg_quality: int = 85,
    region: Sequence[float] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Capture full monitor or normalized `[x, y, width, height]` region crop as JPEG."""
    mon = resolve_monitor(monitor)
    capture_rect = (
        region_normalized_to_screen(region, mon)
        if region is not None
        else {
            "left": mon["left"],
            "top": mon["top"],
            "width": mon["width"],
            "height": mon["height"],
        }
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

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
    nx, ny = screen_to_normalized(cx, cy, mon)
    meta: dict[str, Any] = {
        "monitor": mon,
        "image_size": {"width": img.size[0], "height": img.size[1]},
        "coordinate_space": "normalized_0_1000",
        "cursor_screen": {"x": cx, "y": cy},
        "cursor_normalized": {"x": nx, "y": ny},
        "active_window": get_foreground_window_info(),
    }
    if region is not None:
        meta["region_normalized"] = [float(v) for v in region]
        meta["region_screen"] = capture_rect
    return buf.getvalue(), meta
