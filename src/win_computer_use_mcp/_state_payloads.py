"""Pure blocker/wait payload builders and shared guidance-wait step evaluation."""

from __future__ import annotations

import time
from typing import Any

CANCELLED_TASK_MSG = (
    "User pressed the Stop hotkey (Shift+F10) to cancel all current tasks. "
    "Abandon the previous task immediately and call wait_for_guidance() to "
    "wait for a new F8/F9 recording (or start_session() only if the user "
    "gives a new task in chat)."
)
CANCELLED_WAIT_MSG = (
    "User pressed the Stop hotkey to cancel all current tasks. "
    "Abandon the current task immediately and call "
    "wait_for_guidance() to wait for a new F8/F9 recording."
)
ENDED_SESSION_MSG = (
    "User pressed the Exit hotkey (Ctrl+Shift+F10) to end the session completely "
    "(border hidden and hotkeys released). Stop completely and do NOT call "
    "wait_for_guidance() or any desktop tool again until the user asks to start "
    "a new session in chat."
)
ENDED_WAIT_MSG = (
    "User pressed the Exit hotkey (Ctrl+Shift+F10) to end the session completely. "
    "Stop completely and do NOT call wait_for_guidance() or any desktop tool again "
    "until the user asks to start a new session in chat."
)
READ_GUIDANCE_MSG = "Call read_file on each path in pending_guidance before acting."


def cancelled_blocker_payload() -> dict[str, Any]:
    return {
        "blocked": True,
        "cancelled": True,
        "reason": "cancelled_by_user",
        "message": CANCELLED_TASK_MSG,
        "pending_guidance": [],
    }


def ended_blocker_payload() -> dict[str, Any]:
    return {
        "blocked": True,
        "cancelled": True,
        "ended_by_user": True,
        "session_active": False,
        "reason": "session_ended_by_user",
        "message": ENDED_SESSION_MSG,
        "pending_guidance": [],
    }


def paused_blocker_payload(pending: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "blocked": True,
        "reason": "paused_by_user_f10",
        "message": "Agent input is paused. Do not retry until resumed.",
        "pending_guidance": pending,
    }


def _attach_recording_fields(
    payload: dict[str, Any],
    mode: str | None = None,
    elapsed_sec: float | None = None,
) -> dict[str, Any]:
    if mode is not None:
        payload["recording_mode"] = mode
    if elapsed_sec is not None:
        payload["recording_elapsed_sec"] = round(max(0.0, float(elapsed_sec)), 1)
    return payload


def recording_in_progress_blocker_payload(
    mode: str | None = None,
    elapsed_sec: float | None = None,
) -> dict[str, Any]:
    return _attach_recording_fields(
        {
            "blocked": True,
            "reason": "recording_in_progress",
            "session_active": True,
            "recording_in_progress": True,
            "message": (
                "User is still recording or saving a guidance clip (F8/F9). "
                "Action was skipped; call wait_for_guidance() to keep waiting "
                "until the clip finishes."
            ),
            "pending_guidance": [],
        },
        mode=mode,
        elapsed_sec=elapsed_sec,
    )


def interrupted_recording_blocker_payload(pending: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "blocked": True,
        "reason": "user_interrupted_with_guidance",
        "message": (
            "User spoke/recorded during action. Action was skipped; "
            "immediately call read_file on each pending_guidance path."
        ),
        "pending_guidance": pending,
    }


def pending_guidance_blocker_payload(pending: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "blocked": True,
        "reason": "pending_guidance_must_be_read_first",
        "message": (
            "Unread user guidance is queued. Action was skipped; "
            "immediately call read_file on each pending_guidance path first."
        ),
        "pending_guidance": pending,
    }


def guide_only_blocker_payload(pending: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "blocked": True,
        "reason": "guide_only_mode",
        "message": (
            "Session is in guide-only mode (mutating mouse/keyboard/clipboard/launch "
            "actions are blocked). Use observation/pointing tools (screenshot, ocr_screen, "
            "inspect_ui, highlight, speak, window_action focus) or call "
            "set_guide_only(false) if the user asks."
        ),
        "pending_guidance": pending,
    }


