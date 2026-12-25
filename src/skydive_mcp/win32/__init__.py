"""Windows 11 DPI-aware input, clipboard, launcher, UI Automation, and overlay primitives."""

from .clipboard import get_clipboard_text, paste_text, set_clipboard_text
from .dpi import (
    ensure_dpi_awareness,
    get_dpi_awareness_mode,
    list_monitors,
    normalized_to_screen,
    region_normalized_to_screen,
    resolve_monitor,
    screen_to_normalized,
    screen_to_virtual_absolute_from_bounds,
)
from .keyboard import keyboard_hotkey, keyboard_press, keyboard_type, parse_hotkey_combo, parse_key_token
from .launcher import open_target
from .mouse import (
    VK_LBUTTON,
    VK_RBUTTON,
    get_cursor_pos,
    is_mouse_button_down,
    mouse_click,
    mouse_drag,
    mouse_move,
    mouse_scroll,
)
from .overlay import show_highlight
from .send_input import INPUT
from .status_border import BorderAppearance, StatusBorderOverlay, resolve_border_appearance
from .uia import WindowsUIA
from .windows import get_foreground_window_info, list_windows, window_op

__all__ = [
    "BorderAppearance",
    "INPUT",
    "StatusBorderOverlay",
    "VK_LBUTTON",
    "VK_RBUTTON",
    "WindowsUIA",
    "ensure_dpi_awareness",
    "get_clipboard_text",
    "get_cursor_pos",
    "get_dpi_awareness_mode",
    "get_foreground_window_info",
    "is_mouse_button_down",
    "keyboard_hotkey",
    "keyboard_press",
    "keyboard_type",
    "list_monitors",
    "list_windows",
    "mouse_click",
    "mouse_drag",
    "mouse_move",
    "mouse_scroll",
    "normalized_to_screen",
    "open_target",
    "parse_hotkey_combo",
    "parse_key_token",
    "paste_text",
    "region_normalized_to_screen",
    "resolve_border_appearance",
    "resolve_monitor",
    "screen_to_normalized",
    "screen_to_virtual_absolute_from_bounds",
    "set_clipboard_text",
    "show_highlight",
    "window_op",
]
