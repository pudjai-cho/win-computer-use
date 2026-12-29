"""Tests for visual border states (mic meter, NO MIC warning, guide-only) and overlay restarts."""

from __future__ import annotations

import dataclasses
import time

from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.state import SessionState
from win_computer_use_mcp.task_list import SubtaskItem, TaskItem
from win_computer_use_mcp.tts_history import TtsHistoryEntry
from win_computer_use_mcp.win32.meter_bar import (
    PEAK_HIGH_HEX,
    PEAK_LOW_HEX,
    PEAK_MID_HEX,
    ZONE_GREEN_HEX,
    ZONE_RED_HEX,
    ZONE_YELLOW_HEX,
    compute_meter_bar_layout,
)
from win_computer_use_mcp.win32.status_border import StatusBorderOverlay, resolve_border_appearance
from win_computer_use_mcp.win32.subtitle_bar import compute_subtitle_bar_layout
from win_computer_use_mcp.win32.task_card import compute_task_card_layout
from win_computer_use_mcp.win32.tts_history_card import compute_tts_history_card_layout


def test_border_appearance_colors_mic_meter_and_guide_only() -> None:
    inactive = resolve_border_appearance(
        {"mode": "inactive", "tasks": [{"title": "Ignored", "status": "pending"}]}
    )
    assert (
        inactive.mode == "inactive"
        and inactive.border_px == 0
        and inactive.label == ""
        and inactive.badge == ""
        and inactive.hints == ""
        and inactive.badge_bg_hex == ""
        and inactive.tasks == ()
    )

    ready = resolve_border_appearance({"mode": "ready"})
    assert ready.color_hex == "#22C55E"
    assert ready.badge_bg_hex == "#15803D"
    assert ready.badge == "READY"
    assert ready.hints == "F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    assert ready.label == "READY · F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    assert ready.mic_level is None and ready.mic_peak is None and ready.mic_no_signal is False

    guide = resolve_border_appearance({"mode": "ready", "guide_only": True})
    assert guide.color_hex == "#14B8A6"
    assert guide.badge_bg_hex == "#0F766E"
    assert guide.badge == "READY · GUIDE ONLY"
    assert guide.hints == "F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    assert guide.label == "READY · GUIDE ONLY · F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"

    listening = resolve_border_appearance(
        {"mode": "listening"},
        key_text="f5",
        key_audio="f6",
        key_video="f7",
        key_pause="f11",
        key_stop="ctrl+alt+f12",
        key_exit="ctrl+alt+q",
        key_mute="shift+f6",
        key_history="shift+f7",
        key_share="ctrl+shift+f7",
    )
    assert listening.color_hex == "#10B981" and listening.badge_bg_hex == "#047857"
    assert listening.badge == "LISTENING"
    assert listening.hints == "F5 Text · F6 Audio · F7 Screen · F11 Pause · Shift+F6 Mute · Shift+F7 Log · Ctrl+Alt+F12 Stop · Ctrl+Alt+Q Exit"
    assert (
        listening.label
        == "LISTENING · F5 Text · F6 Audio · F7 Screen · F11 Pause · Shift+F6 Mute · Shift+F7 Log · Ctrl+Alt+F12 Stop · Ctrl+Alt+Q Exit"
    )

    listening_share_hint = resolve_border_appearance(
        {"mode": "listening"},
        key_text="f5",
        key_audio="f6",
        key_video="f7",
        key_pause="f11",
        key_stop="ctrl+alt+f12",
        key_exit="ctrl+alt+q",
        key_mute="shift+f6",
        key_history="shift+f7",
        key_share="ctrl+shift+f7",
        show_share_hint=True,
    )
    assert (
        listening_share_hint.hints
        == "F5 Text · F6 Audio · F7 Screen · F11 Pause · Shift+F6 Mute · Shift+F7 Log · Ctrl+Shift+F7 Hide · Ctrl+Alt+F12 Stop · Ctrl+Alt+Q Exit"
    )

    listening_guide = resolve_border_appearance({"mode": "listening", "guide_only": True})
    assert listening_guide.color_hex == "#14B8A6" and listening_guide.badge_bg_hex == "#0F766E"
    assert listening_guide.badge == "LISTENING · GUIDE ONLY"
    assert (
        listening_guide.label
        == "LISTENING · GUIDE ONLY · F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    )

    stopped = resolve_border_appearance({"mode": "stopped"})
    assert stopped.color_hex == "#22C55E" and stopped.badge_bg_hex == "#15803D"
    assert stopped.badge == "STOPPED"
    assert stopped.label == "STOPPED · F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"

    stopped_guide = resolve_border_appearance({"mode": "stopped", "guide_only": True})
    assert stopped_guide.color_hex == "#14B8A6" and stopped_guide.badge_bg_hex == "#0F766E"
    assert stopped_guide.badge == "STOPPED · GUIDE ONLY"
    assert (
        stopped_guide.label
        == "STOPPED · GUIDE ONLY · F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    )

    working = resolve_border_appearance({"mode": "working", "detail": "click"})
    assert working.color_hex == "#F97316" and working.badge_bg_hex == "#C2410C"
    assert working.badge == "WORKING · click"
    assert working.hints == "F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    assert (
        working.label
        == "WORKING · click · F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    )

    working_guide = resolve_border_appearance({"mode": "working", "guide_only": True})
    assert working_guide.color_hex == "#F97316" and working_guide.badge_bg_hex == "#C2410C"
    assert working_guide.badge == "WORKING · GUIDE ONLY"
    assert (
        working_guide.label
        == "WORKING · GUIDE ONLY · F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    )

    working_guide_detail = resolve_border_appearance(
        {"mode": "working", "guide_only": True, "detail": "ocr"}
    )
    assert working_guide_detail.color_hex == "#F97316"
    assert working_guide_detail.badge == "WORKING · GUIDE ONLY · ocr"
    assert (
        working_guide_detail.label
        == "WORKING · GUIDE ONLY · ocr · F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    )

    working_long = resolve_border_appearance(
        {"mode": "working", "detail": "performing a very long desktop automation action name in firefox"}
    )
    assert len(working_long.badge) == 52
    assert working_long.badge.endswith("...")
    assert working_long.hints == "F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"

    thinking = resolve_border_appearance({"mode": "working", "thinking": True})
    assert thinking.color_hex == "#F97316" and thinking.badge == "THINKING"

    thinking_guide = resolve_border_appearance(
        {"mode": "working", "thinking": True, "guide_only": True}
    )
    assert thinking_guide.color_hex == "#F97316" and thinking_guide.badge == "THINKING · GUIDE ONLY"

    working_task = resolve_border_appearance(
        {"mode": "working", "task": "Opening Firefox", "thinking": True}
    )
    assert working_task.badge == "WORKING · Opening Firefox"

    working_task_detail = resolve_border_appearance(
        {"mode": "working", "task": "Opening Firefox", "detail": "Clicking"}
    )
    assert working_task_detail.badge == "WORKING · Opening Firefox · Clicking"

    working_task_dup = resolve_border_appearance(
        {"mode": "working", "task": "Opening Firefox", "detail": "opening firefox"}
    )
    assert working_task_dup.badge == "WORKING · Opening Firefox"

    working_task_guide = resolve_border_appearance(
        {"mode": "working", "task": "Opening Firefox", "guide_only": True}
    )
    assert working_task_guide.badge == "WORKING · GUIDE ONLY · Opening Firefox"

    task_steps = [
        {"title": "Pause Final Countdown", "status": "done"},
        {"title": "Open YouTube tab", "status": "in_progress"},
        {"title": "Play Star Wars theme", "status": "pending"},
    ]
    working_with_tasks = resolve_border_appearance(
        {"mode": "working", "task": "Fallback", "tasks": task_steps, "thinking": True}
    )
    assert working_with_tasks.badge == "WORKING · 2/3 Open YouTube tab"
    assert len(working_with_tasks.tasks) == 3

    nested_steps = [
        {"title": "Open browser", "status": "done"},
        {
            "title": "Export report",
            "status": "in_progress",
            "subtasks": [
                {"title": "Open tab", "status": "done"},
                {"title": "Click CSV", "status": "in_progress"},
            ],
        },
    ]
    working_with_subtask = resolve_border_appearance(
        {"mode": "working", "tasks": nested_steps, "thinking": True}
    )
    assert working_with_subtask.badge == "WORKING · 2/2 Export report › Click CSV"

    listening_with_tasks = resolve_border_appearance(
        {"mode": "listening", "tasks": [{"title": "Pause song", "status": "done"}]}
    )
    assert listening_with_tasks.badge == "LISTENING"
    assert listening_with_tasks.tasks == (TaskItem(title="Pause song", status="done"),)

    paused_with_tasks = resolve_border_appearance({"mode": "paused", "tasks": task_steps})
    assert len(paused_with_tasks.tasks) == 3
    ready_with_tasks = resolve_border_appearance({"mode": "ready", "tasks": task_steps})
    assert len(ready_with_tasks.tasks) == 3

    queued_one = resolve_border_appearance({"mode": "steering_queued", "pending_count": 1})
    assert queued_one.color_hex == "#8B5CF6" and queued_one.badge_bg_hex == "#6D28D9"
    assert queued_one.badge == "STEERING QUEUED"
    assert queued_one.hints == "F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Cancel · Ctrl+Shift+F10 Exit"

    queued_multi_guide = resolve_border_appearance(
        {"mode": "steering_queued", "pending_count": 3, "guide_only": True}
    )
    assert queued_multi_guide.color_hex == "#8B5CF6" and queued_multi_guide.badge_bg_hex == "#6D28D9"
    assert queued_multi_guide.badge == "STEERING QUEUED (3) · GUIDE ONLY"

    rec_a = resolve_border_appearance({
        "mode": "recording_audio",
        "recording_elapsed_sec": 5.2,
        "recording_audio_level": 0.55,
        "recording_audio_peak": 0.82,
        "recording_had_signal": True,
    })
    assert rec_a.color_hex == "#3B82F6" and rec_a.badge_bg_hex == "#1D4ED8"
    assert rec_a.badge == "REC AUDIO 0:05"
    assert rec_a.hints == "F8 Done · Shift+F10 Cancel · Ctrl+Shift+F10 Exit"
    assert rec_a.label == "REC AUDIO 0:05 · F8 Done · Shift+F10 Cancel · Ctrl+Shift+F10 Exit"
    assert rec_a.mic_level == 0.55 and rec_a.mic_peak == 0.82 and rec_a.mic_no_signal is False

    rec_a_paused = resolve_border_appearance({
        "mode": "recording_audio",
        "paused": True,
        "recording_elapsed_sec": 12.0,
        "recording_audio_level": 0.3,
        "recording_had_signal": True,
    })
    assert rec_a_paused.color_hex == "#3B82F6" and rec_a_paused.badge_bg_hex == "#1D4ED8"
    assert rec_a_paused.badge == "REC AUDIO 0:12 · PAUSED"
    assert rec_a_paused.hints == "F8 Done · Shift+F10 Cancel · Ctrl+Shift+F10 Exit"

    rec_v_silent = resolve_border_appearance({
        "mode": "recording_video",
        "recording_elapsed_sec": 3.1,
        "recording_audio_level": 0.0,
        "recording_had_signal": False,
    })
    assert rec_v_silent.color_hex == "#0EA5E9" and rec_v_silent.badge_bg_hex == "#DC2626"
    assert rec_v_silent.badge == "REC SCREEN 0:03 · NO MIC"
    assert rec_v_silent.hints == "F9 Done · Shift+F10 Cancel · Ctrl+Shift+F10 Exit"
    assert (
        rec_v_silent.label
        == "REC SCREEN 0:03 · NO MIC · F9 Done · Shift+F10 Cancel · Ctrl+Shift+F10 Exit"
    )
    assert rec_v_silent.mic_no_signal is True and rec_v_silent.mic_level == 0.0

    encoding = resolve_border_appearance({"mode": "encoding"})
    assert encoding.color_hex == "#2563EB" and encoding.badge_bg_hex == "#1E40AF"
    assert encoding.badge == "SAVING CLIP..."
    assert encoding.hints == "Shift+F10 Cancel · Ctrl+Shift+F10 Exit"
    assert encoding.label == "SAVING CLIP... · Shift+F10 Cancel · Ctrl+Shift+F10 Exit"

    paused_custom = resolve_border_appearance(
        {"mode": "paused"},
        key_text="f5",
        key_audio="f6",
        key_video="f7",
        key_pause="f12",
        key_stop="ctrl+f12",
        key_exit="ctrl+alt+f12",
        key_mute="shift+f6",
        key_history="shift+f7",
        key_share="ctrl+shift+f7",
    )
    assert paused_custom.badge == "PAUSED"
    assert paused_custom.hints == "F12 Resume · F5 Text · F6 Audio · F7 Screen · Shift+F6 Mute · Shift+F7 Log · Ctrl+F12 Stop · Ctrl+Alt+F12 Exit"
    assert (
        paused_custom.label
        == "PAUSED · F12 Resume · F5 Text · F6 Audio · F7 Screen · Shift+F6 Mute · Shift+F7 Log · Ctrl+F12 Stop · Ctrl+Alt+F12 Exit"
    )
    paused_default = resolve_border_appearance({"mode": "paused"})
    assert paused_default.color_hex == "#EF4444" and paused_default.badge_bg_hex == "#B91C1C"
    assert paused_default.badge == "PAUSED"
    assert (
        paused_default.label
        == "PAUSED · F10 Resume · F7 Text · F8 Audio · F9 Screen · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit"
    )

    paused_q1 = resolve_border_appearance({"mode": "paused", "pending_count": 1})
    assert paused_q1.badge == "PAUSED · STEERING QUEUED"
    paused_q2 = resolve_border_appearance({"mode": "paused", "pending_count": 2})
    assert paused_q2.badge == "PAUSED · 2 CLIPS QUEUED"
    paused_guide = resolve_border_appearance({"mode": "paused", "guide_only": True})
    assert paused_guide.badge == "PAUSED · GUIDE ONLY"


def test_status_border_overlay_forwards_key_stop_and_key_exit() -> None:
    cfg = dataclasses.replace(
        ComputerUseConfig.from_env(),
        key_stop="ctrl+f12",
        key_exit="ctrl+alt+q",
        key_mute="shift+f6",
        key_history="shift+f7",
        key_share="ctrl+shift+f7",
    )
    state = SessionState()
    state.activate_session()
    border = StatusBorderOverlay(state=state, config=cfg)
    app = border.current_appearance()
    assert "Ctrl+F12" in app.label
    assert "Ctrl+Alt+Q" in app.label
    assert "Shift+F6 Mute" in app.label
    assert "Shift+F7 Log" in app.label
    assert "Ctrl+Shift+F7 Hide" not in app.label

    cfg_share_on = dataclasses.replace(cfg, enable_share_hotkey=True)
    border_share_on = StatusBorderOverlay(state=state, config=cfg_share_on)
    app_enabled = border_share_on.current_appearance()
    assert "Ctrl+Shift+F7 Hide" in app_enabled.label


def test_compute_meter_bar_layout_zones_and_peak() -> None:
    empty = compute_meter_bar_layout(10, 4, 90, 10, level=0.0, peak=0.0)
    assert empty.inner_x == 11 and empty.inner_y == 5
    assert empty.inner_w == 88 and empty.inner_h == 8
    assert empty.segments == ()
    assert empty.peak_x is None

    green = compute_meter_bar_layout(0, 0, 102, 10, level=0.5, peak=0.5)
    assert [s.color_hex for s in green.segments] == [ZONE_GREEN_HEX]
    assert green.segments[0].width == 50
    assert green.peak_x is not None and green.peak_color_hex == PEAK_LOW_HEX

    yellow = compute_meter_bar_layout(0, 0, 102, 10, level=0.75, peak=0.80)
    assert [s.color_hex for s in yellow.segments] == [ZONE_GREEN_HEX, ZONE_YELLOW_HEX]
    assert yellow.segments[0].width == 65
    assert yellow.segments[1].width == 10
    assert yellow.peak_x is not None and yellow.peak_color_hex == PEAK_MID_HEX

    red = compute_meter_bar_layout(0, 0, 102, 10, level=0.95, peak=0.98)
    assert [s.color_hex for s in red.segments] == [ZONE_GREEN_HEX, ZONE_YELLOW_HEX, ZONE_RED_HEX]
    assert red.segments[0].width == 65
    assert red.segments[1].width == 20
    assert red.segments[2].width == 10
    assert red.peak_x is not None and red.peak_color_hex == PEAK_HIGH_HEX
    assert red.peak_x + red.peak_w <= red.inner_x + red.inner_w


def test_visual_status_priority_and_session_lifecycle() -> None:
    state = SessionState()
    events: list[str] = []
    state.add_listener(lambda: events.append(state.visual_status()["mode"]))

    assert state.session_active is False
    assert state.visual_status()["mode"] == "inactive"
    assert state.is_idle_expired(0.01) is False

    assert state.activate_session() is True
    assert state.visual_status()["mode"] == "working"
    assert state.visual_status()["detail"] == ""
    with state.track_working("typing", hold_sec=0.05):
        assert state.visual_status()["mode"] == "working"
        assert state.visual_status()["detail"] == "typing"
        state.toggle_pause()
        assert state.visual_status()["mode"] == "paused"
        state.begin_recording("video")
        assert state.visual_status()["mode"] == "recording_video"
        state.begin_encoding()
        assert state.visual_status()["mode"] == "encoding"
        state.finish_recording(None)
        assert state.visual_status()["mode"] == "paused"
        state.set_paused(False)

    assert state.visual_status()["mode"] == "working"
    assert state.visual_status()["detail"] == "typing"
    time.sleep(0.08)
    assert state.visual_status()["mode"] == "working"
    assert state.visual_status()["detail"] == ""
    assert state.is_idle_expired(0.02) is True

    state.set_visual_activity("ready")
    assert state.visual_status()["mode"] == "ready"
    with state.track_working("click", hold_sec=0.0):
        assert state.visual_status()["mode"] == "working"
    assert state.visual_status()["mode"] == "working"

    assert state.deactivate_session() is True
    assert state.session_active is False
    assert state.visual_status()["mode"] == "inactive"
    assert "recording_video" in events and "inactive" in events


def test_compute_task_card_layout_top_right_and_strikethrough() -> None:
    primary = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    assert (
        compute_task_card_layout(
            [], accent_hex="#F97316", primary_mon=primary, vx=0, vy=0
        )
        is None
    )

    items = [
        TaskItem("Pause Final Countdown", "done"),
        TaskItem("Open YouTube tab", "in_progress"),
        TaskItem("Play theme", "pending"),
        TaskItem("Skip ad", "skipped"),
        TaskItem("Check audio", "failed"),
    ]
    layout = compute_task_card_layout(
        items, accent_hex="#F97316", primary_mon=primary, vx=-1920, vy=-100, border_px=6, max_text_px=500
    )
    assert layout is not None
    # Multi-monitor offset places card at top-right of primary monitor in virtual-desktop coords
    pml = 0 - (-1920)
    pmt = 0 - (-100)
    assert layout.width == 360  # clamped to max width
    assert layout.x + layout.width == pml + 1920 - 6 - 12
    assert layout.y == pmt + 38
    assert layout.header_text == "TASKS"
    assert layout.progress_text == "2/5"
    assert layout.all_done is False

    r_done, r_active, r_pending, r_skipped, r_failed = layout.rows
    assert r_done.strikeout is True and r_done.bold is False and r_done.text_hex == "#64748B"
    assert r_done.indicator not in ("✓", "✗", "✕", "X")
    assert r_skipped.strikeout is True and r_skipped.text_hex == "#64748B"
    assert r_active.strikeout is False and r_active.bold is True
    assert r_active.bg_hex != "" and r_active.accent_stripe_hex == "#F97316"
    assert r_pending.strikeout is False and r_pending.bold is False
    assert r_failed.strikeout is False and r_failed.bold is True

    # Narrow text uses minimum card width; all finished switches header
    done_layout = compute_task_card_layout(
        [TaskItem("A", "done"), TaskItem("B", "skipped")],
        accent_hex="#10B981",
        primary_mon=primary,
        vx=0,
        vy=0,
        max_text_px=20,
    )
    assert done_layout is not None
    assert done_layout.width == 210
    assert done_layout.all_done is True
    assert done_layout.header_text == "TASKS · DONE"
    assert done_layout.progress_text == "2/2"


def test_compute_task_card_layout_expands_active_subtasks_and_windows() -> None:
    primary = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    items = [
        TaskItem(
            "Open browser",
            "done",
            subtasks=(
                SubtaskItem("Launch Edge", "done"),
                SubtaskItem("Restore tabs", "done"),
            ),
        ),
        TaskItem(
            "Export report",
            "in_progress",
            subtasks=tuple(
                SubtaskItem(
                    f"Sub {i}",
                    "done" if i < 4 else ("in_progress" if i == 4 else "pending"),
                )
                for i in range(1, 9)
            ),
        ),
        TaskItem(
            "Email team",
            "pending",
            subtasks=(SubtaskItem("Draft email", "pending"),),
        ),
    ]
    layout = compute_task_card_layout(
        items, accent_hex="#F97316", primary_mon=primary, vx=0, vy=0, max_visible_subtasks=6
    )
    assert layout is not None
    # Parent tasks show compact done/total badges; only active task expands.
    parent_rows = [r for r in layout.rows if not r.is_subtask]
    assert [r.title for r in parent_rows] == ["Open browser", "Export report", "Email team"]
    assert [r.progress_badge for r in parent_rows] == ["2/2", "3/8", "0/1"]
    assert parent_rows[0].progress_done is True
    assert parent_rows[1].progress_done is False

    sub_rows = [r for r in layout.rows if r.is_subtask]
    assert sub_rows[0].is_overflow and "earlier" in sub_rows[0].title
    assert sub_rows[-1].is_overflow and "more" in sub_rows[-1].title
    visible_sub_titles = [r.title for r in sub_rows if not r.is_overflow]
    assert len(visible_sub_titles) == 6
    assert "Sub 4" in visible_sub_titles

    # When no task is in_progress, fall back to expanding the first failed task with subtasks.
    failed_items = [
        TaskItem("Step 1", "done", subtasks=(SubtaskItem("Ok", "done"),)),
        TaskItem(
            "Step 2",
            "failed",
            subtasks=(SubtaskItem("Try click", "failed"), SubtaskItem("Retry", "pending")),
        ),
    ]
    failed_layout = compute_task_card_layout(
        failed_items, accent_hex="#F97316", primary_mon=primary, vx=0, vy=0
    )
    assert failed_layout is not None
    assert [r.title for r in failed_layout.rows if r.is_subtask] == ["Try click", "Retry"]


def test_status_border_overlay_restart_cycle_smoke() -> None:
    from win_computer_use_mcp.state import GuidanceClip

    cfg = ComputerUseConfig.from_env()
    state = SessionState()
    border = StatusBorderOverlay(state=state, config=cfg)
    state.add_listener(border.notify_state_changed)
    for _ in range(2):
        state.activate_session()
        try:
            assert border.start() is True
            assert border.is_running is True
            state.set_tasks([
                {"title": "Pause Final Countdown", "status": "done"},
                {
                    "title": "Open YouTube tab",
                    "status": "in_progress",
                    "subtasks": [
                        {"title": "Focus browser", "status": "done"},
                        {"title": "Open new tab", "status": "in_progress"},
                        {"title": "Navigate to URL", "status": "pending"},
                    ],
                },
                {"title": "Play Star Wars theme", "status": "pending"},
            ])
            state.set_subtitle("Opening YouTube and preparing your playlist.", token=1, speaking=True)
            state.record_tts_history("Opening YouTube and preparing your playlist.", muted=False)
            state.set_tts_history_visible(True)
            state.set_visual_activity("working", "smoke", hold_sec=1.0)
            time.sleep(0.06)
            state.set_tts_muted(True)
            state.record_tts_history("Muted update while recording check.", muted=True)
            time.sleep(0.05)
            state.set_tts_muted(False)
            state.set_tts_history_visible(False)
            state.finish_subtitle(token=1, linger_sec=0.2)
            time.sleep(0.04)
            assert state.begin_recording("audio") is True
            assert state.visual_status()["subtitle"] == ""
            state.update_recording_metrics(0.55, True, peak=0.82)
            time.sleep(0.07)
            state.update_recording_metrics(0.92, True, peak=0.96)
            time.sleep(0.07)
            state.finish_recording(
                GuidanceClip(
                    id="smoke1",
                    kind="audio",
                    path="C:/tmp/smoke1.mp3",
                    duration_sec=1.0,
                    created_at="2026-12-26T00:00:00+00:00",
                )
            )
            assert state.visual_status()["mode"] == "steering_queued"
            time.sleep(0.05)
            state.set_paused(True)
            assert state.visual_status()["mode"] == "paused"
            time.sleep(0.05)
            state.set_paused(False)
            state.drain_pending()
            state.set_tasks([
                {"title": "Pause Final Countdown", "status": "done"},
                {"title": "Open YouTube tab", "status": "done"},
                {"title": "Play Star Wars theme", "status": "done"},
            ])
            state.set_guide_only(True)
            state.set_visual_activity("ready")
            time.sleep(0.06)
            state.set_tasks([])
            time.sleep(0.04)
            state.set_guide_only(False)
        finally:
            border.stop()
            state.deactivate_session()
        assert border.is_running is False


def test_subtitle_bar_layout_and_appearance() -> None:
    primary = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    work_area = {"left": 0, "top": 0, "width": 1920, "height": 1032}  # 48px taskbar
    assert (
        compute_subtitle_bar_layout(
            "   ", speaking=True, primary_mon=primary, work_area=work_area
        )
        is None
    )

    active = compute_subtitle_bar_layout(
        "Ready for your instructions.",
        speaking=True,
        primary_mon=primary,
        work_area=work_area,
        vx=-1920,
        vy=0,
        border_px=6,
        measured_text_w=260,
        measured_text_h=24,
    )
    assert active is not None
    # Horizontally centered on primary monitor in virtual-desktop window coords
    expected_center = 1920 + 960
    assert abs((active.x + active.width / 2) - expected_center) <= 1
    # Bottom edge clears the 48px taskbar
    assert active.y + active.height == 1032 - 16
    assert active.border_hex == "#38BDF8" and active.stripe_hex == "#38BDF8"

    lingering = compute_subtitle_bar_layout(
        "Done.",
        speaking=False,
        primary_mon=primary,
        work_area=work_area,
        measured_text_w=100,
        measured_text_h=200,  # clamped to max text height
    )
    assert lingering is not None
    assert lingering.width == 240
    assert lingering.height <= 2 + 2 + 10 + 10 + 104
    assert lingering.border_hex == "#334155" and lingering.stripe_hex == "#64748B"

    # Appearance honors subtitles_enabled and inactive mode
    vs = {"mode": "listening", "subtitle": "Hello there.", "subtitle_speaking": True}
    app_on = resolve_border_appearance(vs, subtitles_enabled=True)
    assert app_on.subtitle == "Hello there." and app_on.subtitle_speaking is True
    app_off = resolve_border_appearance(vs, subtitles_enabled=False)
    assert app_off.subtitle == "" and app_off.subtitle_speaking is False
    app_inactive = resolve_border_appearance(
        {"mode": "inactive", "subtitle": "Hidden.", "subtitle_speaking": True},
        subtitles_enabled=True,
    )
    assert app_inactive.subtitle == "" and app_inactive.subtitle_speaking is False


def test_session_state_subtitle_lifecycle() -> None:
    state = SessionState()
    state.activate_session()

    state.set_subtitle("First line.", token=1, speaking=True, max_sec=10.0)
    vs = state.visual_status()
    assert vs["subtitle"] == "First line." and vs["subtitle_speaking"] is True

    # Stale token cannot finish or clear newer subtitle
    state.set_subtitle("Second line.", token=2, speaking=True, max_sec=10.0)
    state.finish_subtitle(token=1, linger_sec=0.05)
    assert state.clear_subtitle(token=1) is False
    vs = state.visual_status()
    assert vs["subtitle"] == "Second line." and vs["subtitle_speaking"] is True

    # Entering listening mode keeps active subtitle visible
    wait_res = state.wait_for_guidance(timeout_sec=0.05)
    assert wait_res["status"] == "timeout"
    assert state.visual_status()["subtitle"] == "Second line."

    # Finishing starts linger timer and expires cleanly
    state.finish_subtitle(token=2, linger_sec=0.06)
    vs = state.visual_status()
    assert vs["subtitle"] == "Second line." and vs["subtitle_speaking"] is False
    time.sleep(0.08)
    vs = state.visual_status()
    assert vs["subtitle"] == "" and vs["subtitle_speaking"] is False

    # Clears immediately on begin_recording, cancel_current_task, and deactivate_session
    state.set_subtitle("Before record.", token=3, speaking=True)
    assert state.begin_recording("audio") is True
    assert state.visual_status()["subtitle"] == ""
    state.finish_recording(None)

    state.set_subtitle("Before cancel.", token=4, speaking=True)
    state.cancel_current_task()
    assert state.visual_status()["subtitle"] == ""

    state.set_subtitle("Before exit.", token=5, speaking=True)
    state.deactivate_session()
    assert state.visual_status()["subtitle"] == ""


def test_border_appearance_muted_badges_and_dynamic_hints() -> None:
    assert resolve_border_appearance({"mode": "ready", "tts_muted": True}).badge == "READY · MUTED"
    assert (
        resolve_border_appearance({"mode": "ready", "guide_only": True, "tts_muted": True}).badge
        == "READY · GUIDE ONLY · MUTED"
    )
    assert (
        resolve_border_appearance({"mode": "listening", "tts_muted": True}).badge
        == "LISTENING · MUTED"
    )
    assert (
        resolve_border_appearance({"mode": "listening", "guide_only": True, "tts_muted": True}).badge
        == "LISTENING · GUIDE ONLY · MUTED"
    )
    assert (
        resolve_border_appearance({"mode": "stopped", "tts_muted": True}).badge
        == "STOPPED · MUTED"
    )
    assert (
        resolve_border_appearance({"mode": "paused", "tts_muted": True}).badge
        == "PAUSED · MUTED"
    )
    assert (
        resolve_border_appearance({"mode": "steering_queued", "pending_count": 2, "tts_muted": True}).badge
        == "STEERING QUEUED (2) · MUTED"
    )
    assert (
        resolve_border_appearance({"mode": "working", "thinking": True, "tts_muted": True}).badge
        == "THINKING · MUTED"
    )
    assert (
        resolve_border_appearance({"mode": "working", "task": "Opening Firefox", "tts_muted": True}).badge
        == "WORKING · MUTED · Opening Firefox"
    )

    hist_app = resolve_border_appearance(
        {
            "mode": "ready",
            "tts_muted": True,
            "tts_history_visible": True,
            "tts_history": [
                {"seq": 1, "text": "Hello", "timestamp": "12:00:00", "created_at": "t1", "muted": True}
            ],
        }
    )
    assert "Shift+F8 Unmute" in hist_app.hints
    assert "Shift+F9 Hide Log" in hist_app.hints
    assert hist_app.tts_history_visible is True
    assert len(hist_app.tts_history) == 1

    inactive = resolve_border_appearance(
        {"mode": "inactive", "tts_muted": True, "tts_history_visible": True}
    )
    assert inactive.tts_history_visible is False
    assert inactive.tts_history == ()


def test_tts_history_card_layout_empty_truncation_muted_and_multimonitor() -> None:
    primary = {"left": 0, "top": 0, "width": 1920, "height": 1080}
    work_area = {"left": 0, "top": 0, "width": 1920, "height": 1032}

    empty = compute_tts_history_card_layout(
        [],
        tts_muted=False,
        primary_mon=primary,
        work_area=work_area,
        vx=-1920,
        vy=-100,
        border_px=6,
    )
    assert empty.x == 1920 + 6 + 12
    assert empty.y == 100 + 38
    assert empty.header_text == "TTS HISTORY"
    assert empty.progress_text == "0"
    assert empty.empty_text == "No speech history yet."
    assert empty.footer_text == "Shift+F8 Mute · Shift+F9 Hide"
    assert empty.accent_hex == "#38BDF8"
    assert empty.rows == ()

    entries = [
        TtsHistoryEntry(seq=i, text=f"Speech entry {i}", timestamp=f"12:00:{i:02d}", created_at=f"t{i}", muted=(i == 12))
        for i in range(1, 13)
    ]
    layout = compute_tts_history_card_layout(
        entries,
        tts_muted=True,
        primary_mon=primary,
        work_area=work_area,
        measured_heights=[48] * len(entries),
    )
    assert layout.header_text == "TTS HISTORY · MUTED"
    assert layout.accent_hex == "#F59E0B"
    assert layout.footer_text == "Shift+F8 Unmute · Shift+F9 Hide"
    # Truncates older items to fit max height and keeps newest at bottom
    assert 1 <= len(layout.rows) < len(entries)
    assert layout.progress_text == f"{len(layout.rows)}/{len(entries)}"
    assert layout.rows[-1].seq == 12
    assert layout.rows[-1].is_latest is True
    assert layout.rows[-1].muted_tag == "[M]"
    assert layout.rows[-1].accent_stripe_hex == "#F59E0B"
    assert layout.rows[0].seq < layout.rows[-1].seq


def test_session_state_tts_mute_and_history_lifecycle() -> None:
    state = SessionState(max_tts_history=3)
    state.activate_session()

    assert state.tts_muted is False
    assert state.tts_history_visible is False
    assert state.tts_history() == []

    assert state.record_tts_history("   ") is None
    e1 = state.record_tts_history("First   spoken line", muted=False)
    e2 = state.record_tts_history("Second muted line", muted=True)
    e3 = state.record_tts_history("Third line", muted=False)
    e4 = state.record_tts_history("Fourth line", muted=False)
    assert e1 is not None and e2 is not None and e3 is not None and e4 is not None
    hist = state.tts_history()
    assert [h["seq"] for h in hist] == [2, 3, 4]
    assert hist[0]["muted"] is True

    # History omitted from visual_status while hidden, included when visible
    assert state.visual_status()["tts_history"] == []
    assert state.toggle_tts_history() is True
    assert len(state.visual_status()["tts_history"]) == 3
    assert state.toggle_tts_muted() is True
    assert state.visual_status()["tts_muted"] is True

    # Cancel preserves mute, visibility, and history
    state.cancel_current_task()
    assert state.tts_muted is True
    assert state.tts_history_visible is True
    assert len(state.tts_history()) == 3

    # Deactivate hides the history panel but preserves mute state and history entries
    state.deactivate_session()
    assert state.tts_history_visible is False
    assert state.tts_muted is True
    assert len(state.tts_history()) == 3
    assert state.visual_status()["tts_history_visible"] is False
    assert state.visual_status()["tts_history"] == []
    assert state.snapshot()["tts_history_count"] == 3


def test_border_local_only_badge_hint_and_state_persistence() -> None:
    state = SessionState()
    state.activate_session()
    assert state.overlay_exclude_capture is False
    assert state.visual_status()["overlay_exclude_capture"] is False

    local_ready = resolve_border_appearance({"mode": "ready", "overlay_exclude_capture": True})
    assert local_ready.badge == "READY · LOCAL ONLY"
    assert "Ctrl+Shift+F9 Share" not in local_ready.hints
    assert local_ready.overlay_local_only is True

    local_ready_with_hint = resolve_border_appearance(
        {"mode": "ready", "overlay_exclude_capture": True},
        show_share_hint=True,
    )
    assert "Ctrl+Shift+F9 Share" in local_ready_with_hint.hints

    local_working = resolve_border_appearance(
        {"mode": "working", "guide_only": True, "tts_muted": True, "overlay_exclude_capture": True, "detail": "click"}
    )
    assert local_working.badge == "WORKING · GUIDE ONLY · MUTED · LOCAL ONLY · click"

    assert resolve_border_appearance({"mode": "paused", "overlay_exclude_capture": True}).badge == "PAUSED · LOCAL ONLY"
    assert (
        resolve_border_appearance({"mode": "listening", "overlay_exclude_capture": True}).badge
        == "LISTENING · LOCAL ONLY"
    )
    assert (
        resolve_border_appearance({"mode": "stopped", "overlay_exclude_capture": True}).badge
        == "STOPPED · LOCAL ONLY"
    )
    assert (
        resolve_border_appearance({"mode": "steering_queued", "overlay_exclude_capture": True}).badge
        == "STEERING QUEUED · LOCAL ONLY"
    )

    assert state.toggle_overlay_exclude_capture() is True
    assert state.snapshot()["overlay_exclude_capture"] is True
    state.cancel_current_task()
    assert state.overlay_exclude_capture is True
    state.deactivate_session()
    assert state.overlay_exclude_capture is True
    assert state.visual_status()["overlay_exclude_capture"] is True


def test_paint_border_and_pill_mirrors_all_hud_elements_across_monitors(monkeypatch) -> None:
    import ctypes
    from ctypes import wintypes

    from win_computer_use_mcp.win32 import status_border as sb_mod
    from win_computer_use_mcp.win32._gdi_window import COLOR_KEY_MAGENTA, DT_CALCRECT

    mon_primary = {
        "index": 1,
        "kind": "primary",
        "left": 0,
        "top": 0,
        "width": 1920,
        "height": 1080,
    }
    mon_secondary = {
        "index": 2,
        "kind": "secondary",
        "left": -2560,
        "top": 120,
        "width": 2560,
        "height": 1440,
    }
    phys = [mon_primary, mon_secondary]
    bounds = (-2560, 0, 4480, 1560)  # vx=-2560, vy=0, vw=4480, vh=1560

    work_areas = {
        (0, 0): {"left": 0, "top": 0, "width": 1920, "height": 1032},
        (-2560, 120): {"left": -2560, "top": 120, "width": 2560, "height": 1392},
    }
    monkeypatch.setattr(
        sb_mod,
        "get_monitor_work_area",
        lambda m: work_areas[(int(m["left"]), int(m["top"]))],
    )

    recorded_overlay_updates: list[list[tuple[int, int, int, int]]] = []
    monkeypatch.setattr(
        sb_mod,
        "update_overlay_rects",
        lambda _hwnd, rects: recorded_overlay_updates.append(list(rects)),
    )

    filled_rects: list[tuple[tuple[int, int, int, int], int]] = []
    next_rc_paint = [bounds[0] * 0, 0, bounds[2], bounds[3]]

    class _FakeUser32:
        def BeginPaint(self, _hwnd: int, ps_ref: object) -> int:
            ps = ps_ref._obj  # type: ignore[attr-defined]
            ps.rcPaint.left = next_rc_paint[0]
            ps.rcPaint.top = next_rc_paint[1]
            ps.rcPaint.right = next_rc_paint[2]
            ps.rcPaint.bottom = next_rc_paint[3]
            return 1

        def EndPaint(self, _hwnd: int, _ps_ref: object) -> int:
            return 1

        def FillRect(self, _hdc: int, rc_ref: object, brush: int) -> int:
            rc = rc_ref._obj  # type: ignore[attr-defined]
            filled_rects.append(((int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)), brush))
            return 1

        def DrawTextW(
            self, _hdc: int, text: str, _length: int, rc_ref: object, flags: int
        ) -> int:
            if flags & DT_CALCRECT:
                rc = rc_ref._obj  # type: ignore[attr-defined]
                rc.right = rc.left + max(10, len(text) * 7)
                rc.bottom = rc.top + 20
            return 20

    class _FakeGdi32:
        def CreateSolidBrush(self, colorref: int) -> int:
            return int(colorref) + 1

        def DeleteObject(self, _obj: int) -> int:
            return 1

        def SelectObject(self, _hdc: int, _obj: int) -> int:
            return 1

        def SetBkMode(self, _hdc: int, _mode: int) -> int:
            return 1

        def SetTextColor(self, _hdc: int, _color: int) -> int:
            return 0

        def CreateCompatibleDC(self, _hdc: int) -> int:
            return 0  # exercise direct-draw fallback cleanly in unit test

        def CreateCompatibleBitmap(self, _hdc: int, _w: int, _h: int) -> int:
            return 0

        def DeleteDC(self, _hdc: int) -> int:
            return 1

        def BitBlt(self, *_args: object) -> int:
            return 1

    app = resolve_border_appearance(
        {
            "mode": "working",
            "detail": "testing",
            "tasks": [{"title": "Verify multi-monitor", "status": "in_progress"}],
            "subtitle": "Hello on every screen.",
            "subtitle_speaking": True,
            "tts_history_visible": True,
            "tts_history": [
                {
                    "seq": 1,
                    "text": "History entry on all monitors",
                    "timestamp": "12:00:00",
                    "created_at": "t1",
                    "muted": False,
                }
            ],
        }
    )

    user32 = _FakeUser32()
    gdi32 = _FakeGdi32()

    # 1. Full paint draws borders, pill, task card, history card, and subtitle on BOTH monitors.
    pill_rects, need_full = sb_mod._paint_border_and_pill(
        user32,  # type: ignore[arg-type]
        gdi32,  # type: ignore[arg-type]
        1234,
        10,
        11,
        (12, 13, 14, 15),
        16,
        17,
        app,
        phys,
        bounds,
        None,
        allow_pill_only=False,
    )
    assert need_full is False
    assert len(pill_rects) == 2

    primary_pill, secondary_pill = pill_rects
    assert abs((primary_pill.left + primary_pill.right) / 2 - (2560 + 960)) <= 1
    assert primary_pill.top == 0
    assert abs((secondary_pill.left + secondary_pill.right) / 2 - 1280) <= 1
    assert secondary_pill.top == 120

    assert len(recorded_overlay_updates) == 1
    rects = recorded_overlay_updates[0]
    # 4 border edges + pill + task card + history card + subtitle bar = 8 per monitor
    assert len(rects) == 16
    primary_rects = [r for r in rects if 0 <= r[0] < 1920]
    secondary_rects = [r for r in rects if -2560 <= r[0] < 0]
    assert len(primary_rects) == 8
    assert len(secondary_rects) == 8

    full_bg_brush = COLOR_KEY_MAGENTA + 1
    assert any(r == (0, 0, bounds[2], bounds[3]) and b == full_bg_brush for r, b in filled_rects)

    # 2. Pill-only paint with matching rects and rcPaint inside pill union skips full clear & overlay rect update.
    recorded_overlay_updates.clear()
    filled_rects.clear()
    next_rc_paint[:] = [
        min(rc.left for rc in pill_rects),
        min(rc.top for rc in pill_rects),
        max(rc.right for rc in pill_rects),
        max(rc.bottom for rc in pill_rects),
    ]
    pill_rects_2, need_full_2 = sb_mod._paint_border_and_pill(
        user32,  # type: ignore[arg-type]
        gdi32,  # type: ignore[arg-type]
        1234,
        10,
        11,
        (12, 13, 14, 15),
        16,
        17,
        app,
        phys,
        bounds,
        pill_rects,
        allow_pill_only=True,
    )
    assert need_full_2 is False
    assert len(pill_rects_2) == 2
    assert recorded_overlay_updates == []
    assert not any(r == (0, 0, bounds[2], bounds[3]) and b == full_bg_brush for r, b in filled_rects)

    # 3. Pill-only paint with mismatched last_pill_rects requests a full repaint.
    _pill_rects_3, need_full_3 = sb_mod._paint_border_and_pill(
        user32,  # type: ignore[arg-type]
        gdi32,  # type: ignore[arg-type]
        1234,
        10,
        11,
        (12, 13, 14, 15),
        16,
        17,
        app,
        phys,
        bounds,
        (wintypes.RECT(0, 0, 10, 10),),
        allow_pill_only=True,
    )
    assert need_full_3 is True
    assert ctypes.sizeof(wintypes.RECT) > 0
