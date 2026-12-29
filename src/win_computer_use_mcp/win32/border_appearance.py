"""Pure appearance and badge/hint resolution for the screen status border (zero Win32 deps)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..task_list import TaskItem, active_task_summary, normalize_task_items
from ..tts_history import TtsHistoryEntry, normalize_tts_history

_MODIFIER_DISPLAY: dict[str, str] = {
    "shift": "Shift",
    "lshift": "LShift",
    "rshift": "RShift",
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "lctrl": "LCtrl",
    "rctrl": "RCtrl",
    "alt": "Alt",
    "menu": "Alt",
    "lalt": "LAlt",
    "ralt": "RAlt",
    "win": "Win",
    "lwin": "Win",
    "rwin": "Win",
}


def _format_mmss(elapsed_sec: float) -> str:
    total = max(0, int(elapsed_sec))
    return f"{total // 60}:{total % 60:02d}"


def _format_hotkey_label(spec: str) -> str:
    """Format a hotkey spec for display (e.g. 'shift+f10' -> 'Shift+F10')."""
    tokens = [tok.strip() for tok in (spec or "").split("+") if tok.strip()]
    parts = [_MODIFIER_DISPLAY.get(tok.lower(), tok.upper()) for tok in tokens]
    return "+".join(parts)


@dataclass(frozen=True)
class BorderAppearance:
    mode: str
    color_hex: str
    border_px: int
    label: str
    mic_level: float | None = None
    mic_peak: float | None = None
    mic_no_signal: bool = False
    badge: str = ""
    hints: str = ""
    badge_bg_hex: str = ""
    tasks: tuple[TaskItem, ...] = ()
    subtitle: str = ""
    subtitle_speaking: bool = False
    tts_muted: bool = False
    tts_history_visible: bool = False
    tts_history: tuple[TtsHistoryEntry, ...] = ()
    overlay_local_only: bool = False
    key_mute_label: str = "Shift+F8"
    key_history_label: str = "Shift+F9"
    key_share_label: str = "Ctrl+Shift+F9"


def resolve_border_appearance(
    visual_status: dict[str, Any],
    key_text: str = "F7",
    key_audio: str = "F8",
    key_video: str = "F9",
    key_pause: str = "F10",
    key_stop: str = "Shift+F10",
    key_exit: str = "Ctrl+Shift+F10",
    subtitles_enabled: bool = True,
    key_mute: str = "Shift+F8",
    key_history: str = "Shift+F9",
    key_share: str = "Ctrl+Shift+F9",
    show_share_hint: bool = False,
) -> BorderAppearance:
    """Map current visual status to screen border color, thickness, two-part pill, and mic meter."""
    mode = str(visual_status.get("mode") or "ready")
    detail = str(visual_status.get("detail") or "").strip()
    guide_only = bool(visual_status.get("guide_only", False))
    pending_count = max(0, int(visual_status.get("pending_count") or 0))
    paused = bool(visual_status.get("paused", False))
    tasks = normalize_task_items(visual_status.get("tasks"))
    subtitle = (
        str(visual_status.get("subtitle") or "").strip()
        if (subtitles_enabled and mode != "inactive")
        else ""
    )
    subtitle_speaking = bool(subtitle and visual_status.get("subtitle_speaking", False))
    tts_muted = bool(visual_status.get("tts_muted", False))
    overlay_local_only = bool(visual_status.get("overlay_exclude_capture", False))
    tts_history_visible = bool(
        mode != "inactive" and visual_status.get("tts_history_visible", False)
    )
    tts_history = (
        normalize_tts_history(visual_status.get("tts_history"))
        if tts_history_visible
        else ()
    )
    kt = _format_hotkey_label(key_text)
    ka = _format_hotkey_label(key_audio)
    kv = _format_hotkey_label(key_video)
    kp = _format_hotkey_label(key_pause)
    km = _format_hotkey_label(key_mute)
    kh = _format_hotkey_label(key_history)
    ksh = _format_hotkey_label(key_share)
    ks = _format_hotkey_label(key_stop)
    ke = _format_hotkey_label(key_exit)
    mute_hint = f"{km} Unmute" if tts_muted else f"{km} Mute"
    hist_hint = f"{kh} Hide Log" if tts_history_visible else f"{kh} Log"
    share_part = (
        (f" · {ksh} Share" if overlay_local_only else f" · {ksh} Hide")
        if (show_share_hint and ksh)
        else ""
    )
    all_hints = f"{kt} Text · {ka} Audio · {kv} Screen · {kp} Pause · {mute_hint} · {hist_hint}{share_part} · {ks} Stop · {ke} Exit"
    paused_hints = f"{kp} Resume · {kt} Text · {ka} Audio · {kv} Screen · {mute_hint} · {hist_hint}{share_part} · {ks} Stop · {ke} Exit"
    queued_hints = f"{kt} Text · {ka} Audio · {kv} Screen · {kp} Pause · {mute_hint} · {hist_hint}{share_part} · {ks} Cancel · {ke} Exit"

    def _build(
        resolved_mode: str,
        color_hex: str,
        badge_bg_hex: str,
        border_px: int,
        badge: str,
        hints: str,
        *,
        mic_level: float | None = None,
        mic_peak: float | None = None,
        mic_no_signal: bool = False,
    ) -> BorderAppearance:
        label = f"{badge} · {hints}" if hints else badge
        return BorderAppearance(
            mode=resolved_mode,
            color_hex=color_hex,
            border_px=border_px,
            label=label,
            mic_level=mic_level,
            mic_peak=mic_peak,
            mic_no_signal=mic_no_signal,
            badge=badge,
            hints=hints,
            badge_bg_hex=badge_bg_hex,
            tasks=tasks,
            subtitle=subtitle,
            subtitle_speaking=subtitle_speaking,
            tts_muted=tts_muted,
            tts_history_visible=tts_history_visible,
            tts_history=tts_history,
            overlay_local_only=overlay_local_only,
            key_mute_label=km,
            key_history_label=kh,
            key_share_label=ksh,
        )

    if mode == "inactive":
        return BorderAppearance(
            "inactive",
            "#22C55E",
            0,
            "",
            badge="",
            hints="",
            badge_bg_hex="",
            tts_muted=tts_muted,
            overlay_local_only=overlay_local_only,
            key_mute_label=km,
            key_history_label=kh,
            key_share_label=ksh,
        )
    if mode in ("recording_audio", "recording_video"):
        elapsed = float(visual_status.get("recording_elapsed_sec") or 0.0)
        level = max(0.0, min(1.0, float(visual_status.get("recording_audio_level") or 0.0)))
        raw_peak = visual_status.get("recording_audio_peak")
        peak = level if raw_peak is None else max(level, min(1.0, float(raw_peak)))
        had_signal = bool(visual_status.get("recording_had_signal", False))
        no_mic = elapsed >= 2.0 and not had_signal
        timer = _format_mmss(elapsed)
        rec_key = ka if mode == "recording_audio" else kv
        rec_kind = "AUDIO" if mode == "recording_audio" else "SCREEN"
        rec_hints = f"{rec_key} Done · {ks} Cancel · {ke} Exit"
        badge_parts = [f"REC {rec_kind} {timer}"]
        if paused:
            badge_parts.append("PAUSED")
        if no_mic:
            badge_parts.append("NO MIC")
        badge = " · ".join(badge_parts)
        color = "#3B82F6" if mode == "recording_audio" else "#0EA5E9"
        badge_bg = "#DC2626" if no_mic else ("#1D4ED8" if mode == "recording_audio" else "#0369A1")
        return _build(
            mode,
            color,
            badge_bg,
            7,
            badge,
            rec_hints,
            mic_level=0.0 if no_mic else level,
            mic_peak=0.0 if no_mic else peak,
            mic_no_signal=no_mic,
        )
    if mode == "encoding":
        return _build(mode, "#2563EB", "#1E40AF", 6, "SAVING CLIP...", f"{ks} Cancel · {ke} Exit")
    if mode == "typing_text":
        badge_parts = ["TYPING STEERING"]
        if paused:
            badge_parts.append("PAUSED")
        if guide_only:
            badge_parts.append("GUIDE ONLY")
        if tts_muted:
            badge_parts.append("MUTED")
        if overlay_local_only:
            badge_parts.append("LOCAL ONLY")
        return _build(
            mode,
            "#06B6D4",
            "#0E7490",
            6,
            " · ".join(badge_parts),
            f"Enter Send · Shift+Enter Newline · Esc Cancel · {ks} Stop · {ke} Exit",
        )
    if mode == "paused":
        if pending_count == 1:
            badge = "PAUSED · STEERING QUEUED"
        elif pending_count > 1:
            badge = f"PAUSED · {pending_count} CLIPS QUEUED"
        elif guide_only:
            badge = "PAUSED · GUIDE ONLY"
        else:
            badge = "PAUSED"
        if tts_muted:
            badge = f"{badge} · MUTED"
        if overlay_local_only:
            badge = f"{badge} · LOCAL ONLY"
        return _build(mode, "#EF4444", "#B91C1C", 7, badge, paused_hints)
    if mode == "steering_queued":
        base = "STEERING QUEUED" if pending_count <= 1 else f"STEERING QUEUED ({pending_count})"
        badge = f"{base} · GUIDE ONLY" if guide_only else base
        if tts_muted:
            badge = f"{badge} · MUTED"
        if overlay_local_only:
            badge = f"{badge} · LOCAL ONLY"
        return _build(mode, "#8B5CF6", "#6D28D9", 6, badge, queued_hints)
    if mode == "listening":
        badge = "LISTENING · GUIDE ONLY" if guide_only else "LISTENING"
        if tts_muted:
            badge = f"{badge} · MUTED"
        if overlay_local_only:
            badge = f"{badge} · LOCAL ONLY"
        return _build(
            mode,
            "#14B8A6" if guide_only else "#10B981",
            "#0F766E" if guide_only else "#047857",
            5,
            badge,
            all_hints,
        )
    if mode == "stopped":
        badge = "STOPPED · GUIDE ONLY" if guide_only else "STOPPED"
        if tts_muted:
            badge = f"{badge} · MUTED"
        if overlay_local_only:
            badge = f"{badge} · LOCAL ONLY"
        return _build(
            mode,
            "#14B8A6" if guide_only else "#22C55E",
            "#0F766E" if guide_only else "#15803D",
            5,
            badge,
            all_hints,
        )
    if mode == "working":
        active_step = active_task_summary(tasks)
        task = active_step or str(visual_status.get("task") or "").strip()
        thinking = bool(visual_status.get("thinking", False))
        if task and detail and detail.lower() != task.lower():
            activity = f"{task} · {detail}"
        elif task:
            activity = task
        elif detail:
            activity = detail
        else:
            activity = ""
        parts: list[str] = ["THINKING" if (not activity and thinking) else "WORKING"]
        if guide_only:
            parts.append("GUIDE ONLY")
        if tts_muted:
            parts.append("MUTED")
        if overlay_local_only:
            parts.append("LOCAL ONLY")
        if activity:
            parts.append(activity)
        badge = " · ".join(parts)
        if len(badge) > 52:
            badge = badge[:49] + "..."
        return _build(mode, "#F97316", "#C2410C", 6, badge, all_hints)
    ready_parts = ["READY"]
    if guide_only:
        ready_parts.append("GUIDE ONLY")
    if tts_muted:
        ready_parts.append("MUTED")
    if overlay_local_only:
        ready_parts.append("LOCAL ONLY")
    badge = " · ".join(ready_parts)
    if guide_only:
        return _build("ready", "#14B8A6", "#0F766E", 4, badge, all_hints)
    return _build("ready", "#22C55E", "#15803D", 4, badge, all_hints)