def format_guidance_result(
    *,
    received: bool,
    superseded: bool,
    paused: bool,
    clips: list[dict[str, Any]],
    ended_by_user: bool = False,
    recording_in_progress: bool = False,
    recording_mode: str | None = None,
    recording_elapsed_sec: float | None = None,
) -> dict[str, Any]:
    if ended_by_user:
        return {
            "status": "session_ended_by_user",
            "ended_by_user": True,
            "session_active": False,
            "paused": False,
            "pending_guidance": [],
            "instruction": ENDED_SESSION_MSG,
        }
    if received:
        return {
            "status": "guidance_received",
            "paused": paused,
            "pending_guidance": clips,
            "instruction": (
                "Call read_file on each path in pending_guidance to hear/watch "
                "the user's guidance, then call ack_guidance()."
            ),
        }
    if superseded:
        return {
            "status": "interrupted",
            "paused": paused,
            "pending_guidance": [],
            "instruction": (
                "Listening was interrupted because the session became active or stopped."
            ),
        }
    if recording_in_progress:
        return _attach_recording_fields(
            {
                "status": "recording_in_progress",
                "session_active": True,
                "auto_stopped": False,
                "paused": paused,
                "recording_in_progress": True,
                "pending_guidance": [],
                "instruction": (
                    "User is still recording or saving a guidance clip (F8/F9). "
                    "Do NOT stop the session — call wait_for_guidance() immediately "
                    "to keep waiting until the clip finishes."
                ),
            },
            mode=recording_mode,
            elapsed_sec=recording_elapsed_sec,
        )
    return {
        "status": "timeout",
        "paused": paused,
        "pending_guidance": [],
        "instruction": (
            "No guidance clip received before timeout. Check in with the user "
            "or call wait_for_guidance again if staying in live mode."
        ),
    }


def wait_cancelled_payload(start: float) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "cancelled_by_user",
        "cancelled": True,
        "elapsed_sec": round(time.monotonic() - start, 3),
        "paused": False,
        "pending_guidance": [],
        "instruction": CANCELLED_WAIT_MSG,
    }


def wait_ended_payload(start: float) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "session_ended_by_user",
        "cancelled": True,
        "ended_by_user": True,
        "session_active": False,
        "elapsed_sec": round(time.monotonic() - start, 3),
        "paused": False,
        "pending_guidance": [],
        "instruction": ENDED_WAIT_MSG,
    }


def wait_guidance_payload(
    start: float,
    paused: bool,
    pending: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "interrupted_by_guidance",
        "elapsed_sec": round(time.monotonic() - start, 3),
        "paused": paused,
        "pending_guidance": pending,
        "instruction": READ_GUIDANCE_MSG,
    }


def wait_recording_in_progress_payload(
    start: float,
    paused: bool,
    mode: str | None = None,
    elapsed_sec: float | None = None,
) -> dict[str, Any]:
    return _attach_recording_fields(
        {
            "ok": True,
            "status": "recording_in_progress",
            "elapsed_sec": round(time.monotonic() - start, 3),
            "paused": paused,
            "recording_in_progress": True,
            "pending_guidance": [],
            "instruction": (
                "User is still recording or saving a guidance clip (F8/F9). "
                "Do NOT stop the session — call wait_for_guidance() immediately "
                "to keep waiting until the clip finishes."
            ),
        },
        mode=mode,
        elapsed_sec=elapsed_sec,
    )


def wait_paused_payload(start: float) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "interrupted_by_pause",
        "elapsed_sec": round(time.monotonic() - start, 3),
        "paused": True,
        "pending_guidance": [],
    }


def wait_completed_payload(start: float, paused: bool) -> dict[str, Any]:
    return {
        "ok": True,
        "status": "completed",
        "elapsed_sec": round(time.monotonic() - start, 3),
        "paused": paused,
        "pending_guidance": [],
    }


def evaluate_guidance_wait_step(
    *,
    ended_by_user: bool,
    has_pending: bool,
    epoch_matches: bool,
    recording_or_encoding: bool,
    now: float,
    deadline: float,
    ext_deadline: float | None,
    grace_sec: float = 60.0,
) -> tuple[str, float, float | None]:
    """Evaluate one guidance-wait poll step; returns `(outcome, remaining_sec, new_ext_deadline)`."""
    if ended_by_user:
        return "ended", 0.0, ext_deadline
    if has_pending:
        return "received", 0.0, ext_deadline
    if not epoch_matches:
        return "superseded", 0.0, ext_deadline
    remaining = deadline - now
    if remaining <= 0:
        if recording_or_encoding:
            if ext_deadline is None:
                ext_deadline = now + grace_sec
            ext_remaining = ext_deadline - now
            if ext_remaining <= 0:
                return "recording_in_progress", 0.0, ext_deadline
            return "wait", ext_remaining, ext_deadline
        return "timeout", 0.0, ext_deadline
    return "wait", remaining, ext_deadline
