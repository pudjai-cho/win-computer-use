"""Tests for thread-safe SessionState (pause, guide-only, peek, audio telemetry, cancel)."""

from __future__ import annotations

import asyncio
import threading
import time

import pytest

from win_computer_use_mcp.state import GuidanceClip, SessionState


def _clip(clip_id: str, kind: str = "audio") -> GuidanceClip:
    ext = "mp3" if kind == "audio" else "mp4"
    return GuidanceClip(
        id=clip_id,
        kind=kind,  # type: ignore[arg-type]
        path=f"C:/tmp/{clip_id}.{ext}",
        duration_sec=1.5,
        created_at="2026-12-25T12:00:00+00:00",
    )


def test_guard_action_allows_when_idle() -> None:
    state = SessionState()
    assert state.guard_action() is None


def test_guard_action_blocks_when_paused_f10() -> None:
    state = SessionState()
    assert state.toggle_pause() is True
    blocker = state.guard_action()
    assert blocker is not None
    assert blocker["blocked"] is True
    assert blocker["reason"] == "paused_by_user_f10"
    assert state.toggle_pause() is False
    assert state.guard_action() is None


def test_guide_only_blocks_mutating_only() -> None:
    state = SessionState()
    state.activate_session(guide_only=True)
    assert state.guide_only is True
    assert state.visual_status()["guide_only"] is True
    assert state.guard_action(mutating=False) is None
    blocker = state.guard_action(mutating=True)
    assert blocker is not None
    assert blocker["blocked"] is True
    assert blocker["reason"] == "guide_only_mode"

    assert state.set_guide_only(False) is False
    assert state.guard_action(mutating=True) is None

    state.set_guide_only(True)
    state.deactivate_session()
    assert state.guide_only is False


def test_peek_pending_is_non_destructive() -> None:
    state = SessionState()
    state.finish_recording(_clip("k1", "video"))
    peeked = state.peek_pending()
    assert [c["id"] for c in peeked] == ["k1"]
    assert state.pending_count() == 1
    assert state.snapshot()["delivered_count"] == 0
    drained = state.drain_pending()
    assert [c["id"] for c in drained] == ["k1"]
    assert state.pending_count() == 0
    assert state.snapshot()["delivered_count"] == 1


def test_recording_live_telemetry_in_visual_status() -> None:
    state = SessionState()
    state.activate_session()
    assert state.begin_recording("video") is True
    state.update_recording_metrics(0.75, True)
    vs = state.visual_status()
    assert vs["mode"] == "recording_video"
    assert vs["recording_audio_level"] == 0.75
    assert vs["recording_audio_peak"] == 0.75
    assert vs["recording_had_signal"] is True
    assert vs["recording_elapsed_sec"] >= 0.0

    state.update_recording_metrics(0.5, False, peak=0.92)
    vs_peak = state.visual_status()
    assert vs_peak["recording_audio_level"] == 0.5
    assert vs_peak["recording_audio_peak"] == 0.92
    assert vs_peak["recording_had_signal"] is True

    state.finish_recording(None)
    vs_after = state.visual_status()
    assert "recording_audio_level" not in vs_after
    assert "recording_audio_peak" not in vs_after


def test_guard_action_waits_for_recording_and_drains_clip() -> None:
    state = SessionState()
    assert state.begin_recording("audio") is True

    result_box: list[dict | None] = []

    def _caller() -> None:
        result_box.append(state.guard_action(wait_recording_timeout=5.0))

    t = threading.Thread(target=_caller)
    t.start()
    time.sleep(0.08)
    assert t.is_alive()

    state.begin_encoding()
    time.sleep(0.05)
    assert t.is_alive()

    state.finish_recording(_clip("c1", "audio"))
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert len(result_box) == 1
    blocker = result_box[0]
    assert blocker is not None
    assert blocker["reason"] == "user_interrupted_with_guidance"
    assert [c["id"] for c in blocker["pending_guidance"]] == ["c1"]
    assert state.pending_count() == 0


def test_guard_action_blocks_when_pending_unread() -> None:
    state = SessionState()
    state.finish_recording(_clip("c2", "video"))
    blocker = state.guard_action()
    assert blocker is not None
    assert blocker["reason"] == "pending_guidance_must_be_read_first"
    assert [c["id"] for c in blocker["pending_guidance"]] == ["c2"]
    assert state.guard_action() is None


