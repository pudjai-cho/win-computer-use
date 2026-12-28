"""Thread-safe overlay capture affinity registry and ref-counted AI Capture Shield."""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from ctypes import wintypes
from dataclasses import dataclass

logger = logging.getLogger(__name__)

WDA_NONE = 0x00000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

DEFAULT_SHIELD_PRE_FLUSHES = 2
DEFAULT_SHIELD_SETTLE_SEC = 0.015
DEFAULT_SHIELD_POST_FLUSHES = 1

ScreenRect = tuple[int, int, int, int]  # (left, top, right, bottom) in virtual desktop px


def _set_window_display_affinity(hwnd: int, affinity: int) -> bool:
    if not hwnd or sys.platform != "win32":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        return bool(user32.SetWindowDisplayAffinity(wintypes.HWND(hwnd), wintypes.DWORD(affinity)))
    except Exception:
        return False


def _dwm_flush_once() -> bool:
    if sys.platform != "win32":
        return False
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        dwmapi.DwmFlush.argtypes = []
        dwmapi.DwmFlush.restype = ctypes.c_long
        return int(dwmapi.DwmFlush()) == 0
    except Exception:
        return False


def _settle_dwm(
    pre_flushes: int = DEFAULT_SHIELD_PRE_FLUSHES,
    settle_sec: float = DEFAULT_SHIELD_SETTLE_SEC,
    post_flushes: int = DEFAULT_SHIELD_POST_FLUSHES,
) -> None:
    if sys.platform != "win32":
        return
    flushed_any = False
    for _ in range(max(0, int(pre_flushes))):
        if _dwm_flush_once():
            flushed_any = True
    eff_settle = max(0.0, float(settle_sec))
    if eff_settle > 0.0:
        time.sleep(eff_settle)
    for _ in range(max(0, int(post_flushes))):
        if _dwm_flush_once():
            flushed_any = True
    if not flushed_any and eff_settle < 0.03:
        time.sleep(0.03 - eff_settle)


@dataclass
class _OverlayEntry:
    base_exclude: bool
    pinned_exclude: bool | None
    currently_excluded: bool
    rects: tuple[ScreenRect, ...]


class CaptureShieldHandle:
    """Idempotent handle releasing one reference on an `OverlayCaptureRegistry` shield."""

    def __init__(self, registry: OverlayCaptureRegistry) -> None:
        self._registry = registry
        self._lock = threading.Lock()
        self._released = False

    def release(self) -> None:
        with self._lock:
            if self._released:
                return
            self._released = True
        self._registry.release_shield()

    def __enter__(self) -> CaptureShieldHandle:
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self.release()


