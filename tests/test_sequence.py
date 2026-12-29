"""Unit tests for the interruptible action_sequence tool."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from win_computer_use_mcp.app import AppContext
from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.state import GuidanceClip, SessionState, utc_now_iso
from win_computer_use_mcp.tools import sequence as seq_mod
from win_computer_use_mcp.tools.sequence import ActionStep, execute_action_sequence, validate_steps


def _make_app(tmp_path: Path) -> AppContext:
    class _StubRecorder:
        def active_paths(self) -> list[str]:
            return []

        def abort(self) -> None:
            pass

    class _StubHotkeys:
        is_running = False
        startup_error = None

        def start(self) -> bool:
            return True

        def stop(self) -> None:
            pass

    class _StubTTS:
        def close(self) -> None:
            pass

    class _StubUIA:
        def close(self) -> None:
            pass

    cfg = ComputerUseConfig(
        recordings_dir=tmp_path / "recordings",
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        click_feedback=False,
        beeps_enabled=False,
        session_idle_timeout_sec=0.0,
    )
    cfg.recordings_dir.mkdir(parents=True, exist_ok=True)
    return AppContext(
        config=cfg,
        state=SessionState(),
        recorder=_StubRecorder(),  # type: ignore[arg-type]
        hotkeys=_StubHotkeys(),  # type: ignore[arg-type]
        tts=_StubTTS(),  # type: ignore[arg-type]
        uia=_StubUIA(),  # type: ignore[arg-type]
    )


def _patch_io(monkeypatch: Any, calls: list[tuple[str, Any]]) -> None:
    monkeypatch.setattr(
        seq_mod,
        "resolve_monitor",
        lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
    )
    monkeypatch.setattr(seq_mod, "normalized_to_screen", lambda x, y, _mon: (int(x), int(y)))
    monkeypatch.setattr(seq_mod, "get_cursor_pos", lambda: (10, 20))
    monkeypatch.setattr(seq_mod, "mouse_move", lambda x, y: calls.append(("mouse_move", (x, y))))
    monkeypatch.setattr(
        seq_mod,
        "mouse_click",
        lambda btn, clicks=1, modifiers=None: calls.append(("mouse_click", (btn, clicks, modifiers))),
    )
    monkeypatch.setattr(
        seq_mod,
        "mouse_drag",
        lambda x1, y1, x2, y2, duration_ms=180, modifiers=None, button="left", should_stop=None: calls.append(
            ("mouse_drag", (x1, y1, x2, y2, duration_ms, modifiers))
        ),
    )
    monkeypatch.setattr(
        seq_mod,
        "mouse_path",
        lambda points, press_button=None, duration_ms=400, modifiers=None, should_stop=None: (
            calls.append(("mouse_path", (list(points), press_button, duration_ms, modifiers))),
            {"points_sent": len(points), "total_points": len(points), "interrupted": False},
        )[1],
    )
    monkeypatch.setattr(
        seq_mod,
        "mouse_scroll",
        lambda delta_y=0, delta_x=0: calls.append(("mouse_scroll", (delta_y, delta_x))),
    )
    monkeypatch.setattr(
        seq_mod,
        "keyboard_type",
        lambda text, should_stop=None: (calls.append(("type", text)), len(text))[1],
    )
    monkeypatch.setattr(
        seq_mod,
        "keyboard_press",
        lambda keys, repeat=1, should_stop=None: (calls.append(("press", (keys, repeat))), repeat)[1],
    )
    monkeypatch.setattr(seq_mod, "keyboard_hotkey", lambda keys: calls.append(("hotkey", keys)))
    monkeypatch.setattr(
        seq_mod,
        "paste_text",
        lambda text: (calls.append(("paste", text)), {"ok": True, "action": "paste"})[1],
    )
    monkeypatch.setattr(
        seq_mod,
        "set_clipboard_text",
        lambda text: (calls.append(("clipboard_set", text)), {"ok": True, "action": "set"})[1],
    )
    monkeypatch.setattr(
        seq_mod,
        "window_op",
        lambda action, hwnd=None, title="", process="": (
            calls.append(("focus", (action, hwnd, title, process))),
            {"ok": True, "window": {"hwnd": 4242, "title": title or "Firefox", "process_name": process}},
        )[1],
    )
    monkeypatch.setattr(seq_mod, "is_window_uipi_blocked", lambda _hwnd: False)


def _patch_screenshot(monkeypatch: Any, captured_hwnds: list[int | None]) -> None:
    from win_computer_use_mcp.tools import _common as common_mod

    def _fake_capture(
        monitor: str = "active",
        max_width: int = 1280,
        hwnd: int | None = None,
        window_only: bool = False,
        grid: bool = False,
    ) -> tuple[bytes, dict[str, Any]]:
        captured_hwnds.append(hwnd)
        return (b"fakejpeg", {"monitor": monitor, "hwnd": hwnd, "window_only": window_only, "grid": grid})

    monkeypatch.setattr(common_mod, "capture_screenshot", _fake_capture)


def test_happy_path_sequence_and_hwnd_propagation(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    captured_hwnds: list[int | None] = []
    _patch_io(monkeypatch, calls)
    _patch_screenshot(monkeypatch, captured_hwnds)

    seen_poll_hwnds: list[int | None] = []

    def _fake_poll(app_ctx: AppContext, **kwargs: Any) -> tuple[dict[str, Any], None]:
        seen_poll_hwnds.append(kwargs.get("hwnd"))
        return ({"ok": True, "status": "changed", "changed": True, "diff_pct": 12.5, "elapsed_sec": 0.2}, None)

    monkeypatch.setattr(seq_mod, "poll_for_change", _fake_poll)

    steps = [
        ActionStep(op="focus", process="firefox.exe"),
        ActionStep(op="hotkey", keys="ctrl+t"),
        ActionStep(op="type", text="https://example.com"),
        ActionStep(op="press", keys="enter"),
        ActionStep(op="wait_for_change", timeout_sec=2.0, settle_ms=100),
    ]
    res = execute_action_sequence(
        app,
        steps,
        default_delay_ms=0,
        window_only=True,
        screenshot_after=True,
        after_delay_ms=0,
    )
    assert res.content[0].type == "image"
    payload = json.loads(res.content[1].text)
    assert payload["ok"] is True
    assert payload["completed_count"] == 5
    assert payload["total_count"] == 5
    assert [c[0] for c in calls] == ["focus", "hotkey", "type", "press"]
    assert seen_poll_hwnds == [4242]
    assert captured_hwnds == [4242]
    assert payload["results"][4]["changed"] is True


def test_validation_rejects_bad_steps_without_executing(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    bad_cases = [
        [],
        [ActionStep(op="wait", seconds=0.05) for _ in range(16)],
        [ActionStep(op="hotkey")],
        [ActionStep(op="press")],
        [ActionStep(op="move", x=100)],
        [ActionStep(op="drag", x=10, y=20, x2=30)],
        [ActionStep(op="click", x=100)],
        [ActionStep(op="type")],
        [ActionStep(op="focus")],
    ]
    for steps in bad_cases:
        assert validate_steps(steps) is not None
        res = execute_action_sequence(app, steps, default_delay_ms=0)
        data = json.loads(res.content[0].text)
        assert data["ok"] is False
        assert data["completed_count"] == 0
        assert calls == []


def test_mid_sequence_pause_cancel_and_guidance_guards(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    # Pause mid-sequence on step 1
    def _hotkey_then_pause(keys: str) -> None:
        calls.append(("hotkey", keys))
        app.state.set_paused(True)

    monkeypatch.setattr(seq_mod, "keyboard_hotkey", _hotkey_then_pause)
    res = execute_action_sequence(
        app,
        [ActionStep(op="hotkey", keys="ctrl+t"), ActionStep(op="type", text="never")],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is False
    assert data["blocked"] is True
    assert data["reason"] == "paused_by_user_f10"
    assert data["stopped_at"] == 1
    assert data["completed_count"] == 1
    assert [c[0] for c in calls] == ["hotkey"]

    # Cancel mid-sequence
    app.state.set_paused(False)
    calls.clear()

    def _hotkey_then_cancel(keys: str) -> None:
        calls.append(("hotkey", keys))
        app.state.cancel_current_task()

    monkeypatch.setattr(seq_mod, "keyboard_hotkey", _hotkey_then_cancel)
    res = execute_action_sequence(
        app,
        [ActionStep(op="hotkey", keys="ctrl+l"), ActionStep(op="type", text="never")],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["blocked"] is True
    assert data["cancelled"] is True
    assert data["reason"] == "cancelled_by_user"
    assert data["stopped_at"] == 1
    assert [c[0] for c in calls] == ["hotkey"]

    # Pending guidance mid-sequence
    app.state.clear_cancel()
    calls.clear()
    clip_path = app.config.recordings_dir / "g.mp3"
    clip_path.write_bytes(b"mp3")

    def _hotkey_then_guidance(keys: str) -> None:
        calls.append(("hotkey", keys))
        app.state.begin_recording("audio")
        app.state.finish_recording(
            GuidanceClip(
                id="g1",
                kind="audio",
                path=str(clip_path),
                duration_sec=1.0,
                created_at=utc_now_iso(),
            )
        )

    monkeypatch.setattr(seq_mod, "keyboard_hotkey", _hotkey_then_guidance)
    res = execute_action_sequence(
        app,
        [ActionStep(op="hotkey", keys="ctrl+f"), ActionStep(op="type", text="never")],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["blocked"] is True
    assert data["reason"] == "pending_guidance_must_be_read_first"
    assert data["stopped_at"] == 1
    assert len(data["pending_guidance"]) == 1
    assert [c[0] for c in calls] == ["hotkey"]


def test_guide_only_allows_focus_and_wait_blocks_click(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)
    app.state.activate_session(guide_only=True)

    res = execute_action_sequence(
        app,
        [
            ActionStep(op="focus", process="firefox.exe"),
            ActionStep(op="wait", seconds=0.05),
            ActionStep(op="click", x=100, y=100),
        ],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is False
    assert data["blocked"] is True
    assert data["reason"] == "guide_only_mode"
    assert data["completed_count"] == 2
    assert data["stopped_at"] == 2
    assert [c[0] for c in calls] == ["focus"]


def test_require_change_defaults_and_opt_in_click_assertion(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    captured_hwnds: list[int | None] = []
    _patch_io(monkeypatch, calls)
    _patch_screenshot(monkeypatch, captured_hwnds)

    monkeypatch.setattr(seq_mod, "resolve_capture_rect", lambda **_kw: (1, {"left": 0, "top": 0, "width": 10, "height": 10}, None))
    monkeypatch.setattr(seq_mod, "grab_thumbnail", lambda _rect: object())

    # 1) wait_for_change defaults to require_change=True and aborts while still returning screenshot_after
    monkeypatch.setattr(
        seq_mod,
        "poll_for_change",
        lambda *_a, **_kw: ({"ok": True, "status": "timeout", "changed": False, "diff_pct": 0.0, "elapsed_sec": 0.2}, None),
    )
    res = execute_action_sequence(
        app,
        [ActionStep(op="wait_for_change", timeout_sec=0.2), ActionStep(op="type", text="never")],
        default_delay_ms=0,
        screenshot_after=True,
    )
    assert res.content[0].type == "image"
    data = json.loads(res.content[1].text)
    assert data["ok"] is False
    assert data["stop_reason"] == "no_change"
    assert data["stopped_at"] == 0
    assert data["completed_count"] == 0
    assert calls == []

    # 2) wait_for_change with require_change=False continues
    res = execute_action_sequence(
        app,
        [
            ActionStep(op="wait_for_change", timeout_sec=0.2, require_change=False),
            ActionStep(op="type", text="hello"),
        ],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is True
    assert data["completed_count"] == 2
    assert calls == [("type", "hello")]

    # 3) click with require_change=True aborts when no diff
    calls.clear()
    res = execute_action_sequence(
        app,
        [
            ActionStep(op="click", x=50, y=60, require_change=True),
            ActionStep(op="type", text="never"),
        ],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is False
    assert data["stop_reason"] == "no_change"
    assert data["stopped_at"] == 0
    assert data["results"][0]["screen_changed"] is False
    assert [c[0] for c in calls] == ["mouse_move", "mouse_click"]

    # 4) click with require_change=True passes when diff occurs
    calls.clear()
    monkeypatch.setattr(
        seq_mod,
        "poll_for_change",
        lambda *_a, **_kw: ({"ok": True, "status": "changed", "changed": True, "diff_pct": 8.2, "elapsed_sec": 0.1}, None),
    )
    res = execute_action_sequence(
        app,
        [
            ActionStep(op="click", x=50, y=60, require_change=True),
            ActionStep(op="type", text="after"),
        ],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is True
    assert data["completed_count"] == 2
    assert data["results"][0]["screen_changed"] is True
    assert [c[0] for c in calls] == ["mouse_move", "mouse_click", "type"]


def test_step_error_stops_immediately(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)
    monkeypatch.setattr(
        seq_mod,
        "window_op",
        lambda **_kw: {"ok": False, "error": "window not found"},
    )
    res = execute_action_sequence(
        app,
        [ActionStep(op="focus", title="Missing"), ActionStep(op="type", text="never")],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is False
    assert data["stop_reason"] == "step_error"
    assert data["stopped_at"] == 0
    assert data["completed_count"] == 0
    assert calls == []

    monkeypatch.setattr(
        seq_mod,
        "set_clipboard_text",
        lambda _text: {"ok": False, "error": "clipboard busy"},
    )
    res = execute_action_sequence(
        app,
        [ActionStep(op="clipboard_set", text="abc"), ActionStep(op="hotkey", keys="ctrl+v")],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is False
    assert data["stop_reason"] == "step_error"
    assert data["stopped_at"] == 0
    assert calls == []


def test_click_ui_guardrails(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 1001)
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 1001)

    uia_queries: list[dict[str, Any]] = []
    uia_responses: list[dict[str, Any]] = []

    class _MockUIA:
        def inspect(self, **kwargs: Any) -> dict[str, Any]:
            uia_queries.append(kwargs)
            return uia_responses.pop(0)

        def close(self) -> None:
            pass

    app.uia = _MockUIA()  # type: ignore[assignment]

    # 1) Happy path: exact, single match, enabled_only, same fg & unoccluded
    uia_responses.append({
        "ok": True,
        "hwnd": 1001,
        "elements": [{"type": "Button", "name": "Apply", "center": [300.0, 400.0], "rect_normalized": {"x": 280.0, "y": 385.0, "width": 40.0, "height": 30.0}}],
    })
    res = execute_action_sequence(app, [ActionStep(op="click_ui", query="Apply")], hwnd=1001, default_delay_ms=0)
    data = json.loads(res.content[0].text)
    assert data["ok"] is True
    assert data["results"][0]["matched_name"] == "Apply"
    assert [c[0] for c in calls] == ["mouse_move", "mouse_click"]
    assert uia_queries[0]["exact"] is True
    assert uia_queries[0]["enabled_only"] is True
    assert uia_queries[0]["interactive_only"] is True

    # 2) target_not_found
    calls.clear()
    uia_responses.append({"ok": True, "hwnd": 1001, "elements": []})
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_ui", query="Missing")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "target_not_found"
    assert calls == []

    # 3) ambiguous_target returns candidates without clicking
    uia_responses.append({
        "ok": True,
        "hwnd": 1001,
        "elements": [
            {"type": "Button", "name": "Close", "center": [100.0, 100.0], "rect_normalized": {}},
            {"type": "Button", "name": "Close", "center": [900.0, 100.0], "rect_normalized": {}},
        ],
    })
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_ui", query="Close")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "ambiguous_target"
    assert len(data["results"][0]["candidates"]) == 2
    assert calls == []

    # 4) focus_changed aborts before UIA scan
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 9999)
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_ui", query="Apply")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "focus_changed"
    assert calls == []

    # 5) target_occluded aborts before clicking
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 1001)
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 7777)
    uia_responses.append({
        "ok": True,
        "hwnd": 1001,
        "elements": [{"type": "Button", "name": "Apply", "center": [300.0, 400.0], "rect_normalized": {}}],
    })
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_ui", query="Apply")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "target_occluded"
    assert data["results"][0]["occluding_hwnd"] == 7777
    assert calls == []

    # 6) post-scan pause blocks click
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 1001)

    class _PausingUIA:
        def inspect(self, **_kw: Any) -> dict[str, Any]:
            app.state.set_paused(True)
            return {
                "ok": True,
                "hwnd": 1001,
                "elements": [{"type": "Button", "name": "Apply", "center": [300.0, 400.0], "rect_normalized": {}}],
            }

        def close(self) -> None:
            pass

    app.uia = _PausingUIA()  # type: ignore[assignment]
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_ui", query="Apply")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["blocked"] is True and data["reason"] == "paused_by_user_f10"
    assert calls == []


def test_wait_for_ui_and_change_gated_wait_for_text(tmp_path: Path, monkeypatch: Any) -> None:
    import numpy as np

    app = _make_app(tmp_path)
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 1001)
    monkeypatch.setattr(seq_mod, "resolve_capture_rect", lambda **_kw: ({}, {"left": 0, "top": 0, "width": 10, "height": 10}, None))

    # wait_for_ui succeeds on 2nd poll
    ui_calls = 0

    class _SeqUIA:
        def inspect(self, **_kw: Any) -> dict[str, Any]:
            nonlocal ui_calls
            ui_calls += 1
            if ui_calls < 2:
                return {"ok": True, "elements": []}
            return {"ok": True, "elements": [{"type": "Text", "name": "Ready", "center": [50, 50]}]}

        def close(self) -> None:
            pass

    app.uia = _SeqUIA()  # type: ignore[assignment]
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="wait_for_ui", query="Ready", timeout_sec=1.0)], default_delay_ms=0).content[0].text
    )
    assert data["ok"] is True
    assert data["results"][0]["found"] is True
    assert data["results"][0]["attempts"] == 2

    # wait_for_text skips OCR when thumbnail is unchanged, re-runs when thumbnail changes
    thumbs = iter([
        np.zeros((10, 10), dtype=np.float32),
        np.zeros((10, 10), dtype=np.float32),  # unchanged -> skip OCR
        np.ones((10, 10), dtype=np.float32),   # changed -> re-run OCR -> match!
    ])
    monkeypatch.setattr(seq_mod, "grab_thumbnail", lambda _rect: next(thumbs))
    ocr_calls = 0

    class _SeqOCR:
        def ocr_capture(self, **_kw: Any) -> dict[str, Any]:
            nonlocal ocr_calls
            ocr_calls += 1
            if ocr_calls == 1:
                return {"ok": True, "matches": []}
            return {"ok": True, "matches": [{"text": "Loaded", "center": [100, 100]}]}

        def close(self) -> None:
            pass

    app.ocr = _SeqOCR()  # type: ignore[assignment]
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="wait_for_text", query="Loaded", timeout_sec=1.5)], default_delay_ms=0).content[0].text
    )
    assert data["ok"] is True
    assert data["results"][0]["found"] is True
    assert data["results"][0]["ocr_runs"] == 2


def test_validation_rejects_bad_target_ops(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    for bad in (
        [ActionStep(op="click_ui", query="   ")],
        [ActionStep(op="click_ui", query="Save", clicks=3)],
        [ActionStep(op="click_text", query="   ")],
        [ActionStep(op="click_text", query="Save", clicks=3)],
        [ActionStep(op="wait_for_ui", query="")],
        [ActionStep(op="wait_for_text", query="")],
    ):
        assert validate_steps(bad) is not None
        data = json.loads(execute_action_sequence(app, bad, default_delay_ms=0).content[0].text)
        assert data["ok"] is False


def test_paste_without_text_uses_existing_clipboard(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    res = execute_action_sequence(
        app,
        [ActionStep(op="clipboard_set", text="hello"), ActionStep(op="paste")],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is True
    assert data["completed_count"] == 2
    assert data["results"][1]["from_clipboard"] is True
    assert calls == [("clipboard_set", "hello"), ("hotkey", "ctrl+v")]


def test_click_text_guardrails(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 1001)
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 1001)

    ocr_queries: list[dict[str, Any]] = []
    ocr_responses: list[dict[str, Any]] = []

    class _MockOCR:
        def ocr_capture(self, **kwargs: Any) -> dict[str, Any]:
            ocr_queries.append(kwargs)
            return ocr_responses.pop(0)

        def close(self) -> None:
            pass

    app.ocr = _MockOCR()  # type: ignore[assignment]

    # 1) Happy path: exact default, include_screen_center=True, window_only=True, click
    ocr_responses.append({
        "ok": True,
        "hwnd": 1001,
        "matches": [
            {
                "text": "Rename branch",
                "line": "Rename branch",
                "center": [891.0, 633.0],
                "screen_center": [1710, 683],
                "rect_normalized": {"x": 875.0, "y": 627.0, "width": 32.0, "height": 12.0},
            }
        ],
    })
    res = execute_action_sequence(
        app,
        [ActionStep(op="click_text", query="Rename branch")],
        hwnd=1001,
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is True
    assert data["results"][0]["matched_text"] == "Rename branch"
    assert data["results"][0]["screen_pos"] == {"x": 1710, "y": 683}
    assert ocr_queries[0]["exact"] is True
    assert ocr_queries[0]["include_screen_center"] is True
    assert ocr_queries[0]["window_only"] is True
    assert calls == [("mouse_move", (1710, 683)), ("mouse_click", ("left", 1, None))]

    # 2) target_not_found
    calls.clear()
    ocr_responses.append({"ok": True, "hwnd": 1001, "matches": []})
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_text", query="Missing")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "target_not_found"
    assert calls == []

    # 3) ambiguous_target returns candidates without clicking
    ocr_responses.append({
        "ok": True,
        "hwnd": 1001,
        "matches": [
            {"text": "Save", "line": "Save draft", "center": [100.0, 100.0], "rect_normalized": {}},
            {"text": "Save", "line": "Save changes", "center": [500.0, 500.0], "rect_normalized": {}},
        ],
    })
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_text", query="Save")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "ambiguous_target"
    assert len(data["results"][0]["candidates"]) == 2
    assert calls == []

    # 4) focus_changed aborts before OCR scan
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 9999)
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_text", query="Save")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "focus_changed"
    assert calls == []

    # 5) target_occluded aborts before clicking
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 1001)
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 7777)
    ocr_responses.append({
        "ok": True,
        "hwnd": 1001,
        "matches": [{"text": "Save", "line": "Save", "center": [300.0, 400.0], "rect_normalized": {}}],
    })
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_text", query="Save")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "target_occluded"
    assert data["results"][0]["occluding_hwnd"] == 7777
    assert calls == []

    # 6) elevated_window_uipi blocks click
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 1001)
    monkeypatch.setattr(seq_mod, "is_window_uipi_blocked", lambda h: h == 1001)
    ocr_responses.append({
        "ok": True,
        "hwnd": 1001,
        "matches": [{"text": "Save", "line": "Save", "center": [300.0, 400.0], "rect_normalized": {}}],
    })
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_text", query="Save")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["stop_reason"] == "elevated_window_uipi"
    assert calls == []

    # 7) post-scan pause blocks click
    monkeypatch.setattr(seq_mod, "is_window_uipi_blocked", lambda _h: False)

    class _PausingOCR:
        def ocr_capture(self, **_kw: Any) -> dict[str, Any]:
            app.state.set_paused(True)
            return {
                "ok": True,
                "hwnd": 1001,
                "matches": [{"text": "Save", "line": "Save", "center": [300.0, 400.0], "rect_normalized": {}}],
            }

        def close(self) -> None:
            pass

    app.ocr = _PausingOCR()  # type: ignore[assignment]
    data = json.loads(
        execute_action_sequence(app, [ActionStep(op="click_text", query="Save")], hwnd=1001, default_delay_ms=0).content[0].text
    )
    assert data["ok"] is False and data["blocked"] is True and data["reason"] == "paused_by_user_f10"
    assert calls == []


def test_op_aware_default_delays(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    waited: list[float] = []
    monkeypatch.setattr(
        app.state,
        "interruptible_wait",
        lambda s: (waited.append(s), {"ok": True, "status": "completed", "elapsed_sec": s})[1],
    )
    for op, expected in (
        ("type", 0.05),
        ("press", 0.08),
        ("click", 0.12),
        ("wait_for_change", None),
    ):
        waited.clear()
        res, timed_out = seq_mod._sleep_between_steps(app, ActionStep(op=op, text="x", keys="a"), default_delay_ms=120)
        assert res is None
        assert timed_out is False
        if expected is None:
            assert waited == []
        else:
            assert waited == [expected]

    # Explicit non-default default_delay_ms overrides op-aware map
    waited.clear()
    seq_mod._sleep_between_steps(app, ActionStep(op="type", text="x"), default_delay_ms=200)
    assert waited == [0.2]


def test_click_ui_uses_exact_screen_center_across_monitors(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 2002)
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 2002)

    seen_kwargs: list[dict[str, Any]] = []

    class _CrossMonUIA:
        def inspect(self, **kwargs: Any) -> dict[str, Any]:
            seen_kwargs.append(kwargs)
            return {
                "ok": True,
                "hwnd": 2002,
                "elements": [
                    {
                        "type": "Button",
                        "name": "OK",
                        "center": [-234.0, 296.0],
                        "screen_center": [-450, 320],
                        "rect_normalized": {},
                    }
                ],
            }

        def close(self) -> None:
            pass

    app.uia = _CrossMonUIA()  # type: ignore[assignment]
    res = execute_action_sequence(
        app,
        [ActionStep(op="click_ui", query="OK")],
        hwnd=2002,
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is True
    assert seen_kwargs[0]["include_screen_center"] is True
    assert data["results"][0]["screen_pos"] == {"x": -450, "y": 320}
    assert ("mouse_move", (-450, 320)) in calls


def test_drag_with_end_monitor_across_mismatched_resolutions(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    mon1 = {"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080}
    mon2 = {"index": 2, "left": 1920, "top": 0, "width": 2560, "height": 1440}
    monkeypatch.setattr(seq_mod, "resolve_monitor", lambda m: mon2 if m == "2" else mon1)
    monkeypatch.setattr(
        seq_mod,
        "normalized_to_screen",
        lambda x, y, mon: (
            mon["left"] + round((x / 1000.0) * (mon["width"] - 1)),
            mon["top"] + round((y / 1000.0) * (mon["height"] - 1)),
        ),
    )

    res = execute_action_sequence(
        app,
        [ActionStep(op="drag", x=500, y=500, x2=500, y2=500, monitor="1", end_monitor="2", duration_ms=300)],
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is True
    assert data["results"][0]["end_monitor_index"] == 2
    assert data["results"][0]["screen_pos"] == {"x": 960, "y": 540}
    assert data["results"][0]["end_screen_pos"] == {"x": 3200, "y": 720}
    assert calls == [("mouse_drag", (960, 540, 3200, 720, 300, None))]


def test_click_ui_and_click_text_allow_owned_popup_but_block_unrelated(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    # Owned popup 2001 belongs to owner window 1001; 7777 is unrelated.
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 2001)
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 2001)
    monkeypatch.setattr(
        seq_mod,
        "is_same_window_or_owned",
        lambda h, owner: (h, owner) == (2001, 1001),
    )

    class _OwnedUIA:
        def inspect(self, **_kwargs: Any) -> dict[str, Any]:
            return {
                "ok": True,
                "hwnd": 1001,
                "elements": [
                    {
                        "type": "Button",
                        "name": "Don't save",
                        "center": [500.0, 550.0],
                        "rect_normalized": {},
                    }
                ],
            }

        def close(self) -> None:
            pass

    class _OwnedOCR:
        def ocr_capture(self, **_kwargs: Any) -> dict[str, Any]:
            return {
                "ok": True,
                "hwnd": 1001,
                "matches": [
                    {
                        "text": "Don't save",
                        "line": "Don't save",
                        "center": [500.0, 550.0],
                        "rect_normalized": {},
                    }
                ],
            }

        def close(self) -> None:
            pass

    app.uia = _OwnedUIA()  # type: ignore[assignment]
    app.ocr = _OwnedOCR()  # type: ignore[assignment]

    ui_res = json.loads(
        execute_action_sequence(
            app, [ActionStep(op="click_ui", query="Don't save")], hwnd=1001, default_delay_ms=0
        ).content[0].text
    )
    assert ui_res["ok"] is True

    calls.clear()
    txt_res = json.loads(
        execute_action_sequence(
            app, [ActionStep(op="click_text", query="Don't save")], hwnd=1001, default_delay_ms=0
        ).content[0].text
    )
    assert txt_res["ok"] is True

    # Unrelated window 7777 still triggers target_occluded
    calls.clear()
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 7777)
    ui_occ = json.loads(
        execute_action_sequence(
            app, [ActionStep(op="click_ui", query="Don't save")], hwnd=1001, default_delay_ms=0
        ).content[0].text
    )
    assert ui_occ["ok"] is False and ui_occ["stop_reason"] == "target_occluded"
    assert ui_occ["results"][0]["occluding_hwnd"] == 7777
    assert calls == []

    txt_occ = json.loads(
        execute_action_sequence(
            app, [ActionStep(op="click_text", query="Don't save")], hwnd=1001, default_delay_ms=0
        ).content[0].text
    )
    assert txt_occ["ok"] is False and txt_occ["stop_reason"] == "target_occluded"
    assert txt_occ["results"][0]["occluding_hwnd"] == 7777
    assert calls == []


def test_open_op_validation_guide_only_and_resets_expected_hwnd(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)
    monkeypatch.setattr(
        seq_mod,
        "open_target",
        lambda target, args="": (
            calls.append(("open", (target, args))),
            {"ok": True, "target": target, "args": args},
        )[1],
    )
    # Simulate old foreground window 1001 before open, new window 2002 after open.
    fg_state = {"hwnd": 1001}
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: fg_state["hwnd"])
    monkeypatch.setattr(seq_mod, "get_root_window_at_point", lambda _x, _y: 2002)
    monkeypatch.setattr(seq_mod, "is_same_window_or_owned", lambda a, b: a == b)

    class _StubUIA:
        def inspect(self, **_kwargs: Any) -> dict[str, Any]:
            fg_state["hwnd"] = 2002
            return {
                "ok": True,
                "hwnd": 2002,
                "elements": [{"name": "OK", "type": "Button", "center": [500.0, 500.0], "screen_center": [500, 500]}],
            }

        def close(self) -> None:
            pass

    app.uia = _StubUIA()  # type: ignore[assignment]

    # Validation requires non-empty target.
    assert validate_steps([ActionStep(op="open", target="   ")]) is not None

    # Guide-only mode blocks open (mutating).
    app.state.set_guide_only(True)
    go_res = json.loads(
        execute_action_sequence(app, [ActionStep(op="open", target="notepad.exe")], default_delay_ms=0).content[0].text
    )
    assert go_res["blocked"] is True and go_res["reason"] == "guide_only_mode"
    assert calls == []
    app.state.set_guide_only(False)

    # open resets expected_hwnd so a following click_ui on the new window does not fail focus_changed.
    res = json.loads(
        execute_action_sequence(
            app,
            [
                ActionStep(op="open", target="notepad.exe", args="notes.txt"),
                ActionStep(op="click_ui", query="OK"),
            ],
            hwnd=1001,
            default_delay_ms=0,
        ).content[0].text
    )
    assert res["ok"] is True
    assert res["completed_count"] == 2
    assert calls[0] == ("open", ("notepad.exe", "notes.txt"))
    assert ("mouse_click", ("left", 1, None)) in calls


def test_focus_step_polling_uipi_interrupt_timeout_and_single_shot(tmp_path: Path, monkeypatch: Any) -> None:
    import time as time_mod

    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    # 1) Polling retries until found.
    attempts = {"n": 0}

    def _eventual_focus(action: str, hwnd: int | None = None, title: str = "", process: str = "") -> dict[str, Any]:
        attempts["n"] += 1
        calls.append(("focus_try", attempts["n"]))
        if attempts["n"] < 2:
            return {"ok": False, "error": "Window not found"}
        return {"ok": True, "window": {"hwnd": 3333, "title": title or "App", "process_name": process}}

    monkeypatch.setattr(seq_mod, "window_op", _eventual_focus)
    res_ok = json.loads(
        execute_action_sequence(
            app, [ActionStep(op="focus", process="app.exe", timeout_sec=1.5)], default_delay_ms=0
        ).content[0].text
    )
    assert res_ok["ok"] is True
    assert res_ok["results"][0]["attempts"] == 2
    assert "elapsed_sec" in res_ok["results"][0]

    # 2) UIPI aborts immediately without retrying.
    uipi_tries = {"n": 0}

    def _uipi_focus(action: str, hwnd: int | None = None, title: str = "", process: str = "") -> dict[str, Any]:
        uipi_tries["n"] += 1
        return {"ok": False, "uipi_blocked": True, "error": "Elevated"}

    monkeypatch.setattr(seq_mod, "window_op", _uipi_focus)
    res_uipi = json.loads(
        execute_action_sequence(
            app, [ActionStep(op="focus", title="Admin", timeout_sec=2.0)], default_delay_ms=0
        ).content[0].text
    )
    assert res_uipi["ok"] is False
    assert res_uipi["stop_reason"] == "elevated_window_uipi"
    assert uipi_tries["n"] == 1

    # 3) Interruptible during polling wait (guidance arrives).
    def _never_focus(action: str, hwnd: int | None = None, title: str = "", process: str = "") -> dict[str, Any]:
        return {"ok": False, "error": "Not yet"}

    monkeypatch.setattr(seq_mod, "window_op", _never_focus)

    def _interrupt_wait(_sec: float) -> dict[str, Any]:
        return {"status": "interrupted_by_guidance", "pending_guidance": [{"path": "clip.mp3"}]}

    monkeypatch.setattr(app.state, "interruptible_wait", _interrupt_wait)
    res_int = json.loads(
        execute_action_sequence(
            app, [ActionStep(op="focus", title="Slow", timeout_sec=2.0)], default_delay_ms=0
        ).content[0].text
    )
    assert res_int["ok"] is False
    assert res_int["blocked"] is True
    assert res_int["stop_reason"] == "user_interrupted_with_guidance"

    # 4) Respects overall sequence timeout -> sequence_timeout.
    monkeypatch.setattr(
        app.state,
        "interruptible_wait",
        lambda sec: (time_mod.sleep(min(sec, 0.05)), {"status": "completed", "elapsed_sec": sec})[1],
    )
    res_to = json.loads(
        execute_action_sequence(
            app,
            [ActionStep(op="focus", title="Never", timeout_sec=5.0)],
            timeout_sec=0.15,
            default_delay_ms=0,
        ).content[0].text
    )
    assert res_to["ok"] is False
    assert res_to["stop_reason"] == "sequence_timeout"

    # 5) Single-shot when timeout_sec is omitted (no retries, no attempts field).
    single_tries = {"n": 0}

    def _fail_once(action: str, hwnd: int | None = None, title: str = "", process: str = "") -> dict[str, Any]:
        single_tries["n"] += 1
        return {"ok": False, "error": "Window not found"}

    monkeypatch.setattr(seq_mod, "window_op", _fail_once)
    res_single = json.loads(
        execute_action_sequence(app, [ActionStep(op="focus", title="Missing")], default_delay_ms=0).content[0].text
    )
    assert res_single["ok"] is False
    assert res_single["stop_reason"] == "step_error"
    assert single_tries["n"] == 1
    assert "attempts" not in res_single["results"][0]


def test_window_state_ops_targets_fallback_and_guide_only(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)

    # Explicit selector, fallback to active_hwnd from focus, and fallback to foreground hwnd.
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 9090)
    res = json.loads(
        execute_action_sequence(
            app,
            [
                ActionStep(op="maximize", process="notepad.exe"),
                ActionStep(op="focus", title="Firefox"),
                ActionStep(op="minimize"),
                ActionStep(op="restore", hwnd=5555),
            ],
            default_delay_ms=0,
        ).content[0].text
    )
    assert res["ok"] is True
    assert calls == [
        ("focus", ("maximize", None, "", "notepad.exe")),
        ("focus", ("focus", None, "Firefox", "")),
        ("focus", ("minimize", 4242, "", "")),
        ("focus", ("restore", 5555, "", "")),
    ]

    # Fallback to get_foreground_hwnd when no selector and no prior focus.
    calls.clear()
    res_fg = json.loads(
        execute_action_sequence(app, [ActionStep(op="maximize")], default_delay_ms=0).content[0].text
    )
    assert res_fg["ok"] is True
    assert calls == [("focus", ("maximize", 9090, "", ""))]

    # Error when no selector, no active_hwnd, and foreground is 0.
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 0)
    res_none = json.loads(
        execute_action_sequence(app, [ActionStep(op="restore")], default_delay_ms=0).content[0].text
    )
    assert res_none["ok"] is False
    assert res_none["stop_reason"] == "step_error"

    # Guide-only mode blocks maximize/minimize/restore (mutating).
    app.state.set_guide_only(True)
    for op_name in ("maximize", "minimize", "restore"):
        blocked = json.loads(
            execute_action_sequence(
                app, [ActionStep(op=op_name, title="Notes")], default_delay_ms=0  # type: ignore[arg-type]
            ).content[0].text
        )
        assert blocked["blocked"] is True and blocked["reason"] == "guide_only_mode"


def test_clipboard_get_op_validation_guide_only_pause_and_guidance(tmp_path: Path, monkeypatch: Any) -> None:
    app = _make_app(tmp_path)
    calls: list[tuple[str, Any]] = []
    _patch_io(monkeypatch, calls)
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 1001)
    monkeypatch.setattr(
        seq_mod,
        "get_clipboard_text",
        lambda max_chars=20000: (
            calls.append(("clipboard_get", max_chars)),
            {"ok": True, "has_text": True, "text": "copied value"[:max_chars], "length": 12, "truncated": max_chars < 12},
        )[1],
    )

    assert validate_steps([ActionStep(op="clipboard_get", max_chars=0)]) is not None

    # Works in sequence after hotkey("ctrl+c").
    res = json.loads(
        execute_action_sequence(
            app,
            [ActionStep(op="hotkey", keys="ctrl+c"), ActionStep(op="clipboard_get", max_chars=6)],
            default_delay_ms=0,
        ).content[0].text
    )
    assert res["ok"] is True
    assert res["results"][1]["text"] == "copied"
    assert ("clipboard_get", 6) in calls

    # Allowed in guide_only mode (non-mutating).
    calls.clear()
    app.state.set_guide_only(True)
    go_res = json.loads(
        execute_action_sequence(app, [ActionStep(op="clipboard_get")], default_delay_ms=0).content[0].text
    )
    assert go_res["ok"] is True
    assert go_res["results"][0]["text"] == "copied value"
    app.state.set_guide_only(False)

    # Blocked when paused (F10).
    calls.clear()
    app.state.set_paused(True)
    paused_res = json.loads(
        execute_action_sequence(app, [ActionStep(op="clipboard_get")], default_delay_ms=0).content[0].text
    )
    assert paused_res["blocked"] is True and paused_res["reason"] == "paused_by_user_f10"
    assert calls == []
    app.state.set_paused(False)

    # Blocked when unread guidance is pending.
    clip_path = tmp_path / "recordings" / "g.mp3"
    clip_path.write_bytes(b"mp3")
    app.state.begin_recording("audio")
    app.state.finish_recording(
        GuidanceClip(
            id="g1",
            kind="audio",
            path=str(clip_path),
            duration_sec=1.0,
            created_at=utc_now_iso(),
        )
    )
    g_res = json.loads(
        execute_action_sequence(app, [ActionStep(op="clipboard_get")], default_delay_ms=0).content[0].text
    )
    assert g_res["blocked"] is True
    assert g_res["reason"] == "pending_guidance_must_be_read_first"
    assert calls == []