def test_wait_for_guidance_wakeup_and_timeout() -> None:
    state = SessionState()
    timed_out = state.wait_for_guidance(timeout_sec=0.05)
    assert timed_out["status"] == "timeout"
    assert timed_out["pending_guidance"] == []

    def _producer() -> None:
        time.sleep(0.08)
        state.finish_recording(_clip("c3", "video"))

    t = threading.Thread(target=_producer)
    t.start()
    res = state.wait_for_guidance(timeout_sec=2.0)
    t.join(timeout=1.0)
    assert res["status"] == "guidance_received"
    assert [c["id"] for c in res["pending_guidance"]] == ["c3"]


def test_interruptible_wait_timeout_pause_and_guidance() -> None:
    state = SessionState()
    done = state.interruptible_wait(seconds=0.06)
    assert done["status"] == "completed"
    assert done["pending_guidance"] == []

    def _pause() -> None:
        time.sleep(0.05)
        state.toggle_pause()

    t1 = threading.Thread(target=_pause)
    t1.start()
    paused_res = state.interruptible_wait(seconds=2.0)
    t1.join(timeout=1.0)
    assert paused_res["status"] == "interrupted_by_pause"
    assert paused_res["paused"] is True
    assert paused_res["elapsed_sec"] < 1.0

    state.set_paused(False)

    def _speak() -> None:
        time.sleep(0.05)
        state.begin_recording("audio")
        time.sleep(0.05)
        state.finish_recording(_clip("c4", "audio"))

    t2 = threading.Thread(target=_speak)
    t2.start()
    guided_res = state.interruptible_wait(seconds=2.0)
    t2.join(timeout=1.0)
    assert guided_res["status"] == "interrupted_by_guidance"
    assert [c["id"] for c in guided_res["pending_guidance"]] == ["c4"]


def test_delivered_tracking_and_cleanup_grace() -> None:
    state = SessionState()
    state.finish_recording(_clip("d1", "audio"))
    state.finish_recording(_clip("d2", "video"))
    drained = state.drain_pending()
    assert [c["id"] for c in drained] == ["d1", "d2"]
    assert state.snapshot()["delivered_count"] == 2

    assert state.pop_delivered_for_cleanup(min_age_sec=5.0) == []
    assert state.snapshot()["delivered_count"] == 2

    popped = state.pop_delivered_for_cleanup(targets=["d1"], min_age_sec=5.0)
    assert [c.id for c in popped] == ["d1"]
    assert [c["id"] for c in state.recent_clips()] == ["d2"]

    time.sleep(0.05)
    popped_age = state.pop_delivered_for_cleanup(min_age_sec=0.02)
    assert [c.id for c in popped_age] == ["d2"]
    assert state.recent_clips() == []
    assert state.snapshot()["delivered_count"] == 0


def test_tracked_clip_paths_includes_pending_and_delivered() -> None:
    state = SessionState()
    c1 = _clip("p1", "audio")
    c2 = _clip("p2", "video")
    state.finish_recording(c1)
    assert state.tracked_clip_paths() == [c1.path]

    state.drain_pending()
    state.finish_recording(c2)
    assert set(state.tracked_clip_paths()) == {c1.path, c2.path}


def test_cancel_current_task_blocks_actions_and_wakes_wait() -> None:
    state = SessionState()
    state.activate_session()
    state.set_paused(True)
    stale = _clip("stale1", "audio")
    state.finish_recording(stale)

    dropped = state.cancel_current_task()
    assert [c.id for c in dropped] == ["stale1"]
    assert state.session_active is True
    assert state.paused is False
    assert state.cancelled_by_user is True
    assert state.pending_count() == 0
    assert state.recent_clips() == []
    assert state.visual_status()["mode"] == "stopped"

    blocker = state.guard_action()
    assert blocker is not None and blocker["blocked"] is True and blocker["cancelled"] is True
    assert blocker["reason"] == "cancelled_by_user"

    wait_res = state.interruptible_wait(seconds=1.0)
    assert wait_res["status"] == "cancelled_by_user"
    assert wait_res["cancelled"] is True

    state.finish_recording(None)
    assert state.cancelled_by_user is True

    def _new_recording() -> None:
        time.sleep(0.06)
        state.finish_recording(_clip("new1", "video"))

    t = threading.Thread(target=_new_recording)
    t.start()
    guided = state.wait_for_guidance(timeout_sec=2.0)
    t.join(timeout=1.0)
    assert guided["status"] == "guidance_received"
    assert [c["id"] for c in guided["pending_guidance"]] == ["new1"]
    assert state.cancelled_by_user is False
    assert state.guard_action() is None


