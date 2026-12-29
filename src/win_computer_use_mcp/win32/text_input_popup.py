"""Spotlight-style floating Win32 text steering popup (F7 toggle)."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
from collections.abc import Sequence
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from ..config import ComputerUseConfig
from ..media.beeps import play_beep
from ..state import SessionState
from ._gdi_window import (
    DT_LEFT,
    DT_RIGHT,
    DT_SINGLELINE,
    DT_VCENTER,
    FW_BOLD,
    FW_NORMAL,
    FW_SEMIBOLD,
    PAINTSTRUCT,
    SW_SHOWNOACTIVATE,
    TRANSPARENT_BK,
    WM_CLOSE,
    WM_DESTROY,
    WM_PAINT,
    WNDCLASSW,
    WNDPROC,
    create_segoe_ui_font,
    hex_to_colorref,
    hide_and_close_window,
    make_gdi_dlls,
    post_thread_quit,
)
from .dpi import get_monitor_work_area, list_monitors, resolve_monitor
from .overlay_capture import register_overlay, unregister_overlay
from .windows import get_foreground_hwnd

logger = logging.getLogger(__name__)

_WINDOW_CLASS = "WinComputerUseTextInputClass"
_WINDOW_TITLE = "WinComputerUseTextInput"

_WS_POPUP = 0x80000000
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
_WS_CLIPCHILDREN = 0x02000000
_WS_VSCROLL = 0x00200000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080

_ES_MULTILINE = 0x0004
_ES_AUTOVSCROLL = 0x0040
_ES_WANTRETURN = 0x1000

_WM_ACTIVATE = 0x0006
_WM_SETFONT = 0x0030
_WM_NCHITTEST = 0x0084
_WM_KEYDOWN = 0x0100
_WM_CHAR = 0x0102
_WM_IME_STARTCOMPOSITION = 0x010D
_WM_IME_ENDCOMPOSITION = 0x010E
_WM_COMMAND = 0x0111
_WM_CTLCOLOREDIT = 0x0133
_WM_CTLCOLORSTATIC = 0x0138

_EN_CHANGE = 0x0300

_EM_GETSEL = 0x00B0
_EM_SETSEL = 0x00B1
_EM_SCROLLCARET = 0x00B7
_EM_SETMARGINS = 0x00D3
_EC_LEFTMARGIN = 0x0001
_EC_RIGHTMARGIN = 0x0002

_VK_RETURN = 0x0D
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_VK_ESCAPE = 0x1B
_VK_A = 0x41

_HTCAPTION = 2
_SW_SHOW = 5
_GWLP_WNDPROC = -4
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWCP_ROUND = 2
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_NOZORDER = 0x0004
_SWP_FRAMECHANGED = 0x0020

_BORDER_HEX = "#06B6D4"
_BG_HEX = "#0F172A"
_HEADER_BG_HEX = "#1E293B"
_HEADER_TITLE_HEX = "#38BDF8"
_HEADER_HINT_HEX = "#94A3B8"
_EDIT_BG_HEX = "#1E293B"
_EDIT_TEXT_HEX = "#F8FAFC"
_EDIT_FRAME_HEX = "#334155"

_LRESULT = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
_LONG_PTR = ctypes.c_ssize_t


@dataclass(frozen=True)
class TextInputLayout:
    """Resolved geometry for the floating Spotlight-style text steering popup."""

    x: int
    y: int
    width: int
    height: int
    border_px: int
    header_h: int
    pad_x: int
    pad_y: int
    edit_x: int
    edit_y: int
    edit_w: int
    edit_h: int


def compute_text_input_layout(work_area: dict[str, int]) -> TextInputLayout:
    """Compute centered upper-third popup geometry clamped inside `work_area`."""
    wl = int(work_area["left"])
    wt = int(work_area["top"])
    ww = max(1, int(work_area["width"]))
    wh = max(1, int(work_area["height"]))

    border_px = 2
    header_h = 30
    pad_x = 12
    pad_y = 8

    width = min(680, max(420, int(ww * 0.44)))
    if width > ww - 16:
        width = max(240, ww - 16)
    height = min(114, max(84, wh - 16))

    x = wl + (ww - width) // 2
    x = max(wl + 8, min(wl + ww - width - 8, x))
    y = wt + max(48, int(wh * 0.20))
    y = max(wt + 8, min(wt + wh - height - 8, y))

    edit_x = border_px + pad_x
    edit_y = border_px + header_h + pad_y
    edit_w = max(80, width - (border_px + pad_x) * 2)
    edit_h = max(32, height - border_px * 2 - header_h - pad_y * 2)

    return TextInputLayout(
        x=x,
        y=y,
        width=width,
        height=height,
        border_px=border_px,
        header_h=header_h,
        pad_x=pad_x,
        pad_y=pad_y,
        edit_x=edit_x,
        edit_y=edit_y,
        edit_w=edit_w,
        edit_h=edit_h,
    )


@dataclass
class _PopupWindowSlot:
    hwnd: int
    edit_hwnd: int
    layout: TextInputLayout
    orig_edit_proc: int = 0
    ime_composing: bool = False


def compute_multi_monitor_text_input_layouts(
    physical_monitors: Sequence[dict[str, Any]],
    work_areas: Sequence[dict[str, int]] | None = None,
    *,
    preferred_monitor: dict[str, Any] | None = None,
) -> tuple[list[TextInputLayout], int]:
    """Compute one centered popup layout per physical monitor and pick the initial focus index."""
    if not physical_monitors:
        return [], 0

    layouts: list[TextInputLayout] = []
    for idx, mon in enumerate(physical_monitors):
        if work_areas is not None and idx < len(work_areas):
            wa = work_areas[idx]
        else:
            wa = {
                "left": int(mon["left"]),
                "top": int(mon["top"]),
                "width": int(mon["width"]),
                "height": int(mon["height"]),
            }
        layouts.append(compute_text_input_layout(wa))

    primary_index: int | None = None
    if preferred_monitor is not None and preferred_monitor.get("kind") != "virtual_all":
        pref_idx = int(preferred_monitor.get("index") or 0)
        pref_rect = (
            int(preferred_monitor["left"]),
            int(preferred_monitor["top"]),
            int(preferred_monitor["width"]),
            int(preferred_monitor["height"]),
        )
        for idx, mon in enumerate(physical_monitors):
            if pref_idx > 0 and int(mon.get("index") or 0) == pref_idx:
                primary_index = idx
                break
            mon_rect = (
                int(mon["left"]),
                int(mon["top"]),
                int(mon["width"]),
                int(mon["height"]),
            )
            if mon_rect == pref_rect:
                primary_index = idx
                break

    if primary_index is None:
        for idx, mon in enumerate(physical_monitors):
            if bool(mon.get("contains_cursor")):
                primary_index = idx
                break

    return layouts, 0 if primary_index is None else primary_index


def _fill_solid(
    user32: ctypes.WinDLL,
    gdi32: ctypes.WinDLL,
    hdc: int,
    left: int,
    top: int,
    right: int,
    bottom: int,
    color_hex: str,
) -> None:
    if right <= left or bottom <= top:
        return
    brush = gdi32.CreateSolidBrush(hex_to_colorref(color_hex))
    if not brush:
        return
    try:
        user32.FillRect(hdc, ctypes.byref(wintypes.RECT(left, top, right, bottom)), brush)
    finally:
        gdi32.DeleteObject(brush)


def _configure_popup_user32(user32: ctypes.WinDLL) -> None:
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = _LRESULT
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.SetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPCWSTR]
    user32.SetWindowTextW.restype = wintypes.BOOL
    user32.GetKeyState.argtypes = [ctypes.c_int]
    user32.GetKeyState.restype = wintypes.SHORT
    user32.SetFocus.argtypes = [wintypes.HWND]
    user32.SetFocus.restype = wintypes.HWND
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.CallWindowProcW.argtypes = [
        _LONG_PTR,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.CallWindowProcW.restype = _LRESULT
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, _LONG_PTR]
        user32.SetWindowLongPtrW.restype = _LONG_PTR
    else:
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, _LONG_PTR]
        user32.SetWindowLongW.restype = _LONG_PTR


def _set_window_proc(user32: ctypes.WinDLL, hwnd: int, proc_ptr: int) -> int:
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        return int(user32.SetWindowLongPtrW(wintypes.HWND(hwnd), _GWLP_WNDPROC, _LONG_PTR(proc_ptr)))
    return int(user32.SetWindowLongW(wintypes.HWND(hwnd), _GWLP_WNDPROC, _LONG_PTR(proc_ptr)))


def _apply_rounded_corners(hwnd: int) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    with contextlib.suppress(Exception):
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwmapi.DwmSetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
        pref = ctypes.c_int(_DWMWCP_ROUND)
        dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            _DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(pref),
            ctypes.sizeof(pref),
        )


def _force_focus(
    user32: ctypes.WinDLL,
    kernel32: ctypes.WinDLL,
    hwnd: int,
    target_focus_hwnd: int,
) -> None:
    if not hwnd or not user32.IsWindow(wintypes.HWND(hwnd)):
        return
    fg = user32.GetForegroundWindow()
    cur_tid = int(kernel32.GetCurrentThreadId())
    fg_tid = int(user32.GetWindowThreadProcessId(fg, None)) if fg else 0
    attached = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        user32.BringWindowToTop(wintypes.HWND(hwnd))
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
        if target_focus_hwnd:
            user32.SetFocus(wintypes.HWND(target_focus_hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)


def _restore_focus(user32: ctypes.WinDLL, kernel32: ctypes.WinDLL, prev_hwnd: int, self_hwnd: int) -> None:
    if not prev_hwnd or prev_hwnd == self_hwnd:
        return
    h = wintypes.HWND(prev_hwnd)
    if not user32.IsWindow(h) or not user32.IsWindowVisible(h) or user32.IsIconic(h):
        return
    with contextlib.suppress(Exception):
        _force_focus(user32, kernel32, prev_hwnd, 0)


def _read_raw_edit_text(user32: ctypes.WinDLL, edit_hwnd: int) -> str:
    if not edit_hwnd:
        return ""
    length = int(user32.GetWindowTextLengthW(wintypes.HWND(edit_hwnd)))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(wintypes.HWND(edit_hwnd), buf, length + 1)
    return buf.value


def _read_edit_text(user32: ctypes.WinDLL, edit_hwnd: int) -> str:
    return _read_raw_edit_text(user32, edit_hwnd).replace("\r\n", "\n").replace("\r", "\n").strip()


class TextInputPopup:
    """Thread-safe controller for the floating Spotlight-style text steering popup."""

    def __init__(self, state: SessionState, config: ComputerUseConfig) -> None:
        self.state = state
        self.config = config
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._thread_id: int = 0
        self._hwnd: int = 0
        self._hwnds: list[int] = []
        self._edit_hwnds: list[int] = []
        self._ready = threading.Event()
        self._closing = False
        self._startup_error: str | None = None

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def open(self) -> bool:
        """Open and focus the floating text steering popup; returns False if unavailable."""
        if sys.platform != "win32":
            self._startup_error = "Text steering popup requires Windows"
            return False
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            if not self.state.begin_text_input():
                return False
            self._closing = False
            self._startup_error = None
            self._ready.clear()
            self._hwnd = 0
            self._hwnds = []
            self._edit_hwnds = []
            self._thread_id = 0
            thread = threading.Thread(
                target=self._ui_loop,
                daemon=True,
                name="wcu-text-input",
            )
            self._thread = thread
            thread.start()
        play_beep("start_text", self.config.beeps_enabled)
        self._ready.wait(timeout=2.0)
        with self._lock:
            return self._startup_error is None and self._hwnd != 0

    def close(self) -> None:
        """Close the popup cleanly from any thread without submitting text."""
        with self._lock:
            self._closing = True
            hwnds = list(self._hwnds) or ([self._hwnd] if self._hwnd else [])
            thread = self._thread
            tid = self._thread_id
        for hwnd in hwnds:
            hide_and_close_window(hwnd)
        if thread is not None and threading.current_thread() is not thread:
            thread.join(timeout=2.0)
            if thread.is_alive() and tid and sys.platform == "win32":
                with contextlib.suppress(Exception):
                    post_thread_quit(tid)
                thread.join(timeout=1.0)
        with self._lock:
            if self._thread is thread:
                self._thread = None
            self._hwnd = 0
            self._hwnds = []
            self._edit_hwnds = []
            self._thread_id = 0
        if self.state.text_input_open:
            self.state.finish_text_input(None)

    def _ui_loop(self) -> None:
        user32, gdi32, kernel32 = make_gdi_dlls()
        _configure_popup_user32(user32)
        tid = int(kernel32.GetCurrentThreadId())
        with self._lock:
            self._thread_id = tid

        prev_hwnd = get_foreground_hwnd()
        monitors = list_monitors()
        phys = monitors[1:] if len(monitors) > 1 else monitors
        preferred: dict[str, Any] | None = None
        with contextlib.suppress(Exception):
            preferred = resolve_monitor(self.config.monitor_mode)
        if not phys:
            if preferred is not None:
                phys = [preferred]
            else:
                self._startup_error = "No monitors available for text steering popup"
                self._ready.set()
                if self.state.text_input_open:
                    self.state.finish_text_input(None)
                return
        work_areas = [get_monitor_work_area(m) for m in phys]
        layouts, primary_idx = compute_multi_monitor_text_input_layouts(
            phys, work_areas, preferred_monitor=preferred
        )
        is_paused = self.state.paused

        hinst = kernel32.GetModuleHandleW(None)
        header_title_font = create_segoe_ui_font(gdi32, height=-12, weight=FW_BOLD)
        header_hint_font = create_segoe_ui_font(gdi32, height=-11, weight=FW_SEMIBOLD)
        edit_font = create_segoe_ui_font(gdi32, height=-16, weight=FW_NORMAL)
        edit_bg_brush = gdi32.CreateSolidBrush(hex_to_colorref(_EDIT_BG_HEX))

        submitted_text: str | None = None
        slots: list[_PopupWindowSlot] = []
        slots_by_hwnd: dict[int, _PopupWindowSlot] = {}
        slots_by_edit_hwnd: dict[int, _PopupWindowSlot] = {}
        registered_hwnds: list[int] = []
        syncing_text = False
        closing_all = False
        # Keep strong reference to subclass callback for the lifetime of the Edit controls.
        edit_proc_ref: list[Any] = []

        def _close_all_popups() -> None:
            nonlocal closing_all
            if closing_all:
                return
            closing_all = True
            for slot in list(slots_by_hwnd.values()):
                if slot.hwnd and user32.IsWindow(wintypes.HWND(slot.hwnd)):
                    user32.DestroyWindow(wintypes.HWND(slot.hwnd))

        def _sync_siblings(src_edit_hwnd: int) -> None:
            nonlocal syncing_text
            if syncing_text:
                return
            syncing_text = True
            try:
                raw_text = _read_raw_edit_text(user32, src_edit_hwnd)
                sel_start = wintypes.DWORD(0)
                sel_end = wintypes.DWORD(0)
                user32.SendMessageW(
                    wintypes.HWND(src_edit_hwnd),
                    _EM_GETSEL,
                    ctypes.addressof(sel_start),
                    ctypes.addressof(sel_end),
                )
                for slot in slots:
                    if slot.edit_hwnd and slot.edit_hwnd != src_edit_hwnd:
                        user32.SetWindowTextW(wintypes.HWND(slot.edit_hwnd), raw_text)
                        user32.SendMessageW(
                            wintypes.HWND(slot.edit_hwnd),
                            _EM_SETSEL,
                            int(sel_start.value),
                            int(sel_end.value),
                        )
                        user32.SendMessageW(
                            wintypes.HWND(slot.edit_hwnd),
                            _EM_SCROLLCARET,
                            0,
                            0,
                        )
            finally:
                syncing_text = False

        def _paint_popup(hwnd: int) -> None:
            slot = slots_by_hwnd.get(int(hwnd))
            if slot is None:
                return
            layout = slot.layout
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(wintypes.HWND(hwnd), ctypes.byref(ps))
            try:
                gdi32.SetBkMode(hdc, TRANSPARENT_BK)
                b = layout.border_px
                w = layout.width
                h = layout.height

                _fill_solid(user32, gdi32, hdc, 0, 0, w, h, _BORDER_HEX)
                _fill_solid(user32, gdi32, hdc, b, b, w - b, h - b, _BG_HEX)
                _fill_solid(user32, gdi32, hdc, b, b, w - b, b + layout.header_h, _HEADER_BG_HEX)
                _fill_solid(
                    user32,
                    gdi32,
                    hdc,
                    layout.edit_x - 1,
                    layout.edit_y - 1,
                    layout.edit_x + layout.edit_w + 1,
                    layout.edit_y + layout.edit_h + 1,
                    _EDIT_FRAME_HEX,
                )

                title_text = "TEXT STEERING · PAUSED" if is_paused else "TEXT STEERING"
                hint_text = "Enter Send · Shift+Enter Newline · Esc Cancel"
                title_rc = wintypes.RECT(b + 12, b, w - b - 260, b + layout.header_h)
                old_font = gdi32.SelectObject(hdc, header_title_font) if header_title_font else None
                try:
                    gdi32.SetTextColor(hdc, hex_to_colorref(_HEADER_TITLE_HEX))
                    user32.DrawTextW(
                        hdc,
                        title_text,
                        len(title_text),
                        ctypes.byref(title_rc),
                        DT_SINGLELINE | DT_LEFT | DT_VCENTER,
                    )
                finally:
                    if old_font:
                        gdi32.SelectObject(hdc, old_font)

                hint_rc = wintypes.RECT(b + 170, b, w - b - 12, b + layout.header_h)
                old_font = gdi32.SelectObject(hdc, header_hint_font) if header_hint_font else None
                try:
                    gdi32.SetTextColor(hdc, hex_to_colorref(_HEADER_HINT_HEX))
                    user32.DrawTextW(
                        hdc,
                        hint_text,
                        len(hint_text),
                        ctypes.byref(hint_rc),
                        DT_SINGLELINE | DT_RIGHT | DT_VCENTER,
                    )
                finally:
                    if old_font:
                        gdi32.SelectObject(hdc, old_font)
            finally:
                user32.EndPaint(wintypes.HWND(hwnd), ctypes.byref(ps))

        def _edit_wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            nonlocal submitted_text
            slot = slots_by_edit_hwnd.get(int(hwnd))
            if slot is None:
                return 0
            if msg == _WM_IME_STARTCOMPOSITION:
                slot.ime_composing = True
            elif msg == _WM_IME_ENDCOMPOSITION:
                slot.ime_composing = False
            elif msg == _WM_KEYDOWN:
                if wparam == _VK_RETURN and not slot.ime_composing:
                    shift_down = bool(user32.GetKeyState(_VK_SHIFT) & 0x8000)
                    if not shift_down:
                        text = _read_edit_text(user32, hwnd)
                        if text:
                            submitted_text = text
                            user32.PostMessageW(wintypes.HWND(slot.hwnd), WM_CLOSE, 0, 0)
                        return 0
                elif wparam == _VK_ESCAPE and not slot.ime_composing:
                    user32.PostMessageW(wintypes.HWND(slot.hwnd), WM_CLOSE, 0, 0)
                    return 0
                elif wparam == _VK_A:
                    ctrl_down = bool(user32.GetKeyState(_VK_CONTROL) & 0x8000)
                    alt_down = bool(user32.GetKeyState(_VK_MENU) & 0x8000)
                    if ctrl_down and not alt_down:
                        user32.SendMessageW(wintypes.HWND(hwnd), _EM_SETSEL, 0, -1)
                        return 0
            elif msg == _WM_CHAR:
                if wparam == 0x0D and not slot.ime_composing:
                    shift_down = bool(user32.GetKeyState(_VK_SHIFT) & 0x8000)
                    if not shift_down:
                        return 0
                elif wparam in (0x1B, 0x01) and not slot.ime_composing:
                    return 0
            return int(
                user32.CallWindowProcW(
                    _LONG_PTR(slot.orig_edit_proc),
                    wintypes.HWND(hwnd),
                    msg,
                    wparam,
                    lparam,
                )
            )

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == WM_PAINT:
                try:
                    _paint_popup(hwnd)
                except Exception:
                    logger.debug("Text input popup paint error", exc_info=True)
                return 0
            if msg in (_WM_CTLCOLOREDIT, _WM_CTLCOLORSTATIC):
                hdc = int(wparam)
                gdi32.SetTextColor(hdc, hex_to_colorref(_EDIT_TEXT_HEX))
                gdi32.SetBkColor(hdc, hex_to_colorref(_EDIT_BG_HEX))
                return int(edit_bg_brush) if edit_bg_brush else 0
            if msg == _WM_COMMAND:
                if ((wparam >> 16) & 0xFFFF) == _EN_CHANGE and lparam:
                    _sync_siblings(int(lparam))
                return 0
            if msg == _WM_NCHITTEST:
                slot = slots_by_hwnd.get(int(hwnd))
                if slot is not None:
                    layout = slot.layout
                    pt_x = ctypes.c_short(lparam & 0xFFFF).value
                    pt_y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                    rc = wintypes.RECT()
                    if user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rc)):
                        local_x = pt_x - int(rc.left)
                        local_y = pt_y - int(rc.top)
                        if (
                            0 <= local_x <= layout.width
                            and 0 <= local_y <= (layout.border_px + layout.header_h)
                        ):
                            return _HTCAPTION
            if msg == _WM_ACTIVATE:
                slot = slots_by_hwnd.get(int(hwnd))
                if (wparam & 0xFFFF) != 0 and slot is not None and slot.edit_hwnd:
                    user32.SetFocus(wintypes.HWND(slot.edit_hwnd))
                return 0
            if msg == WM_CLOSE:
                _close_all_popups()
                return 0
            if msg == WM_DESTROY:
                slots_by_hwnd.pop(int(hwnd), None)
                if not slots_by_hwnd:
                    user32.PostQuitMessage(0)
                return 0
            return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

        wnd_cb = WNDPROC(_wnd_proc)
        wc = WNDCLASSW()
        wc.lpfnWndProc = wnd_cb
        wc.hInstance = hinst
        wc.lpszClassName = _WINDOW_CLASS
        user32.RegisterClassW(ctypes.byref(wc))

        try:
            edit_cb = WNDPROC(_edit_wnd_proc)
            edit_proc_ref.append(edit_cb)
            edit_proc_addr = ctypes.cast(edit_cb, ctypes.c_void_p).value or 0

            for layout in layouts:
                hwnd = user32.CreateWindowExW(
                    _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW,
                    _WINDOW_CLASS,
                    _WINDOW_TITLE,
                    _WS_POPUP | _WS_CLIPCHILDREN,
                    layout.x,
                    layout.y,
                    layout.width,
                    layout.height,
                    None,
                    None,
                    hinst,
                    None,
                )
                if not hwnd:
                    continue

                hwnd_int = int(hwnd)
                _apply_rounded_corners(hwnd_int)
                register_overlay(
                    hwnd_int,
                    base_exclude=None,
                    rects=[(layout.x, layout.y, layout.x + layout.width, layout.y + layout.height)],
                )
                registered_hwnds.append(hwnd_int)

                edit_hwnd = user32.CreateWindowExW(
                    0,
                    "EDIT",
                    "",
                    _WS_CHILD
                    | _WS_VISIBLE
                    | _ES_MULTILINE
                    | _ES_AUTOVSCROLL
                    | _ES_WANTRETURN
                    | _WS_VSCROLL,
                    layout.edit_x,
                    layout.edit_y,
                    layout.edit_w,
                    layout.edit_h,
                    hwnd,
                    None,
                    hinst,
                    None,
                )
                edit_hwnd_int = int(edit_hwnd) if edit_hwnd else 0
                slot = _PopupWindowSlot(
                    hwnd=hwnd_int,
                    edit_hwnd=edit_hwnd_int,
                    layout=layout,
                )
                slots.append(slot)
                slots_by_hwnd[hwnd_int] = slot

                if edit_hwnd_int:
                    slots_by_edit_hwnd[edit_hwnd_int] = slot
                    if edit_font:
                        user32.SendMessageW(wintypes.HWND(edit_hwnd_int), _WM_SETFONT, edit_font, 1)
                    user32.SendMessageW(
                        wintypes.HWND(edit_hwnd_int),
                        _EM_SETMARGINS,
                        _EC_LEFTMARGIN | _EC_RIGHTMARGIN,
                        (8 << 16) | 8,
                    )
                    if edit_proc_addr:
                        slot.orig_edit_proc = _set_window_proc(user32, edit_hwnd_int, edit_proc_addr)

            if not slots:
                self._startup_error = f"CreateWindowExW failed (error {ctypes.GetLastError()})"
                return

            primary_slot = slots[primary_idx] if primary_idx < len(slots) else slots[0]
            with self._lock:
                self._hwnds = [s.hwnd for s in slots]
                self._edit_hwnds = [s.edit_hwnd for s in slots]
                self._hwnd = primary_slot.hwnd
                closing_early = self._closing

            if closing_early:
                _close_all_popups()
                return

            for slot in slots:
                if slot.hwnd != primary_slot.hwnd:
                    user32.ShowWindow(wintypes.HWND(slot.hwnd), SW_SHOWNOACTIVATE)
                    user32.UpdateWindow(wintypes.HWND(slot.hwnd))

            user32.ShowWindow(wintypes.HWND(primary_slot.hwnd), _SW_SHOW)
            user32.UpdateWindow(wintypes.HWND(primary_slot.hwnd))
            _force_focus(user32, kernel32, primary_slot.hwnd, primary_slot.edit_hwnd)
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            for hwnd_int in registered_hwnds:
                unregister_overlay(hwnd_int)
            edit_proc_ref.clear()
            for obj in (header_title_font, header_hint_font, edit_font, edit_bg_brush):
                if obj:
                    with contextlib.suppress(Exception):
                        gdi32.DeleteObject(obj)
            with contextlib.suppress(Exception):
                user32.UnregisterClassW(_WINDOW_CLASS, hinst)
            with self._lock:
                self._hwnd = 0
                self._hwnds = []
                self._edit_hwnds = []
                self._thread_id = 0
                closing_externally = self._closing

            self._ready.set()

            if submitted_text:
                self.state.finish_text_input(submitted_text)
                play_beep("saved", self.config.beeps_enabled)
            else:
                self.state.finish_text_input(None)
                if (
                    not closing_externally
                    and self.state.session_active
                    and not self.state.cancelled_by_user
                    and not self.state.ended_by_user
                ):
                    play_beep("discarded", self.config.beeps_enabled)

            if prev_hwnd not in registered_hwnds:
                _restore_focus(user32, kernel32, prev_hwnd, 0)


__all__ = [
    "TextInputLayout",
    "TextInputPopup",
    "compute_multi_monitor_text_input_layouts",
    "compute_text_input_layout",
]
