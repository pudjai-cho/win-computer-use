"""Configurable Win32 WH_KEYBOARD_LL global hotkey daemon (default F8/F9/F10)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import queue
import sys
import threading

from ..config import SkydiveConfig
from ..state import SkydiveState
from ..win32 import parse_key_token
from .beeps import play_beep
from .recorder import MediaRecorder

logger = logging.getLogger(__name__)

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
LRESULT = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


def _resolve_vk(key_name: str, fallback_vk: int) -> int:
    try:
        vk, _ = parse_key_token(key_name)
        return vk
    except Exception:
        logger.warning("Invalid hotkey %r; falling back to VK 0x%X", key_name, fallback_vk)
        return fallback_vk


class HotkeyManager:
    """Listens globally for configurable audio PTT, video+audio PTT, and pause/resume keys."""

    def __init__(self, recorder: MediaRecorder, state: SkydiveState, config: SkydiveConfig) -> None:
        self.recorder = recorder
        self.state = state
        self.config = config
        self.vk_audio = _resolve_vk(config.key_audio, 0x77)   # F8
        self.vk_video = _resolve_vk(config.key_video, 0x78)   # F9
        self.vk_pause = _resolve_vk(config.key_pause, 0x79)   # F10
        self._watched = (self.vk_audio, self.vk_video, self.vk_pause)

        self._cmd_queue: queue.Queue[tuple[str, int] | None] = queue.Queue()
        self._hook_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None
        self._hook_thread_id = 0
        self._hook_handle = 0
        self._hook_proc: HOOKPROC | None = None
        self._ready = threading.Event()
        self._started = False
        self._held_ptt: int | None = None
        self._pause_down = False
        self._startup_error: str | None = None

    @property
    def is_running(self) -> bool:
        return self._started and self._hook_thread is not None and self._hook_thread.is_alive()

    @property
    def startup_error(self) -> str | None:
        return self._startup_error

    def start(self) -> bool:
        if sys.platform != "win32":
            self._startup_error = "Global hotkeys require Windows"
            return False
        if self._started:
            return True
        self._ready.clear()
        self._startup_error = None
        self._cmd_queue = queue.Queue()
        self._held_ptt = None
        self._pause_down = False
        self._hook_thread_id = 0
        self._hook_handle = 0
        self._worker_thread = threading.Thread(target=self._command_worker, daemon=True, name="skydive-hotkey-worker")
        self._worker_thread.start()
        self._hook_thread = threading.Thread(target=self._hook_loop, daemon=True, name="skydive-hotkey-hook")
        self._hook_thread.start()
        self._ready.wait(timeout=3.0)
        self._started = self._startup_error is None and self._hook_handle != 0
        return self._started

    def _command_worker(self) -> None:
        while True:
            item = self._cmd_queue.get()
            if item is None:
                break
            event, vk = item
            try:
                if vk == self.vk_audio:
                    self.recorder.start("audio") if event == "down" else self.recorder.stop()
                elif vk == self.vk_video:
                    self.recorder.start("video") if event == "down" else self.recorder.stop()
                elif vk == self.vk_pause and event == "down":
                    paused = self.state.toggle_pause()
                    play_beep("paused" if paused else "resumed", self.config.beeps_enabled)
                    logger.info("Skydive paused=%s (%s)", paused, self.config.key_pause.upper())
            except Exception as exc:
                logger.error("Hotkey command error (%s %s): %s", event, vk, exc)

    def _hook_loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL

        self._hook_thread_id = int(kernel32.GetCurrentThreadId())
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

        def _proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0:
                vk = int(ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents.vkCode)
                if vk in self._watched:
                    is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
                    is_up = w_param in (WM_KEYUP, WM_SYSKEYUP)
                    if vk in (self.vk_audio, self.vk_video):
                        if is_down:
                            if self._held_ptt is None:
                                self._held_ptt = vk
                                self._cmd_queue.put_nowait(("down", vk))
                            if self.config.swallow_hotkeys:
                                return 1
                        elif is_up:
                            if self._held_ptt == vk:
                                self._held_ptt = None
                                self._cmd_queue.put_nowait(("up", vk))
                            if self.config.swallow_hotkeys:
                                return 1
                    elif vk == self.vk_pause:
                        if is_down:
                            if not self._pause_down:
                                self._pause_down = True
                                self._cmd_queue.put_nowait(("down", vk))
                            if self.config.swallow_hotkeys:
                                return 1
                        elif is_up:
                            self._pause_down = False
                            if self.config.swallow_hotkeys:
                                return 1
            return int(user32.CallNextHookEx(self._hook_handle, n_code, w_param, l_param))

        self._hook_proc = HOOKPROC(_proc)
        hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._hook_proc, None, 0)
        if not hook:
            self._startup_error = f"SetWindowsHookExW failed (error {ctypes.GetLastError()})"
            logger.error("%s", self._startup_error)
            self._ready.set()
            return

        self._hook_handle = int(hook)
        logger.info(
            "Global hotkeys registered: %s=audio, %s=video+audio, %s=pause/resume",
            self.config.key_audio.upper(),
            self.config.key_video.upper(),
            self.config.key_pause.upper(),
        )
        self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self._hook_handle:
                user32.UnhookWindowsHookEx(self._hook_handle)
                self._hook_handle = 0

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        if sys.platform == "win32" and self._hook_thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._hook_thread is not None:
            self._hook_thread.join(timeout=2.0)
        self._cmd_queue.put(None)
        if self._worker_thread is not None:
            self._worker_thread.join(timeout=2.0)