def test_clear_cancel_and_activate_session_clear_latch() -> None:
    state = SessionState()
    state.activate_session()
    state.cancel_current_task()
    assert state.clear_cancel() is True
    assert state.cancelled_by_user is False
    assert state.clear_cancel() is False

    state.cancel_current_task()
    state.deactivate_session()
    assert state.cancelled_by_user is False

    state.activate_session()
    state.cancel_current_task()
    assert state.activate_session() is False
    assert state.cancelled_by_user is False


def test_working_persists_until_listening_and_deactivate_unblocks_wait() -> None:
    state = SessionState()
    state.activate_session()
    assert state.visual_status()["mode"] == "working"

    # track_working supersedes an active listener immediately.
    superseded_box: list[dict] = []

    def _waiter_work() -> None:
        superseded_box.append(state.wait_for_guidance(timeout_sec=5.0))

    t1 = threading.Thread(target=_waiter_work)
    t1.start()

    deadline = time.monotonic() + 1.0
    while state.visual_status()["mode"] != "listening" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert state.visual_status()["mode"] == "listening"

    with state.track_working("ocr", hold_sec=0.0):
        assert state.visual_status()["mode"] == "working"
        assert state.visual_status()["detail"] == "ocr"
        t1.join(timeout=1.0)
        assert not t1.is_alive()
    assert len(superseded_box) == 1
    assert superseded_box[0]["status"] == "interrupted"
    assert state.visual_status()["mode"] == "working"
    assert state.can_record_guidance() is True

    # deactivate_session also unblocks a waiting listener immediately.
    deact_box: list[dict] = []

    def _waiter_deact() -> None:
        deact_box.append(state.wait_for_guidance(timeout_sec=5.0))

    t2 = threading.Thread(target=_waiter_deact)
    t2.start()

    deadline = time.monotonic() + 1.0
    while state.visual_status()["mode"] != "listening" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert state.visual_status()["mode"] == "listening"

    start_deactivate = time.monotonic()
    assert state.deactivate_session() is True
    t2.join(timeout=1.0)
    assert not t2.is_alive()
    assert (time.monotonic() - start_deactivate) < 1.0
    assert len(deact_box) == 1
    assert deact_box[0]["status"] == "interrupted"
    assert state.visual_status()["mode"] == "inactive"


@pytest.mark.asyncio
async def test_wait_for_guidance_async_cancellation_clears_listening() -> None:
    state = SessionState()
    state.activate_session()
    assert state.visual_status()["mode"] == "working"
    assert state.can_record_guidance() is True

    task = asyncio.create_task(state.wait_for_guidance_async(timeout_sec=10.0))
    deadline = time.monotonic() + 1.0
    while state.visual_status()["mode"] != "listening" and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert state.visual_status()["mode"] == "listening"
    assert state.can_record_guidance() is True

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=1.0)

    assert state.visual_status()["mode"] == "working"
    assert state.can_record_guidance() is True


@pytest.mark.asyncio
async def test_wait_for_guidance_async_receives_clip() -> None:
    state = SessionState()
    state.activate_session()

    def _producer() -> None:
        time.sleep(0.06)
        state.finish_recording(_clip("async1", "audio"))

    t = threading.Thread(target=_producer)
    t.start()
    res = await state.wait_for_guidance_async(timeout_sec=2.0)
    t.join(timeout=1.0)

    assert res["status"] == "guidance_received"
    assert [c["id"] for c in res["pending_guidance"]] == ["async1"]
    assert state.visual_status()["mode"] == "working"
    assert state.visual_status()["detail"] == "Reading guidance"
    assert state.can_record_guidance() is True


