"""Session lifecycle, timing, steering, guide-only mode, voice (TTS), border status, and managed highlights."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, ConfigDict

from ..app import (
    cleanup_and_attach_pending,
    cleanup_read_clips,
    ensure_session_active,
    get_app,
    json_response,
)
from ..app import stop_session as stop_session_ctrl
from ..media import get_default_input_device_info
from ..task_list import TaskStatus
from ..win32 import (
    get_dpi_awareness_mode,
    list_monitors,
    normalized_to_screen,
    resolve_monitor,
)
from ._common import (
    NON_DESTRUCTIVE_EFFECT_ANNOTATIONS,
    READ_ONLY_ANNOTATIONS,
    SESSION_CONTROL_ANNOTATIONS,
    guard_tool_call,
)
from ._labels import label_highlight


class SubtaskStepInput(BaseModel):
    """Single nested subtask item under a task checklist entry."""

    model_config = ConfigDict(extra="forbid")

    title: str
    status: TaskStatus = "pending"


class TaskStepInput(BaseModel):
    """Single task checklist item (with optional nested subtasks) for the top-right status card."""

    model_config = ConfigDict(extra="forbid")

    title: str
    status: TaskStatus = "pending"
    subtasks: list[SubtaskStepInput] | None = None


def register_session_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=SESSION_CONTROL_ANNOTATIONS)
    def start_session(
        ctx: Context,
        guide_only: bool = False,
        task: str = "",
    ) -> str:
        """Start a live session (show border overlay and enable F7/F8/F9/F10/Shift+F8/Shift+F9/Shift+F10/Ctrl+Shift+F10). Pass `guide_only=True` to block mutating actions or `task` to pin a persistent status label (e.g. 'Opening Firefox')."""
        app = get_app(ctx)
        newly_started = ensure_session_active(
            app,
            clear_cancel=True,
            guide_only=bool(guide_only) if guide_only else None,
            task=task.strip() or None,
        )
        payload: dict[str, Any] = {
            "ok": True,
            "session_active": app.state.session_active,
            "newly_started": newly_started,
            "guide_only": app.state.guide_only,
            "visual_status": app.state.visual_status(),
            "border_overlay": {
                "enabled": app.config.border_enabled,
                "running": bool(app.border and app.border.is_running),
                "exclude_from_capture": app.state.overlay_exclude_capture,
            },
            "hotkeys": {
                "enabled": not app.config.disable_hotkeys,
                "running": app.hotkeys.is_running,
                "error": app.hotkeys.startup_error,
            },
        }
        cleanup_and_attach_pending(payload, app)
        return json_response(payload)

    @mcp.tool(annotations=SESSION_CONTROL_ANNOTATIONS)
    def stop_session(ctx: Context) -> str:
        """End the live session: hide border overlay and highlights, release F7/F8/F9/F10/Shift+F8/Shift+F9/Shift+F10/Ctrl+Shift+F10, and clean read clips."""
        app = get_app(ctx)
        result = stop_session_ctrl(app, cleanup_clips=True)
        return json_response(result)

    @mcp.tool(annotations=SESSION_CONTROL_ANNOTATIONS)
    def set_guide_only(ctx: Context, enabled: bool) -> str:
        """Toggle guide-only mode (allows screenshot, ocr_screen, inspect_ui, highlight, speak, focus; blocks clicks/typing/clipboard-write/launch)."""
        app = get_app(ctx)
        blocked = guard_tool_call(app, check_guidance=False)
        if blocked is not None:
            return json_response(blocked)
        new_val = app.state.set_guide_only(enabled)
        payload: dict[str, Any] = {
            "ok": True,
            "guide_only": new_val,
            "visual_status": app.state.visual_status(),
        }
        cleanup_and_attach_pending(payload, app)
        return json_response(payload)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def wait(ctx: Context, seconds: float = 1.5) -> str:
        """Wait up to `seconds` (0.05..30) for UI/app loading; wakes immediately on pause, stop/cancel, or guidance. When combining with actions, prefer `action_sequence` with a `wait` step."""
        app = get_app(ctx)
        blocked = guard_tool_call(app, cleanup_clips=True, check_guidance=False)
        if blocked is not None:
            return json_response(blocked)
        with app.state.track_working("Waiting", hold_sec=app.config.working_hold_sec):
            result = app.state.interruptible_wait(seconds=seconds)
        return json_response(result)

    @mcp.tool(annotations=NON_DESTRUCTIVE_EFFECT_ANNOTATIONS)
    async def wait_for_guidance(
        ctx: Context,
        timeout_sec: float = 120.0,
        auto_stop_on_timeout: bool = True,
    ) -> str:
        """Block until the user sends text steering (F7) or finishes a toggle/push-to-talk audio (.mp3) or video+audio (.mp4) clip. Returns `status: 'recording_in_progress'` instead of timing out if the user is still typing or recording past the grace window."""
        app = get_app(ctx)
        ended = app.state.ended_blocker()
        if ended is not None:
            return json_response(ended)
        ensure_session_active(app)
        cleanup_read_clips(app)
        result = await app.state.wait_for_guidance_async(
            timeout_sec=max(1.0, min(600.0, timeout_sec))
        )
        if result.get("status") == "timeout" and auto_stop_on_timeout:
            stop_session_ctrl(app, cleanup_clips=True)
            result["session_active"] = False
            result["auto_stopped"] = True
            result["instruction"] = (
                "No guidance clip received before timeout; session was stopped "
                "automatically (border hidden and hotkeys released). Call "
                "start_session() to resume live mode."
            )
        return json_response(result)

    @mcp.tool(annotations=SESSION_CONTROL_ANNOTATIONS)
    def ack_guidance(ctx: Context, clips: list[str] | None = None) -> str:
        """Delete delivered F8/F9 guidance clips immediately after reading them via read_file."""
        app = get_app(ctx)
        deleted = cleanup_read_clips(app, targets=clips, min_age_sec=0.0, force=True)
        payload: dict[str, Any] = {"ok": True, "deleted": deleted, "count": len(deleted)}
        cleanup_and_attach_pending(payload, app)
        return json_response(payload)

    @mcp.tool(annotations=SESSION_CONTROL_ANNOTATIONS)
    def set_status(
        ctx: Context,
        status: Literal["ready", "working", "off"],
        detail: str = "",
    ) -> str:
        """Set border status: Green ('ready'), Orange ('working', where `detail` pins a persistent high-level task label like 'Opening Firefox' or clears it when empty), or hide & deactivate ('off')."""
        app = get_app(ctx)
        if status == "off":
            return json_response(stop_session_ctrl(app, cleanup_clips=True))
        if status == "working":
            blocked = app.state.cancel_blocker()
            if blocked is not None:
                return json_response(blocked)
        elif status == "ready":
            ended = app.state.ended_blocker()
            if ended is not None:
                return json_response(ended)
        ensure_session_active(app)
        vs = app.state.set_visual_activity(
            status=status,
            detail=detail,
            hold_sec=app.config.working_hold_sec,
        )
        payload: dict[str, Any] = {"ok": True, "visual_status": vs}
        cleanup_and_attach_pending(payload, app)
        return json_response(payload)

    @mcp.tool(annotations=SESSION_CONTROL_ANNOTATIONS)
    def set_tasks(
        ctx: Context,
        steps: list[TaskStepInput] | None = None,
        clear: bool = False,
    ) -> str:
        """Show or revise the top-right task checklist card (with optional nested `subtasks` per task). The active task auto-expands its subtasks on screen; call again anytime to edit, add, remove, reorder, skip, or mark steps failed when plans change or the user steers with F7/F8/F9. Pass `clear=True` to hide it."""
        app = get_app(ctx)
        if clear:
            ended = app.state.ended_blocker()
            if ended is not None:
                return json_response(ended)
            app.state.set_tasks([])
            payload: dict[str, Any] = {
                "ok": True,
                "tasks": [],
                "visual_status": app.state.visual_status(),
            }
            cleanup_and_attach_pending(payload, app)
            return json_response(payload)
        blocked = app.state.cancel_blocker()
        if blocked is not None:
            return json_response(blocked)
        ensure_session_active(app)
        raw_steps: list[dict[str, Any]] = []
        for s in steps or []:
            entry: dict[str, Any] = {"title": s.title, "status": s.status}
            if s.subtasks:
                entry["subtasks"] = [
                    {"title": sub.title, "status": sub.status} for sub in s.subtasks
                ]
            raw_steps.append(entry)
        updated = app.state.set_tasks(raw_steps)
        payload = {
            "ok": True,
            "tasks": updated,
            "visual_status": app.state.visual_status(),
        }
        cleanup_and_attach_pending(payload, app)
        return json_response(payload)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def get_status(ctx: Context) -> str:
        """Strictly read-only status (never drains or deletes clips): session state, border, hotkeys, monitors, mic, queued clips."""
        app = get_app(ctx)
        kt = app.config.key_text.upper()
        ka = app.config.key_audio.upper()
        kv = app.config.key_video.upper()
        kp = app.config.key_pause.upper()
        km = app.config.key_mute.upper()
        kh = app.config.key_history.upper()
        ksh = app.config.key_share.upper()
        ks = app.config.key_stop.upper()
        ke = app.config.key_exit.upper()
        is_toggle = app.config.recording_mode == "toggle"
        rec_verb = "tap to start/stop recording" if is_toggle else "hold to record"
        bindings: dict[str, str] = {
            kt: "tap to open/close floating text steering box (Enter to send, Shift+Enter for newline, Esc to cancel)",
            ka: f"{rec_verb} audio (.mp3) anytime during an active session (including working or paused)",
            kv: f"{rec_verb} screen + cursor + audio (.mp4) anytime during an active session (including working or paused)",
            kp: "tap to pause / resume agent input",
            km: "tap to mute / unmute TTS audio (keeps subtitles visible)",
            kh: "tap to toggle on-screen TTS speech history overlay",
        }
        if app.config.enable_share_hotkey:
            bindings[ksh] = (
                "tap to toggle overlays between screen-share visible (AI-shielded) and local-only hidden"
            )
        bindings[ks] = "tap to cancel current task and wait for new recording"
        bindings[ke] = "tap to end the session completely (hide border, release hotkeys, stop agent)"
        payload: dict[str, Any] = {
            "ok": True,
            "session_active": app.state.session_active,
            "guide_only": app.state.guide_only,
            "session_idle_timeout_sec": app.config.session_idle_timeout_sec,
            "session_working_idle_timeout_sec": app.config.session_working_idle_timeout_sec,
            "dpi_awareness": get_dpi_awareness_mode(),
            "state": app.state.snapshot(),
            "visual_status": app.state.visual_status(),
            "border_overlay": {
                "enabled": app.config.border_enabled,
                "running": bool(app.border and app.border.is_running),
                "exclude_from_capture": app.state.overlay_exclude_capture,
            },
            "overlay_exclude_capture": app.state.overlay_exclude_capture,
            "subtitles_enabled": app.config.subtitles_enabled,
            "tts_muted": app.state.tts_muted,
            "tts_history_visible": app.state.tts_history_visible,
            "tts": app.tts.status() if hasattr(app.tts, "status") else {},
            "click_feedback": app.config.click_feedback,
            "hotkeys": {
                "enabled": not app.config.disable_hotkeys,
                "running": app.hotkeys.is_running,
                "error": app.hotkeys.startup_error,
                "recording_mode": app.config.recording_mode,
                "bindings": bindings,
            },
            "monitor_mode": app.config.monitor_mode,
            "monitors": list_monitors(),
            "audio_input": get_default_input_device_info(app.config.audio_device),
            "recordings_dir": str(app.config.recordings_dir),
            "auto_delete_after_read": app.config.auto_delete_after_read,
            "auto_delete_grace_sec": app.config.auto_delete_grace_sec,
            "silence_threshold_db": app.config.silence_threshold_db,
            "recent_clips": app.state.recent_clips(),
            "pending_guidance": app.state.peek_pending(),
        }
        return json_response(payload)

    @mcp.tool(annotations=NON_DESTRUCTIVE_EFFECT_ANNOTATIONS)
    def speak(
        ctx: Context,
        text: str,
        rate: int = 1,
        interrupt: bool = True,
        voice: str = "",
        lang: str = "",
    ) -> str:
        """Speak a brief status update or question aloud using offline CPU-only dual Kokoro ONNX neural TTS (v1.0 for English, v1.1-zh with Mandarin tone sandhi and Taiwan pronunciation overrides for Chinese, with automatic SAPI fallback) and display a bottom-center subtitle overlay (non-blocking). Optional `voice` and `lang` override defaults; Mandarin Chinese is auto-detected with Taiwan Traditional Chinese (`s2twp`) subtitles and vocabulary."""
        app = get_app(ctx)
        blocked = guard_tool_call(app)
        if blocked is not None:
            return json_response(blocked)
        req_voice = voice.strip() or None
        req_lang = lang.strip() or None
        prepare_fn = getattr(app.tts, "prepare_display_text", None)
        display_text = (
            prepare_fn(text, voice=req_voice, lang=req_lang)
            if callable(prepare_fn)
            else text
        )
        with app.state.track_working("Speaking", hold_sec=app.config.working_hold_sec):
            ok = app.tts.speak(
                text=text,
                rate=rate,
                interrupt=interrupt,
                voice=req_voice,
                lang=req_lang,
            )
        payload: dict[str, Any] = {
            "ok": ok,
            "spoken": display_text,
            "muted": bool(getattr(app.tts, "muted", app.state.tts_muted)),
            "backend": getattr(app.tts, "active_backend", "sapi"),
            "subtitles_enabled": app.config.subtitles_enabled,
        }
        cleanup_and_attach_pending(payload, app)
        return json_response(payload)

    @mcp.tool(annotations=SESSION_CONTROL_ANNOTATIONS)
    def highlight(
        ctx: Context,
        x: float | None = None,
        y: float | None = None,
        width: float = 80,
        height: float = 60,
        box: list[float] | None = None,
        centered: bool = False,
        label: str = "",
        color: str = "#FF3B30",
        duration_ms: int = 2500,
        monitor: str = "active",
        replace: bool = True,
        clear: bool = False,
        exclude_from_capture: bool | None = None,
    ) -> str:
        """Show a managed click-through highlight box (`x,y,width,height` or `box=[x,y,w,h]`, optional `centered`), or `clear=True` to dismiss."""
        app = get_app(ctx)
        if clear:
            cleared = app.highlights.clear()
            payload: dict[str, Any] = {"ok": True, "cleared": cleared}
            cleanup_and_attach_pending(payload, app)
            return json_response(payload)

        blocked = guard_tool_call(app)
        if blocked is not None:
            return json_response(blocked)

        if box is not None:
            if len(box) != 4:
                return json_response({"ok": False, "error": "box must be [x, y, width, height]"})
            bx, by, bw, bh = (float(v) for v in box)
        elif x is not None and y is not None:
            bx, by, bw, bh = float(x), float(y), float(width), float(height)
        else:
            return json_response({"ok": False, "error": "Provide either x & y, box=[x,y,w,h], or clear=True"})

        if centered:
            bx = bx - (bw / 2.0)
            by = by - (bh / 2.0)

        with app.state.track_working(
            label_highlight(label),
            hold_sec=app.config.working_hold_sec,
        ):
            mon = resolve_monitor(monitor)
            px, py = normalized_to_screen(bx, by, mon)
            pw = max(24, round((max(1.0, bw) / 1000.0) * mon["width"]))
            ph = max(24, round((max(1.0, bh) / 1000.0) * mon["height"]))
            ok = app.highlights.show(
                px=px,
                py=py,
                width=pw,
                height=ph,
                label=label,
                color=color,
                duration_ms=duration_ms,
                replace=replace,
                exclude_from_capture=exclude_from_capture,
                wait=False,
            )
        payload = {
            "ok": ok,
            "screen_rect": {"x": px, "y": py, "width": pw, "height": ph},
            "label": label,
            "duration_ms": duration_ms,
            "replace": replace,
            "exclude_from_capture": (
                app.state.overlay_exclude_capture
                if exclude_from_capture is None
                else bool(exclude_from_capture)
            ),
        }
        cleanup_and_attach_pending(payload, app)
        return json_response(payload)

    @mcp.tool(annotations=SESSION_CONTROL_ANNOTATIONS)
    def set_paused(ctx: Context, paused: bool) -> str:
        """Explicitly pause or resume agent mouse/keyboard/window input (same state toggled by pause hotkey)."""
        app = get_app(ctx)
        blocked = guard_tool_call(app, check_guidance=False)
        if blocked is not None:
            return json_response(blocked)
        new_state = app.state.set_paused(paused)
        payload: dict[str, Any] = {"ok": True, "paused": new_state}
        cleanup_and_attach_pending(payload, app)
        return json_response(payload)