class OverlayCaptureRegistry:
    """Tracks active overlay HWNDs/rects and coordinates ref-counted capture exclusion."""

    def __init__(
        self,
        *,
        default_exclude: bool = False,
        set_affinity_fn: Callable[[int, int], bool] | None = None,
        settle_fn: Callable[[int, float, int], None] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._entries: dict[int, _OverlayEntry] = {}
        self._shield_depth = 0
        self._dwm_settled = threading.Event()
        self._dwm_settled.set()
        self._default_exclude = bool(default_exclude)
        self._set_affinity_fn = (
            _set_window_display_affinity if set_affinity_fn is None else set_affinity_fn
        )
        self._settle_fn = _settle_dwm if settle_fn is None else settle_fn

    @property
    def default_exclude(self) -> bool:
        with self._lock:
            return self._default_exclude

    def set_default_exclude(self, exclude: bool, *, apply_existing: bool = False) -> None:
        val = bool(exclude)
        with self._lock:
            self._default_exclude = val
            if not apply_existing:
                return
            for hwnd, entry in list(self._entries.items()):
                if entry.pinned_exclude is not None:
                    continue
                entry.base_exclude = val
                desired = entry.base_exclude or (self._shield_depth > 0)
                if desired != entry.currently_excluded:
                    affinity = WDA_EXCLUDEFROMCAPTURE if desired else WDA_NONE
                    self._set_affinity_fn(hwnd, affinity)
                    entry.currently_excluded = desired

    def register(
        self,
        hwnd: int,
        *,
        base_exclude: bool | None = None,
        rects: Sequence[ScreenRect] = (),
        warn_on_fail: bool = False,
    ) -> bool:
        hwnd_int = int(hwnd)
        with self._lock:
            pinned = None if base_exclude is None else bool(base_exclude)
            eff_base = self._default_exclude if pinned is None else pinned
            desired = eff_base or (self._shield_depth > 0)
            ok = True
            if desired:
                ok = bool(self._set_affinity_fn(hwnd_int, WDA_EXCLUDEFROMCAPTURE))
                if not ok and warn_on_fail:
                    logger.warning("SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) unsupported/failed")
            self._entries[hwnd_int] = _OverlayEntry(
                base_exclude=eff_base,
                pinned_exclude=pinned,
                currently_excluded=desired,
                rects=tuple(rects),
            )
            return ok

    def unregister(self, hwnd: int) -> None:
        with self._lock:
            self._entries.pop(int(hwnd), None)

    def update_rects(self, hwnd: int, rects: Sequence[ScreenRect]) -> None:
        hwnd_int = int(hwnd)
        with self._lock:
            entry = self._entries.get(hwnd_int)
            if entry is not None:
                entry.rects = tuple(rects)

    def get_visible_rects(self) -> list[ScreenRect]:
        with self._lock:
            if self._shield_depth > 0:
                return []
            out: list[ScreenRect] = []
            for entry in self._entries.values():
                if not entry.currently_excluded and not entry.base_exclude:
                    out.extend(entry.rects)
            return out

    def acquire_shield(
        self,
        *,
        pre_flushes: int = DEFAULT_SHIELD_PRE_FLUSHES,
        settle_sec: float = DEFAULT_SHIELD_SETTLE_SEC,
        post_flushes: int = DEFAULT_SHIELD_POST_FLUSHES,
    ) -> CaptureShieldHandle:
        with self._lock:
            self._shield_depth += 1
            flipped_any = False
            for hwnd, entry in list(self._entries.items()):
                if not entry.currently_excluded:
                    self._set_affinity_fn(hwnd, WDA_EXCLUDEFROMCAPTURE)
                    entry.currently_excluded = True
                    flipped_any = True
            need_settle = flipped_any
            if need_settle:
                self._dwm_settled.clear()
            settled_evt = self._dwm_settled

        if need_settle:
            try:
                self._settle_fn(pre_flushes, settle_sec, post_flushes)
            finally:
                settled_evt.set()
        else:
            settled_evt.wait(timeout=0.5)
        return CaptureShieldHandle(self)

    def release_shield(self) -> None:
        with self._lock:
            if self._shield_depth <= 0:
                return
            self._shield_depth -= 1
            if self._shield_depth == 0:
                for hwnd, entry in list(self._entries.items()):
                    if not entry.base_exclude and entry.currently_excluded:
                        self._set_affinity_fn(hwnd, WDA_NONE)
                        entry.currently_excluded = False
                self._dwm_settled.set()

    @contextlib.contextmanager
    def capture_shield(
        self,
        *,
        pre_flushes: int = DEFAULT_SHIELD_PRE_FLUSHES,
        settle_sec: float = DEFAULT_SHIELD_SETTLE_SEC,
        post_flushes: int = DEFAULT_SHIELD_POST_FLUSHES,
    ) -> Iterator[CaptureShieldHandle]:
        handle = self.acquire_shield(
            pre_flushes=pre_flushes,
            settle_sec=settle_sec,
            post_flushes=post_flushes,
        )
        try:
            yield handle
        finally:
            handle.release()


_REGISTRY = OverlayCaptureRegistry()


def get_default_exclude_from_capture() -> bool:
    return _REGISTRY.default_exclude


def set_default_exclude_from_capture(exclude: bool, *, apply_existing: bool = False) -> None:
    _REGISTRY.set_default_exclude(exclude, apply_existing=apply_existing)


def register_overlay(
    hwnd: int,
    *,
    base_exclude: bool | None = None,
    rects: Sequence[ScreenRect] = (),
    warn_on_fail: bool = False,
) -> bool:
    return _REGISTRY.register(
        hwnd,
        base_exclude=base_exclude,
        rects=rects,
        warn_on_fail=warn_on_fail,
    )


def unregister_overlay(hwnd: int) -> None:
    _REGISTRY.unregister(hwnd)


def update_overlay_rects(hwnd: int, rects: Sequence[ScreenRect]) -> None:
    _REGISTRY.update_rects(hwnd, rects)


def get_visible_overlay_rects() -> list[ScreenRect]:
    return _REGISTRY.get_visible_rects()


def acquire_capture_shield_handle(
    *,
    pre_flushes: int = DEFAULT_SHIELD_PRE_FLUSHES,
    settle_sec: float = DEFAULT_SHIELD_SETTLE_SEC,
    post_flushes: int = DEFAULT_SHIELD_POST_FLUSHES,
) -> CaptureShieldHandle:
    return _REGISTRY.acquire_shield(
        pre_flushes=pre_flushes,
        settle_sec=settle_sec,
        post_flushes=post_flushes,
    )


@contextlib.contextmanager
def capture_shield(
    *,
    pre_flushes: int = DEFAULT_SHIELD_PRE_FLUSHES,
    settle_sec: float = DEFAULT_SHIELD_SETTLE_SEC,
    post_flushes: int = DEFAULT_SHIELD_POST_FLUSHES,
) -> Iterator[CaptureShieldHandle]:
    with _REGISTRY.capture_shield(
        pre_flushes=pre_flushes,
        settle_sec=settle_sec,
        post_flushes=post_flushes,
    ) as handle:
        yield handle


__all__ = [
    "CaptureShieldHandle",
    "DEFAULT_SHIELD_POST_FLUSHES",
    "DEFAULT_SHIELD_PRE_FLUSHES",
    "DEFAULT_SHIELD_SETTLE_SEC",
    "OverlayCaptureRegistry",
    "ScreenRect",
    "WDA_EXCLUDEFROMCAPTURE",
    "WDA_NONE",
    "acquire_capture_shield_handle",
    "capture_shield",
    "get_default_exclude_from_capture",
    "get_visible_overlay_rects",
    "register_overlay",
    "set_default_exclude_from_capture",
    "unregister_overlay",
    "update_overlay_rects",
]