def test_deactivate_ended_by_user_blocks_actions_and_wakes_waiters() -> None:
    state = SessionState()
    state.activate_session()
    state.finish_recording(_clip("end1", "audio"))

    assert state.deactivate_session(ended_by_user=True) is True
    assert state.session_active is False
    assert state.ended_by_user is True
    assert state.snapshot()["ended_by_user"] is True
    assert state.pending_count() == 0
    assert state.should_stop_input() is True

    for blocker in (state.ended_blocker(), state.cancel_blocker(), state.guard_action()):
        assert blocker is not None
        assert blocker["blocked"] is True
        assert blocker["ended_by_user"] is True
        assert blocker["session_active"] is False
        assert blocker["reason"] == "session_ended_by_user"

    wait_res = state.interruptible_wait(seconds=1.0)
    assert wait_res["status"] == "session_ended_by_user"
    assert wait_res["ended_by_user"] is True
    assert wait_res["session_active"] is False

    guided_sync = state.wait_for_guidance(timeout_sec=1.0)
    assert guided_sync["status"] == "session_ended_by_user"
    assert guided_sync["ended_by_user"] is True
    assert guided_sync["session_active"] is False

    assert state.activate_session() is True
    assert state.ended_by_user is False
    assert state.ended_blocker() is None
    assert state.cancel_blocker() is None
    assert state.guard_action() is None


@pytest.mark.asyncio
async def test_wait_for_guidance_async_wakes_on_ended_by_user() -> None:
    state = SessionState()
    state.activate_session()

    task = asyncio.create_task(state.wait_for_guidance_async(timeout_sec=5.0))
    deadline = time.monotonic() + 1.0
    while state.visual_status()["mode"] != "listening" and time.monotonic() < deadline:
        await asyncio.sleep(0.01)

    state.deactivate_session(ended_by_user=True)
    res = await asyncio.wait_for(task, timeout=1.0)
    assert res["status"] == "session_ended_by_user"
    assert res["ended_by_user"] is True
    assert res["session_active"] is False


def test_steering_queued_state_and_drain_notifies_listeners() -> None:
    state = SessionState()
    state.activate_session()
    seen: list[str] = []
    state.add_listener(lambda: seen.append(state.visual_status()["mode"]))

    # Drain via drain_pending
    state.finish_recording(_clip("sq1", "audio"))
    vs = state.visual_status()
    assert vs["mode"] == "steering_queued"
    assert vs["pending_count"] == 1
    assert vs["paused"] is False
    seen.clear()
    drained = state.drain_pending()
    assert [c["id"] for c in drained] == ["sq1"]
    assert seen == ["working"]
    assert state.visual_status()["mode"] == "working"
    assert state.visual_status()["detail"] == "Reading guidance"

    # Drain via guard_action
    state.finish_recording(_clip("sq2", "video"))
    assert state.visual_status()["mode"] == "steering_queued"
    seen.clear()
    blocker = state.guard_action()
    assert blocker is not None and blocker["reason"] == "pending_guidance_must_be_read_first"
    assert seen == ["working"]

    # Drain via guard_guidance_only
    state.finish_recording(_clip("sq3", "audio"))
    assert state.visual_status()["mode"] == "steering_queued"
    seen.clear()
    g_blocker = state.guard_guidance_only()
    assert g_blocker is not None and g_blocker["reason"] == "pending_guidance_must_be_read_first"
    assert seen == ["working"]

    # Drain via interruptible_wait
    state.finish_recording(_clip("sq4", "audio"))
    assert state.visual_status()["mode"] == "steering_queued"
    seen.clear()
    w_res = state.interruptible_wait(seconds=0.5)
    assert w_res["status"] == "interrupted_by_guidance"
    assert [c["id"] for c in w_res["pending_guidance"]] == ["sq4"]
    assert seen == ["working"]


