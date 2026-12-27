"""Windows 11 DPI-aware input, clipboard, launcher, UIA, OCR, and overlay primitives."""

from .clipboard import get_clipboard_text, paste_text, set_clipboard_text
from .curves import (
    CURVE_TYPES,
    MAX_CONTROL_POINTS,
    finalize_pixel_path,
    sample_arc,
    sample_bezier,
    sample_polyline,
    sample_spline,
)
from .dpi import (
    ensure_dpi_awareness,
    get_display_topology_key,
    get_dpi_awareness_mode,
    get_monitor_work_area,
    get_virtual_desktop_bounds,
    list_monitors,
    normalized_to_screen,
    region_normalized_to_screen,
    resolve_monitor,
    resolve_monitor_for_rect,
    screen_to_normalized,
    screen_to_virtual_absolute_from_bounds,
)
from .keyboard import keyboard_hotkey, keyboard_press, keyboard_type, parse_hotkey_combo, parse_key_token
from .launcher import open_target
from .meter_bar import MeterBarLayout, MeterSegment, compute_meter_bar_layout
from .mouse import (
    VK_LBUTTON,
    VK_RBUTTON,
    get_cursor_pos,
    is_mouse_button_down,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_path,
    mouse_scroll,
)
from .ocr import WindowsOCR
from .overlay import HighlightManager, show_click_pulse, show_highlight
from .send_input import INPUT
from .status_border import BorderAppearance, StatusBorderOverlay, resolve_border_appearance
from .subtitle_bar import SubtitleBarLayout, compute_subtitle_bar_layout
from .task_card import TaskCardLayout, TaskCardRowLayout, compute_task_card_layout
from .uia import WindowsUIA
from .windows import (
    get_foreground_hwnd,
    get_foreground_window_info,
    get_root_window_at_point,
    get_window_rect,
    list_windows,
    window_op,
)

__all__ = [
    "BorderAppearance",
    "CURVE_TYPES",
    "HighlightManager",
    "INPUT",
    "MAX_CONTROL_POINTS",
    "MeterBarLayout",
    "MeterSegment",
    "StatusBorderOverlay",
    "SubtitleBarLayout",
    "TaskCardLayout",
    "TaskCardRowLayout",
    "VK_LBUTTON",
    "VK_RBUTTON",
    "WindowsOCR",
    "WindowsUIA",
    "compute_meter_bar_layout",
    "compute_subtitle_bar_layout",
    "compute_task_card_layout",
    "ensure_dpi_awareness",
    "finalize_pixel_path",
    "get_clipboard_text",
    "get_cursor_pos",
    "get_display_topology_key",
    "get_dpi_awareness_mode",
    "get_foreground_hwnd",
    "get_foreground_window_info",
    "get_monitor_work_area",
    "get_root_window_at_point",
    "get_virtual_desktop_bounds",
    "get_window_rect",
    "is_mouse_button_down",
    "keyboard_hotkey",
    "keyboard_press",
    "keyboard_type",
    "list_monitors",
    "list_windows",
    "mouse_click",
    "mouse_drag",
    "mouse_move",
    "mouse_path",
    "mouse_scroll",
    "normalized_to_screen",
    "open_target",
    "parse_hotkey_combo",
    "parse_key_token",
    "paste_text",
    "region_normalized_to_screen",
    "resolve_border_appearance",
    "resolve_monitor",
    "resolve_monitor_for_rect",
    "sample_arc",
    "sample_bezier",
    "sample_polyline",
    "sample_spline",
    "screen_to_normalized",
    "screen_to_virtual_absolute_from_bounds",
    "set_clipboard_text",
    "show_click_pulse",
    "show_highlight",
    "window_op",
]
