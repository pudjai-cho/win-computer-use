"""Shared AppContext, session activation/teardown, and post-read clip cleanup helpers."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from mcp.server.mcpserver import Context

from ._state_payloads import guidance_read_instruction
from .config import ComputerUseConfig
from .media import (
    HotkeyManager,
    MediaRecorder,
    WindowsTTS,
    delete_recording_files,
    sweep_recordings_dir,
)
from .state import SessionState
from .win32 import (
    HighlightManager,
    StatusBorderOverlay,
    TextInputPopup,
    WindowsOCR,
    WindowsUIA,
    release_all_held_inputs,
)

logger = logging.getLogger(__name__)


@dataclass
class AppContext:
    config: ComputerUseConfig
    state: SessionState
    recorder: MediaRecorder
    hotkeys: HotkeyManager
    tts: WindowsTTS
    uia: WindowsUIA
    ocr: WindowsOCR = field(default_factory=WindowsOCR)
    highlights: HighlightManager = field(default_factory=HighlightManager)
    border: StatusBorderOverlay | None = None
    text_input: TextInputPopup | None = None
    _session_lock: threading.Lock = field(default_factory=threading.Lock)
    _watchdog_stop: threading.Event | None = None
    _watchdog_thread: threading.Thread | None = None
    _watchdog_poll_sec: float = 5.0


def get_app(ctx: Context) -> AppContext:
    return ctx.request_context.lifespan_context  # type: ignore[return-value]


def json_response(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def cleanup_read_clips(
    app: AppContext,
    targets: Sequence[str] | None = None,
    min_age_sec: float | None = None,
    force: bool = False,
) -> list[str]:
    """Delete previously delivered guidance clips safely inside recordings_dir."""
    if not force and not targets and not app.config.auto_delete_after_read:
        return []
    age = (
        0.0
        if targets
        else (app.config.auto_delete_grace_sec if min_age_sec is None else min_age_sec)
    )
    popped = app.state.pop_delivered_for_cleanup(
        targets=targets,
        min_age_sec=age,
        scale_by_duration=(not force and not targets),
    )
    if not popped:
        return []
    return delete_recording_files([c.path for c in popped], app.config.recordings_dir)


def sweep_orphaned_recordings(
    app: AppContext,
    *,
    include_temp: bool = False,
    force: bool = False,
) -> list[str]:
    """Delete untracked recording files on disk that are not pending, delivered, or active."""
    if not force and not app.config.auto_delete_after_read:
        return []
    active_rec_paths = app.recorder.active_paths()
    keep_paths = app.state.tracked_clip_paths() + active_rec_paths
    safe_include_temp = (
        include_temp and not active_rec_paths and not app.state.encoding_in_progress
    )
    return sweep_recordings_dir(
        app.config.recordings_dir,
        keep_paths=keep_paths,
        include_temp=safe_include_temp,
    )


def _start_idle_watchdog_locked(app: AppContext) -> None:
    timeout_sec = app.config.session_idle_timeout_sec
    working_timeout_sec = app.config.session_working_idle_timeout_sec
    ttl_cleanup = (
        app.config.auto_delete_after_read and app.config.auto_delete_delivered_ttl_sec > 0
    )
    if timeout_sec <= 0 and working_timeout_sec <= 0 and not ttl_cleanup:
        return
    poll_sec = max(0.02, float(app._watchdog_poll_sec))
    stop_evt = threading.Event()
    app._watchdog_stop = stop_evt

    def _loop() -> None:
        while not stop_evt.wait(timeout=poll_sec):
            if (
                app.config.auto_delete_after_read
                and app.config.auto_delete_delivered_ttl_sec > 0
            ):
                cleanup_read_clips(
                    app, min_age_sec=app.config.auto_delete_delivered_ttl_sec
                )
            if (timeout_sec > 0 or working_timeout_sec > 0) and app.state.is_idle_expired(
                timeout_sec, working_idle_timeout_sec=working_timeout_sec
            ):
                logger.info(
                    "WinComputerUse idle expired (idle=%.0fs, working=%.0fs); stopping session automatically",
                    timeout_sec,
                    working_timeout_sec,
                )
                stop_session(app, cleanup_clips=True)
                return

    t = threading.Thread(target=_loop, daemon=True, name="wcu-idle-watchdog")
    app._watchdog_thread = t
    t.start()


def _ensure_runtime_components_locked(app: AppContext) -> None:
    if not app.config.disable_hotkeys and not app.hotkeys.is_running and not app.hotkeys.start():
        logger.warning("Hotkeys did not start: %s", app.hotkeys.startup_error)
    if (
        app.border is not None
        and app.config.border_enabled
        and not app.border.is_running
        and not app.border.start()
    ):
        logger.warning("Status border did not start: %s", app.border.startup_error)


def ensure_session_active(
    app: AppContext,
    *,
    clear_cancel: bool = False,
    guide_only: bool | None = None,
    task: str | None = None,
) -> bool:
    """Activate border overlay, hotkeys, and idle watchdog on first session action."""
    cleaned_task = task.strip() if task is not None else None
    with app._session_lock:
        app.state.touch_activity()
        if app.state.session_active:
            if clear_cancel:
                app.state.clear_cancel()
                app.state.set_visual_activity("working", detail=cleaned_task or "", hold_sec=0.0)
            elif cleaned_task:
                app.state.set_visual_activity("working", detail=cleaned_task, hold_sec=0.0)
            if guide_only is not None:
                app.state.set_guide_only(guide_only)
            _ensure_runtime_components_locked(app)
            return False
        app.state.activate_session(guide_only=guide_only, task=cleaned_task or None)
        swept = sweep_orphaned_recordings(app, include_temp=True)
        if swept:
            logger.info("Swept %d orphaned recording(s) on session start", len(swept))
        _ensure_runtime_components_locked(app)
        _start_idle_watchdog_locked(app)
        if app.config.prewarm_workers:
            def _prewarm() -> None:
                for worker in (app.uia, app.ocr):
                    warm_fn = getattr(worker, "warm", None)
                    if callable(warm_fn):
                        try:
                            warm_fn()
                        except Exception:
                            logger.debug("Worker pre-warm failed", exc_info=True)

            threading.Thread(target=_prewarm, daemon=True, name="wcu-prewarm").start()
        logger.info("WinComputerUse session activated")
        return True


def stop_session(
    app: AppContext,
    cleanup_clips: bool = True,
    *,
    ended_by_user: bool = False,
) -> dict[str, Any]:
    """Deactivate border overlay, highlights, global hotkeys, and optionally delete read clips."""
    with app._session_lock:
        if app._watchdog_stop is not None:
            app._watchdog_stop.set()
            app._watchdog_stop = None
        wt = app._watchdog_thread
        app._watchdog_thread = None
        if wt is not None and threading.current_thread() is not wt:
            wt.join(timeout=1.0)

        steps: list[tuple[str, Any]] = []
        if ended_by_user:
            # Flip ended_by_user before aborting recorder so blocked waiters wake with the exit reason.
            steps.append(
                (
                    "state.deactivate_session",
                    lambda: app.state.deactivate_session(ended_by_user=True),
                )
            )
        def _stop_tts() -> None:
            stop_fn = getattr(app.tts, "stop", None)
            if callable(stop_fn):
                stop_fn()

        steps.extend(
            [
                ("input.release_held", release_all_held_inputs),
                ("tts.stop", _stop_tts),
                (
                    "text_input.close",
                    app.text_input.close if app.text_input is not None else (lambda: None),
                ),
                ("recorder.abort", app.recorder.abort),
                ("hotkeys.stop", app.hotkeys.stop),
                ("highlights.clear", app.highlights.clear),
                (
                    "border.stop",
                    app.border.stop if app.border is not None else (lambda: None),
                ),
            ]
        )
        if not ended_by_user:
            steps.append(
                (
                    "state.deactivate_session",
                    lambda: app.state.deactivate_session(ended_by_user=False),
                )
            )

        for label, fn in steps:
            try:
                fn()
            except Exception:
                logger.exception("Error during stop_session step %s", label)

        deleted: list[str] = []
        if cleanup_clips and app.config.auto_delete_after_read:
            app.state.drain_pending()
            cleaned = cleanup_read_clips(app, min_age_sec=0.0, force=True)
            swept = sweep_orphaned_recordings(app, include_temp=True, force=True)
            seen: set[str] = set()
            for p in (*cleaned, *swept):
                key = p.lower()
                if key not in seen:
                    seen.add(key)
                    deleted.append(p)

        logger.info("WinComputerUse session stopped (dormant, ended_by_user=%s)", ended_by_user)
        payload: dict[str, Any] = {"ok": True, "session_active": False, "deleted": deleted}
        if ended_by_user:
            payload["ended_by_user"] = True
        return payload


def attach_pending(payload: dict[str, Any], state: SessionState) -> dict[str, Any]:
    pending = state.drain_pending()
    if pending:
        payload["pending_guidance"] = pending
        payload["instruction"] = guidance_read_instruction(pending)
    else:
        payload["pending_guidance"] = []
    return payload


def cleanup_and_attach_pending(payload: dict[str, Any], app: AppContext) -> dict[str, Any]:
    """Auto-clean expired delivered clips before draining newly pending guidance."""
    cleanup_read_clips(app)
    return attach_pending(payload, app.state)