def test_recording_while_paused_stays_paused_then_shows_steering_queued() -> None:
    state = SessionState()
    state.activate_session()
    assert state.toggle_pause() is True
    assert state.can_record_guidance() is True
    assert state.begin_recording("audio") is True
    assert state.visual_status()["mode"] == "recording_audio"
    assert state.visual_status()["paused"] is True

    state.finish_recording(_clip("pq1", "audio"))
    vs = state.visual_status()
    assert state.paused is True
    assert vs["mode"] == "paused"
    assert vs["pending_count"] == 1
    assert vs["paused"] is True

    assert state.toggle_pause() is False
    vs_after = state.visual_status()
    assert vs_after["mode"] == "steering_queued"
    assert vs_after["pending_count"] == 1
    assert vs_after["paused"] is False


def test_guard_guidance_only_waits_and_yields_without_blocking_pause_or_guide_only() -> None:
    state = SessionState()
    state.activate_session(guide_only=True)
    assert state.guard_guidance_only() is None

    state.set_paused(True)
    assert state.guard_guidance_only() is None
    state.set_paused(False)

    assert state.begin_recording("video") is True
    out: list[dict | None] = []

    def _caller() -> None:
        out.append(state.guard_guidance_only(wait_recording_timeout=5.0))

    t = threading.Thread(target=_caller)
    t.start()
    time.sleep(0.06)
    assert t.is_alive()

    state.finish_recording(_clip("gg1", "video"))
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert len(out) == 1
    blocker = out[0]
    assert blocker is not None
    assert blocker["blocked"] is True
    assert blocker["reason"] == "user_interrupted_with_guidance"
    assert [c["id"] for c in blocker["pending_guidance"]] == ["gg1"]

    state.finish_recording(_clip("gg2", "audio"))
    blocker2 = state.guard_guidance_only()
    assert blocker2 is not None
    assert blocker2["reason"] == "pending_guidance_must_be_read_first"
    assert [c["id"] for c in blocker2["pending_guidance"]] == ["gg2"]

    assert state.guard_guidance_only() is None


def test_persistent_task_label_and_thinking_flag() -> None:
    state = SessionState()
    state.activate_session(task="Opening Firefox")
    vs = state.visual_status()
    assert vs["mode"] == "working"
    assert vs["task"] == "Opening Firefox"
    assert vs["detail"] == ""
    assert vs["thinking"] is True

    with state.track_working("Clicking", hold_sec=0.05):
        vs_mid = state.visual_status()
        assert vs_mid["task"] == "Opening Firefox"
        assert vs_mid["detail"] == "Clicking"
        assert vs_mid["thinking"] is False

    time.sleep(0.08)
    vs_after = state.visual_status()
    assert vs_after["task"] == "Opening Firefox"
    assert vs_after["detail"] == ""
    assert vs_after["thinking"] is True

    # Explicit empty working detail clears task label
    state.set_visual_activity("working", detail="")
    assert state.visual_status()["task"] == ""
    assert state.visual_status()["thinking"] is True

    # New clip clears task label
    state.set_task_label("Checking email")
    assert state.visual_status()["task"] == "Checking email"
    state.finish_recording(_clip("clr1", "audio"))
    assert state.visual_status()["task"] == ""

    # Ready / cancel / deactivate also clear task label
    state.drain_pending()
    state.set_task_label("Opening Settings")
    state.set_visual_activity("ready")
    assert state.visual_status()["task"] == ""

    state.set_task_label("Opening Notepad")
    state.cancel_current_task()
    assert state.visual_status()["task"] == ""

    state.clear_cancel()
    state.set_task_label("Closing app")
    state.deactivate_session()
    assert state.visual_status()["task"] == ""
    assert state.visual_status()["thinking"] is False


