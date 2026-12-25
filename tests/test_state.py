"""Tests for thread-safe SkydiveState (pause, interrupt-before-act, wait_for_guidance)."""

from __future__ import annotations

import threading
import time

from skydive_mcp.state import GuidanceClip, SkydiveState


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
    state = SkydiveState()
    assert state.guard_action() is None


def test_guard_action_blocks_when_paused_f10() -> None:
    state = SkydiveState()
    assert state.toggle_pause() is True
    blocker = state.guard_action()
    assert blocker is not None
    assert blocker["blocked"] is True
    assert blocker["reason"] == "paused_by_user_f10"
    assert state.toggle_pause() is False
    assert state.guard_action() is None


def test_guard_action_waits_for_recording_and_drains_clip() -> None:
    state = SkydiveState()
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
    state = SkydiveState()
    state.finish_recording(_clip("c2", "video"))
    blocker = state.guard_action()
    assert blocker is not None
    assert blocker["reason"] == "pending_guidance_must_be_read_first"
    assert [c["id"] for c in blocker["pending_guidance"]] == ["c2"]
    assert state.guard_action() is None


def test_wait_for_guidance_wakeup_and_timeout() -> None:
    state = SkydiveState()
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
    state = SkydiveState()
    done = state.interruptible_wait(seconds=0.06)
    assert done["status"] == "completed"
    assert done["pending_guidance"] == []

    # Wake immediately on F10 pause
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

    # Reset pause and wake immediately when guidance arrives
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
    state = SkydiveState()
    state.finish_recording(_clip("d1", "audio"))
    state.finish_recording(_clip("d2", "video"))
    drained = state.drain_pending()
    assert [c["id"] for c in drained] == ["d1", "d2"]
    assert state.snapshot()["delivered_count"] == 2

    # Grace period keeps newly delivered clips intact
    assert state.pop_delivered_for_cleanup(min_age_sec=5.0) == []
    assert state.snapshot()["delivered_count"] == 2

    # Explicit ack deletes target immediately even during grace window
    popped = state.pop_delivered_for_cleanup(targets=["d1"], min_age_sec=5.0)
    assert [c.id for c in popped] == ["d1"]
    assert [c["id"] for c in state.recent_clips()] == ["d2"]

    # After grace expires, remaining delivered clip is eligible
    time.sleep(0.05)
    popped_age = state.pop_delivered_for_cleanup(min_age_sec=0.02)
    assert [c.id for c in popped_age] == ["d2"]
    assert state.recent_clips() == []
    assert state.snapshot()["delivered_count"] == 0


def test_tracked_clip_paths_includes_pending_and_delivered() -> None:
    state = SkydiveState()
    c1 = _clip("p1", "audio")
    c2 = _clip("p2", "video")
    state.finish_recording(c1)
    assert state.tracked_clip_paths() == [c1.path]

    state.drain_pending()
    state.finish_recording(c2)
    tracked = state.tracked_clip_paths()
    assert set(tracked) == {c1.path, c2.path}


def test_cancel_current_task_blocks_actions_and_wakes_wait() -> None:
    state = SkydiveState()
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
    assert blocker is not None
    assert blocker["blocked"] is True
    assert blocker["cancelled"] is True
    assert blocker["reason"] == "cancelled_by_user"

    wait_res = state.interruptible_wait(seconds=1.0)
    assert wait_res["status"] == "cancelled_by_user"
    assert wait_res["cancelled"] is True

    # finish_recording(None) preserves cancel latch
    state.finish_recording(None)
    assert state.cancelled_by_user is True

    # wait_for_guidance still waits for a new clip, and new clip clears cancel latch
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
    state = SkydiveState()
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

