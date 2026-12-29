"""Configurable Win32 WH_KEYBOARD_LL global hotkey daemon (F7/F8/F9/F10/Shift+F8/Shift+F9/Shift+F10/Ctrl+Shift+F10, plus optional Ctrl+Shift+F9 disabled by default)."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import queue
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

from ..config import ComputerUseConfig
from ..state import SessionState
from ..win32 import parse_key_token, release_all_held_inputs
from ..win32._gdi_window import post_thread_quit
from .beeps import play_beep
from .ffmpeg import delete_recording_files
from .recorder import MediaRecorder

logger = logging.getLogger(__name__)

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
PM_NOREMOVE = 0x0000
LLKHF_LOWER_IL_INJECTED = 0x00000002
LLKHF_INJECTED = 0x00000010
LLKHF_INJECTED_MASK = LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
LRESULT = ctypes.c_longlong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long

_MODIFIER_ALIASES: dict[str, str] = {
    "shift": "shift",
    "lshift": "shift",
    "rshift": "shift",
    "ctrl": "ctrl",
    "control": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "alt": "alt",
    "menu": "alt",
    "lalt": "alt",
    "ralt": "alt",
}

_MODIFIER_VKS: dict[str, tuple[int, ...]] = {
    "shift": (0x10, 0xA0, 0xA1),
    "ctrl": (0x11, 0xA2, 0xA3),
    "alt": (0x12, 0xA4, 0xA5),
}


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


@dataclass(frozen=True)
class HotkeySpec:
    vk: int
    modifiers: frozenset[str] = frozenset()


def parse_hotkey_spec(
    spec: str,
    fallback_vk: int,
    fallback_modifiers: frozenset[str] = frozenset(),
) -> HotkeySpec:
    """Parse a single key or modifier combo (e.g. 'f8', 'shift+f10') into a HotkeySpec."""
    try:
        tokens = [tok.strip().lower() for tok in (spec or "").split("+") if tok.strip()]
        if not tokens:
            raise ValueError("Empty hotkey spec")
        mods: set[str] = set()
        main_tokens: list[str] = []
        for tok in tokens:
            mod = _MODIFIER_ALIASES.get(tok)
            if mod is not None:
                mods.add(mod)
            else:
                main_tokens.append(tok)
        if len(main_tokens) != 1:
            raise ValueError(f"Expected exactly 1 main key in {spec!r}")
        vk, _ = parse_key_token(main_tokens[0])
        return HotkeySpec(vk=vk, modifiers=frozenset(mods))
    except Exception:
        logger.warning(
            "Invalid hotkey %r; falling back to VK 0x%X with modifiers %s",
            spec,
            fallback_vk,
            sorted(fallback_modifiers),
        )
        return HotkeySpec(vk=fallback_vk, modifiers=fallback_modifiers)


def _get_active_modifiers(user32: object) -> frozenset[str]:
    active: set[str] = set()
    get_state = user32.GetAsyncKeyState  # type: ignore[attr-defined]
    for mod_name, vks in _MODIFIER_VKS.items():
        if any(get_state(vk) & 0x8000 for vk in vks):
            active.add(mod_name)
    return frozenset(active)


class HotkeyManager:
    """Listens globally for text, audio, video+audio, pause/resume, stop/cancel, and exit hotkeys."""

    def __init__(
        self,
        recorder: MediaRecorder,
        state: SessionState,
        config: ComputerUseConfig,
        on_stop: Callable[[], None] | None = None,
        on_exit: Callable[[], None] | None = None,
        on_record_start: Callable[[], None] | None = None,
        on_text_toggle: Callable[[], None] | None = None,
        on_mute_toggle: Callable[[bool], None] | None = None,
        on_share_toggle: Callable[[bool], None] | None = None,
    ) -> None:
        self.recorder = recorder
        self.state = state
        self.config = config
        self._on_stop = on_stop
        self._on_exit = on_exit
        self._on_record_start = on_record_start
        self._on_text_toggle = on_text_toggle
        self._on_mute_toggle = on_mute_toggle
        self._on_share_toggle = on_share_toggle

        self.spec_text = parse_hotkey_spec(config.key_text, 0x76)  # F7
        self.spec_audio = parse_hotkey_spec(config.key_audio, 0x77)  # F8
        self.spec_video = parse_hotkey_spec(config.key_video, 0x78)  # F9
        self.spec_pause = parse_hotkey_spec(config.key_pause, 0x79)  # F10
        self.spec_stop = parse_hotkey_spec(config.key_stop, 0x79, frozenset({"shift"}))  # Shift+F10
        self.spec_exit = parse_hotkey_spec(
            config.key_exit, 0x79, frozenset({"ctrl", "shift"})
        )  # Ctrl+Shift+F10
        self.spec_mute = parse_hotkey_spec(
            config.key_mute, 0x77, frozenset({"shift"})
        )  # Shift+F8
        self.spec_history = parse_hotkey_spec(
            config.key_history, 0x78, frozenset({"shift"})
        )  # Shift+F9
        self.spec_share = parse_hotkey_spec(
            config.key_share, 0x78, frozenset({"ctrl", "shift"})
        )  # Ctrl+Shift+F9

        self.vk_text = self.spec_text.vk
        self.vk_audio = self.spec_audio.vk
        self.vk_video = self.spec_video.vk
        self.vk_pause = self.spec_pause.vk
        self.vk_stop = self.spec_stop.vk
        self.vk_exit = self.spec_exit.vk
        self.vk_mute = self.spec_mute.vk
        self.vk_history = self.spec_history.vk
        self.vk_share = self.spec_share.vk

        # Sort most-specific modifier combos first so Ctrl+Shift+F9/F10 > Shift+F9/F10 > F9/F10.
        bindings: list[tuple[str, HotkeySpec]] = [
            ("text", self.spec_text),
            ("audio", self.spec_audio),
            ("video", self.spec_video),
            ("pause", self.spec_pause),
            ("stop", self.spec_stop),
            ("exit", self.spec_exit),
            ("mute", self.spec_mute),
            ("history", self.spec_history),
        ]
        if config.enable_share_hotkey:
            bindings.append(("share", self.spec_share))
        self._bindings: list[tuple[str, HotkeySpec]] = sorted(
            bindings,
            key=lambda item: len(item[1].modifiers),
            reverse=True,
        )

        self._cmd_queue: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self._hook_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None
        self._hook_thread_id = 0
        self._hook_handle = 0
        self._hook_proc: Any = None
        self._ready = threading.Event()
        self._stop_requested = threading.Event()
        self._started = False
        self._held_ptt: str | None = None
        self._active_down: dict[int, str] = {}
        self._startup_error: str | None = None

    def _match_binding(self, vk: int, active_mods: frozenset[str]) -> str | None:
        for action, spec in self._bindings:
            if spec.vk == vk and spec.modifiers == active_mods:
                return action
        return None

    def should_intercept_action(self, action: str) -> bool:
        """Return True when a hotkey action should be intercepted instead of passed through."""
        if action == "text":
            return self.state.can_open_text_input()
        if action in ("audio", "video"):
            return self.state.can_record_guidance()
        if action == "share":
            return bool(self.config.enable_share_hotkey)
        return True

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
        self._stop_requested.clear()
        self._startup_error = None
        cmd_queue: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self._cmd_queue = cmd_queue
        self._held_ptt = None
        self._active_down.clear()
        self._hook_thread_id = 0
        self._hook_handle = 0
        self._worker_thread = threading.Thread(
            target=self._command_worker,
            args=(cmd_queue,),
            daemon=True,
            name="wcu-hotkey-worker",
        )
        self._worker_thread.start()
        self._hook_thread = threading.Thread(
            target=self._hook_loop,
            daemon=True,
            name="wcu-hotkey-hook",
        )
        self._hook_thread.start()
        self._ready.wait(timeout=3.0)
        self._started = self._startup_error is None and self._hook_handle != 0
        return self._started

    def _handle_command(self, event: str, action: str) -> None:
        if event == "toggle" and action in ("audio", "video"):
            current = self.state.recording_mode
            if current is None:
                if not self.state.can_record_guidance():
                    return
                release_all_held_inputs()
                if self._on_record_start is not None:
                    try:
                        self._on_record_start()
                    except Exception:
                        logger.debug("on_record_start callback failed", exc_info=True)
                self.recorder.start(action)  # type: ignore[arg-type]
            elif current == action:
                self.recorder.stop()
            else:
                logger.debug(
                    "Ignoring %s toggle while %s recording is active", action, current
                )
        elif action in ("audio", "video") and event in ("down", "up"):
            if event == "down":
                if not self.state.can_record_guidance():
                    return
                release_all_held_inputs()
                if self._on_record_start is not None:
                    try:
                        self._on_record_start()
                    except Exception:
                        logger.debug("on_record_start callback failed", exc_info=True)
                self.recorder.start(action)  # type: ignore[arg-type]
            else:
                self.recorder.stop()
        elif action == "text" and event == "down":
            if not self.state.can_open_text_input():
                return
            if not self.state.text_input_open:
                release_all_held_inputs()
                if self._on_record_start is not None:
                    try:
                        self._on_record_start()
                    except Exception:
                        logger.debug("on_record_start callback failed", exc_info=True)
            if self._on_text_toggle is not None:
                self._on_text_toggle()
        elif action == "pause" and event == "down":
            paused = self.state.toggle_pause()
            if paused:
                release_all_held_inputs()
            play_beep("paused" if paused else "resumed", self.config.beeps_enabled)
            logger.info("WinComputerUse paused=%s (%s)", paused, self.config.key_pause.upper())
        elif action == "stop" and event == "down":
            release_all_held_inputs()
            self.recorder.abort()
            dropped = self.state.cancel_current_task()
            if dropped:
                delete_recording_files(
                    [c.path for c in dropped if c.path], self.config.recordings_dir
                )
            play_beep("stopped", self.config.beeps_enabled)
            logger.info(
                "WinComputerUse cancelled current task (%s); dropped %d pending clip(s)",
                self.config.key_stop.upper(),
                len(dropped),
            )
            if self._on_stop is not None:
                self._on_stop()
        elif action == "exit" and event == "down":
            release_all_held_inputs()
            play_beep("exited", self.config.beeps_enabled)
            logger.info("WinComputerUse ended session (%s)", self.config.key_exit.upper())
            if self._on_exit is not None:
                self._on_exit()
            else:
                self.state.deactivate_session(ended_by_user=True)
                self.recorder.abort()
        elif action == "mute" and event == "down":
            muted = self.state.toggle_tts_muted()
            if self._on_mute_toggle is not None:
                try:
                    self._on_mute_toggle(muted)
                except Exception:
                    logger.debug("on_mute_toggle callback failed", exc_info=True)
            play_beep("tts_muted" if muted else "tts_unmuted", self.config.beeps_enabled)
            logger.info("WinComputerUse tts_muted=%s (%s)", muted, self.config.key_mute.upper())
        elif action == "history" and event == "down":
            visible = self.state.toggle_tts_history()
            logger.info(
                "WinComputerUse tts_history_visible=%s (%s)",
                visible,
                self.config.key_history.upper(),
            )
        elif action == "share" and event == "down":
            if not self.config.enable_share_hotkey:
                return
            local_only = self.state.toggle_overlay_exclude_capture()
            if self._on_share_toggle is not None:
                try:
                    self._on_share_toggle(local_only)
                except Exception:
                    logger.debug("on_share_toggle callback failed", exc_info=True)
            play_beep(
                "overlay_local" if local_only else "overlay_shared",
                self.config.beeps_enabled,
            )
            logger.info(
                "WinComputerUse overlay_exclude_capture=%s (%s)",
                local_only,
                self.config.key_share.upper(),
            )

    def _handle_hook_key(
        self,
        w_param: int,
        vk: int,
        flags: int,
        get_mods: Callable[[], frozenset[str]],
    ) -> bool:
        """Process one low-level keyboard hook event; return True to swallow it."""
        if flags & LLKHF_INJECTED_MASK:
            return False
        is_toggle = self.config.recording_mode == "toggle"
        is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
        is_up = w_param in (WM_KEYUP, WM_SYSKEYUP)
        if is_down:
            if vk in self._active_down:
                return bool(self.config.swallow_hotkeys)
            action = self._match_binding(vk, get_mods())
            if action is not None and self.should_intercept_action(action):
                self._active_down[vk] = action
                if action in ("audio", "video"):
                    if is_toggle:
                        self._cmd_queue.put_nowait(("toggle", action))
                    elif self._held_ptt is None:
                        self._held_ptt = action
                        self._cmd_queue.put_nowait(("down", action))
                elif action in ("stop", "exit"):
                    self._held_ptt = None
                    self._cmd_queue.put_nowait(("down", action))
                else:
                    self._cmd_queue.put_nowait(("down", action))
                return bool(self.config.swallow_hotkeys)
        elif is_up and vk in self._active_down:
            action = self._active_down.pop(vk)
            if (
                not is_toggle
                and action in ("audio", "video")
                and self._held_ptt == action
            ):
                self._held_ptt = None
                self._cmd_queue.put_nowait(("up", action))
            return bool(self.config.swallow_hotkeys)
        return False

    def _command_worker(
        self,
        cmd_queue: queue.Queue[tuple[str, str] | None],
    ) -> None:
        while True:
            item = cmd_queue.get()
            if item is None:
                break
            event, action = item
            try:
                self._handle_command(event, action)
            except Exception as exc:
                logger.error("Hotkey command error (%s %s): %s", event, action, exc)

    def _hook_loop(self) -> None:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        user32.UnhookWindowsHookEx.restype = wintypes.BOOL
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = wintypes.SHORT
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT

        self._hook_thread_id = int(kernel32.GetCurrentThreadId())
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)

        def _proc(n_code: int, w_param: int, l_param: int) -> int:
            if n_code >= 0:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                if self._handle_hook_key(
                    int(w_param),
                    int(kb.vkCode),
                    int(kb.flags),
                    lambda: _get_active_modifiers(user32),
                ):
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
        if self._stop_requested.is_set():
            user32.UnhookWindowsHookEx(self._hook_handle)
            self._hook_handle = 0
            self._hook_thread_id = 0
            self._ready.set()
            return
        hotkey_desc = [
            f"{self.config.key_text.upper()}=text",
            f"{self.config.key_audio.upper()}=audio",
            f"{self.config.key_video.upper()}=video+audio",
            f"{self.config.key_pause.upper()}=pause/resume",
            f"{self.config.key_mute.upper()}=mute_tts",
            f"{self.config.key_history.upper()}=tts_history",
        ]
        if self.config.enable_share_hotkey:
            hotkey_desc.append(f"{self.config.key_share.upper()}=overlay_share")
        hotkey_desc.extend(
            [
                f"{self.config.key_stop.upper()}=stop/cancel",
                f"{self.config.key_exit.upper()}=exit",
            ]
        )
        logger.info(
            "Global hotkeys registered (%s mode): %s",
            self.config.recording_mode,
            ", ".join(hotkey_desc),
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
            self._hook_thread_id = 0

    def stop(self) -> None:
        if (
            not self._started
            and self._hook_thread is None
            and self._worker_thread is None
            and self._hook_handle == 0
        ):
            return
        self._stop_requested.set()
        self._started = False
        self._active_down.clear()
        self._held_ptt = None
        hook_thread = self._hook_thread
        worker_thread = self._worker_thread
        tid = self._hook_thread_id
        if sys.platform == "win32" and tid:
            with contextlib.suppress(Exception):
                post_thread_quit(tid)
        if hook_thread is not None and threading.current_thread() is not hook_thread:
            hook_thread.join(timeout=2.0)
        self._cmd_queue.put(None)
        if worker_thread is not None and threading.current_thread() is not worker_thread:
            worker_thread.join(timeout=2.0)
        self._hook_thread = None
        self._worker_thread = None
        self._hook_thread_id = 0