def test_task_checklist_lifecycle_and_listening_persistence() -> None:
    state = SessionState()
    state.activate_session(task="Old single label")

    raw_steps = [
        {"title": "  Pause   song  ", "status": "done"},
        {"title": "   ", "status": "pending"},  # empty title dropped
        {"title": "Open YouTube tab", "status": "in_progress"},
        {"title": "Play Star Wars theme", "status": "bogus"},  # invalid -> pending
    ] + [{"title": f"Extra {i}", "status": "pending"} for i in range(15)]

    saved = state.set_tasks(raw_steps)
    assert len(saved) == 12
    assert saved[0] == {"title": "Pause song", "status": "done"}
    assert saved[1] == {"title": "Open YouTube tab", "status": "in_progress"}
    assert saved[2] == {"title": "Play Star Wars theme", "status": "pending"}
    assert state.visual_status()["task"] == ""
    assert state.visual_status()["tasks"] == saved

    # Mid-task steering recording preserves an in-progress checklist
    state.finish_recording(_clip("mid1", "audio"))
    assert len(state.tasks()) == 12
    state.drain_pending()

    # Completed checklist stays visible during listening mode
    done_steps = [
        {"title": "Pause song", "status": "done"},
        {"title": "Play Star Wars theme", "status": "skipped"},
    ]
    state.set_tasks(done_steps)
    assert state.tasks() == done_steps

    def _next_clip() -> None:
        time.sleep(0.05)
        assert state.visual_status()["mode"] == "listening"
        assert state.visual_status()["tasks"] == done_steps
        state.finish_recording(_clip("next1", "audio"))

    t = threading.Thread(target=_next_clip)
    t.start()
    guided = state.wait_for_guidance(timeout_sec=2.0)
    t.join(timeout=1.0)
    assert guided["status"] == "guidance_received"
    # New clip clears the previously completed checklist
    assert state.tasks() == []

    # Cancel and deactivate clear tasks
    state.set_tasks([{"title": "Step A", "status": "in_progress"}])
    state.cancel_current_task()
    assert state.tasks() == []

    state.clear_cancel()
    state.set_tasks([{"title": "Step B", "status": "pending"}])
    state.deactivate_session()
    assert state.tasks() == []
    assert state.visual_status()["tasks"] == []


def test_wait_for_guidance_returns_recording_in_progress_then_receives_clip() -> None:
    state = SessionState()
    state.activate_session()
    assert state.begin_recording("audio") is True

    in_prog = state.wait_for_guidance(timeout_sec=0.05, recording_grace_sec=0.05)
    assert in_prog["status"] == "recording_in_progress"
    assert in_prog["auto_stopped"] is False
    assert in_prog["session_active"] is True
    assert in_prog["recording_in_progress"] is True
    assert in_prog["recording_mode"] == "audio"
    assert in_prog["recording_elapsed_sec"] >= 0.0
    assert in_prog["pending_guidance"] == []
    assert state.session_active is True
    assert state.recording_mode == "audio"

    def _finish() -> None:
        time.sleep(0.05)
        state.finish_recording(_clip("long1", "audio"))

    t = threading.Thread(target=_finish)
    t.start()
    res = state.wait_for_guidance(timeout_sec=2.0, recording_grace_sec=0.05)
    t.join(timeout=1.0)
    assert res["status"] == "guidance_received"
    assert [c["id"] for c in res["pending_guidance"]] == ["long1"]


@pytest.mark.asyncio
async def test_wait_for_guidance_async_returns_recording_in_progress() -> None:
    state = SessionState()
    state.activate_session()
    assert state.begin_recording("audio") is True

    in_prog = await state.wait_for_guidance_async(timeout_sec=0.05, recording_grace_sec=0.05)
    assert in_prog["status"] == "recording_in_progress"
    assert in_prog["auto_stopped"] is False
    assert in_prog["session_active"] is True
    assert in_prog["recording_in_progress"] is True
    assert in_prog["recording_mode"] == "audio"
    assert in_prog["pending_guidance"] == []
    assert state.session_active is True
    assert state.recording_mode == "audio"

    def _finish() -> None:
        time.sleep(0.05)
        state.finish_recording(_clip("along1", "audio"))

    t = threading.Thread(target=_finish)
    t.start()
    res = await state.wait_for_guidance_async(timeout_sec=2.0, recording_grace_sec=0.05)
    t.join(timeout=1.0)
    assert res["status"] == "guidance_received"
    assert [c["id"] for c in res["pending_guidance"]] == ["along1"]


def test_guard_action_and_interruptible_wait_return_recording_in_progress() -> None:
    state = SessionState()
    state.activate_session()
    assert state.begin_recording("audio") is True

    blocker = state.guard_action(wait_recording_timeout=0.05)
    assert blocker is not None
    assert blocker["blocked"] is True
    assert blocker["reason"] == "recording_in_progress"
    assert blocker["session_active"] is True
    assert blocker["recording_in_progress"] is True
    assert blocker["recording_mode"] == "audio"
    assert blocker["recording_elapsed_sec"] >= 0.0
    assert blocker["pending_guidance"] == []

    wait_res = state.interruptible_wait(seconds=0.5, wait_recording_timeout=0.05)
    assert wait_res["ok"] is True
    assert wait_res["status"] == "recording_in_progress"
    assert wait_res["recording_in_progress"] is True
    assert wait_res["recording_mode"] == "audio"
    assert wait_res["recording_elapsed_sec"] >= 0.0
    assert wait_res["pending_guidance"] == []


def test_nested_subtasks_normalization_and_active_summary() -> None:
    from win_computer_use_mcp.task_list import (
        SubtaskItem,
        TaskItem,
        active_task_summary,
        has_unfinished_tasks,
    )

    state = SessionState()
    state.activate_session()

    saved = state.set_tasks(
        [
            {"title": "Open browser", "status": "done"},
            {
                "title": "Export report",
                "status": "in_progress",
                "subtasks": [
                    {"title": "  Navigate   to Reports ", "status": "done"},
                    {"title": "   ", "status": "pending"},  # dropped
                    {"title": "Click Export CSV", "status": "in_progress"},
                    {"title": "Save file", "status": "invalid"},  # -> pending
                ]
                + [{"title": f"Extra {i}", "status": "pending"} for i in range(12)],
            },
        ]
    )
    assert "subtasks" not in saved[0]
    assert len(saved[1]["subtasks"]) == 10
    assert saved[1]["subtasks"][0] == {"title": "Navigate to Reports", "status": "done"}
    assert saved[1]["subtasks"][1] == {"title": "Click Export CSV", "status": "in_progress"}
    assert saved[1]["subtasks"][2] == {"title": "Save file", "status": "pending"}

    tasks_obj = (
        TaskItem("Open browser", "done"),
        TaskItem(
            "Export report",
            "in_progress",
            subtasks=(
                SubtaskItem("Navigate to Reports", "done"),
                SubtaskItem("Click Export CSV", "in_progress"),
            ),
        ),
    )
    assert active_task_summary(tasks_obj) == "2/2 Export report › Click Export CSV"
    assert has_unfinished_tasks(tasks_obj) is True

    # Even if parent task is marked done, an unfinished subtask keeps has_unfinished_tasks True.
    assert (
        has_unfinished_tasks(
            (TaskItem("Parent", "done", subtasks=(SubtaskItem("Sub", "pending"),)),)
        )
        is True
    )
    assert (
        has_unfinished_tasks(
            (TaskItem("Parent", "done", subtasks=(SubtaskItem("Sub", "skipped"),)),)
        )
        is False
    )


def test_is_idle_expired_respects_tasks_pause_pending_and_working_cap() -> None:
    state = SessionState()
    state.activate_session()
    state.last_activity_at = time.monotonic() - 10.0

    # Working with no tasks uses working_idle_timeout_sec (0 disables).
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=20.0) is False
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=0.0) is False
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=5.0) is True

    # Unfinished tasks block idle expiration even past both timeouts.
    state.set_tasks([{"title": "Do work", "status": "in_progress"}])
    state.last_activity_at = time.monotonic() - 10.0
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=1.0) is False

    # Finished tasks use idle_timeout_sec.
    state.set_tasks([{"title": "Do work", "status": "done"}])
    state.last_activity_at = time.monotonic() - 10.0
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=100.0) is True
    assert state.is_idle_expired(0.0, working_idle_timeout_sec=1.0) is False

    # Paused (F10) blocks idle expiration.
    state.set_paused(True)
    state.last_activity_at = time.monotonic() - 10.0
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=1.0) is False
    state.set_paused(False)

    # Pending guidance clip blocks idle expiration.
    state.finish_recording(_clip("pend1", "audio"))
    state.last_activity_at = time.monotonic() - 10.0
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=1.0) is False
    state.drain_pending()

    # Ready and stopped use idle_timeout_sec.
    state.set_visual_activity("ready")
    state.last_activity_at = time.monotonic() - 10.0
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=100.0) is True

    state.cancel_current_task()
    state.last_activity_at = time.monotonic() - 10.0
    assert state.is_idle_expired(1.0, working_idle_timeout_sec=100.0) is True
