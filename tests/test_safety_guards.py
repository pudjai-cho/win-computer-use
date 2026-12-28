"""Focused tests for Win32 safety safeguards: injected keys, UIPI, focus verification, clipboard bounds, LIFO release, and sequence timeouts."""

from __future__ import annotations

import ctypes
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver import MCPServer

from win_computer_use_mcp.app import AppContext
from win_computer_use_mcp.config import ComputerUseConfig
from win_computer_use_mcp.media import hotkeys as hk_mod
from win_computer_use_mcp.media.hotkeys import (
    LLKHF_INJECTED,
    LLKHF_LOWER_IL_INJECTED,
    WM_KEYDOWN,
    WM_KEYUP,
    HotkeyManager,
)
from win_computer_use_mcp.state import SessionState
from win_computer_use_mcp.tools import _mouse_exec as mouse_exec_mod
from win_computer_use_mcp.tools import input as input_mod
from win_computer_use_mcp.tools import sequence as seq_mod
from win_computer_use_mcp.tools.sequence import ActionStep, execute_action_sequence, validate_steps
from win_computer_use_mcp.win32 import clipboard as clip_mod
from win_computer_use_mcp.win32 import input_state as input_state_mod
from win_computer_use_mcp.win32 import keyboard as kb_mod
from win_computer_use_mcp.win32 import mouse as mouse_mod
from win_computer_use_mcp.win32 import send_input as send_input_mod
from win_computer_use_mcp.win32 import windows as win_mod
from win_computer_use_mcp.win32.send_input import (
    KEYEVENTF_EXTENDEDKEY,
    KEYEVENTF_KEYUP,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_RIGHTUP,
    SendInputError,
)


class _StubObj:
    is_running = False
    startup_error = None

    def start(self) -> bool:
        return True

    def stop(self) -> None:
        pass

    def abort(self) -> None:
        pass

    def active_paths(self) -> list[str]:
        return []

    def close(self) -> None:
        pass


class _FakeCtx:
    def __init__(self, app: AppContext) -> None:
        self.request_context = type("RC", (), {"lifespan_context": app})()


def _make_app(tmp_path: Path) -> AppContext:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    cfg = ComputerUseConfig(
        recordings_dir=rec_dir,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        click_feedback=False,
        beeps_enabled=False,
        session_idle_timeout_sec=0.0,
    )
    stub = _StubObj()
    return AppContext(
        config=cfg,
        state=SessionState(),
        recorder=stub,  # type: ignore[arg-type]
        hotkeys=stub,  # type: ignore[arg-type]
        tts=stub,  # type: ignore[arg-type]
        uia=stub,  # type: ignore[arg-type]
    )


def _register_input_tools(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    mcp = MCPServer("test-safety-input")
    tools: dict[str, Any] = {}
    orig_tool = mcp.tool

    def _capture(*args: Any, **kwargs: Any) -> Any:
        dec = orig_tool(*args, **kwargs)

        def _wrap(fn: Any) -> Any:
            tools[fn.__name__] = fn
            return dec(fn)

        return _wrap

    monkeypatch.setattr(mcp, "tool", _capture)
    input_mod.register_input_tools(mcp)
    return tools


def test_hotkeys_ignore_injected_keys_and_release_held_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    released: list[str] = []
    monkeypatch.setattr(hk_mod, "release_all_held_inputs", lambda: (released.append("rel"), 1)[1])

    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    cfg = ComputerUseConfig(
        recordings_dir=rec_dir,
        ffmpeg_path="ffmpeg",
        disable_hotkeys=True,
        border_enabled=False,
        beeps_enabled=False,
    )
    state = SessionState()
    state.activate_session()
    mgr = HotkeyManager(recorder=MagicMock(), state=state, config=cfg)

    # Injected F8 / F10 (both flags) are ignored and never queued or swallowed.
    for flag in (LLKHF_INJECTED, LLKHF_LOWER_IL_INJECTED, LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
        assert mgr._handle_hook_key(WM_KEYDOWN, 0x77, flag, frozenset) is False
        assert mgr._handle_hook_key(WM_KEYDOWN, 0x79, flag, lambda: frozenset({"shift"})) is False
    assert mgr._cmd_queue.empty()
    assert mgr._active_down == {}

    # Physical F8 down is intercepted; injected F8 up does NOT clear _active_down.
    assert mgr._handle_hook_key(WM_KEYDOWN, 0x77, 0, frozenset) is True
    assert mgr._cmd_queue.get_nowait() == ("toggle", "audio")
    assert mgr._handle_hook_key(WM_KEYUP, 0x77, LLKHF_INJECTED, frozenset) is False
    assert 0x77 in mgr._active_down
    assert mgr._handle_hook_key(WM_KEYUP, 0x77, 0, frozenset) is True
    assert 0x77 not in mgr._active_down

    # Pause (entering paused) releases held inputs; unpausing does not.
    mgr._handle_command("down", "pause")
    assert state.paused is True
    assert released == ["rel"]
    mgr._handle_command("down", "pause")
    assert state.paused is False
    assert released == ["rel"]

    # Stop and Exit both trigger emergency release.
    mgr._handle_command("down", "stop")
    assert released == ["rel", "rel"]
    mgr._handle_command("down", "exit")
    assert released == ["rel", "rel", "rel"]


def test_send_inputs_raises_send_input_error(monkeypatch: pytest.MonkeyPatch) -> None:
    assert send_input_mod.send_inputs([]) == 0

    class _FakeUser32:
        def __init__(self, sent: int, err: int) -> None:
            self._sent = sent
            self._err = err

        def SendInput(self, _n: int, _arr: Any, _cb: int) -> int:
            ctypes.set_last_error(self._err)
            return self._sent

    monkeypatch.setattr(send_input_mod, "_get_user32", lambda: _FakeUser32(0, 5))
    with pytest.raises(SendInputError) as exc_uipi:
        send_input_mod.send_inputs([send_input_mod.make_mouse_input(MOUSEEVENTF_LEFTUP)])
    assert exc_uipi.value.uipi_blocked is True
    assert exc_uipi.value.winerror == 5

    monkeypatch.setattr(send_input_mod, "_get_user32", lambda: _FakeUser32(1, 0))
    with pytest.raises(SendInputError) as exc_partial:
        send_input_mod.send_inputs(
            [
                send_input_mod.make_mouse_input(MOUSEEVENTF_LEFTDOWN),
                send_input_mod.make_mouse_input(MOUSEEVENTF_LEFTUP),
            ]
        )
    assert exc_partial.value.uipi_blocked is False
    assert exc_partial.value.sent == 1
    assert exc_partial.value.requested == 2


def test_input_state_atomic_lifo_release_and_no_double_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    input_state_mod.clear_held_inputs()
    try:
        # Empty tracker does zero SendInput calls.
        called = False

        def _never(_evs: list[Any]) -> None:
            nonlocal called
            called = True

        assert input_state_mod.release_all_held_inputs(send_fn=_never) == 0
        assert called is False

        # Mouse UPs first (reversed), then key UPs in reversed LIFO order.
        input_state_mod.track_key_down(0x11, False)  # Ctrl
        input_state_mod.track_key_down(0x5B, True)  # LWin (extended)
        input_state_mod.track_mouse_down(MOUSEEVENTF_LEFTUP)
        input_state_mod.track_mouse_down(MOUSEEVENTF_RIGHTUP)

        batches: list[list[Any]] = []
        count = input_state_mod.release_all_held_inputs(send_fn=batches.append)
        assert count == 4
        assert len(batches) == 1
        evs = batches[0]
        assert evs[0].u.mi.dwFlags == MOUSEEVENTF_RIGHTUP
        assert evs[1].u.mi.dwFlags == MOUSEEVENTF_LEFTUP
        assert evs[2].u.ki.wVk == 0x5B
        assert evs[2].u.ki.dwFlags == (KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP)
        assert evs[3].u.ki.wVk == 0x11
        assert evs[3].u.ki.dwFlags == KEYEVENTF_KEYUP
        assert input_state_mod.held_inputs_snapshot() == ([], [])

        # Emergency release during hold_modifiers prevents duplicate key-UP in finally.
        kb_events: list[tuple[int, int]] = []
        monkeypatch.setattr(
            kb_mod,
            "send_inputs",
            lambda inps: kb_events.extend((i.u.ki.wVk, i.u.ki.dwFlags) for i in inps),
        )
        monkeypatch.setattr(kb_mod.time, "sleep", lambda _s: None)
        emergency_batches: list[list[Any]] = []
        with kb_mod.hold_modifiers(["ctrl", "shift"]):
            input_state_mod.release_all_held_inputs(send_fn=emergency_batches.append)
        assert len(emergency_batches) == 1
        assert [e.u.ki.wVk for e in emergency_batches[0]] == [0x10, 0x11]
        # No KEYEVENTF_KEYUP emitted from normal finally block after emergency release.
        assert all(not (flags & KEYEVENTF_KEYUP) for _vk, flags in kb_events)

        # Emergency release during mouse_drag prevents duplicate LEFTUP in finally.
        mouse_events: list[int] = []
        monkeypatch.setattr(mouse_mod, "mouse_move", lambda _x, _y: None)
        monkeypatch.setattr(
            mouse_mod,
            "send_inputs",
            lambda inps: mouse_events.extend(i.u.mi.dwFlags for i in inps),
        )
        monkeypatch.setattr(mouse_mod.time, "sleep", lambda _s: None)
        emergency_batches.clear()

        def _stop_and_release() -> bool:
            input_state_mod.release_all_held_inputs(send_fn=emergency_batches.append)
            return True

        mouse_mod.mouse_drag(0, 0, 100, 100, should_stop=_stop_and_release)
        assert len(emergency_batches) == 1
        assert emergency_batches[0][0].u.mi.dwFlags == MOUSEEVENTF_LEFTUP
        assert mouse_events == [MOUSEEVENTF_LEFTDOWN]
    finally:
        input_state_mod.clear_held_inputs()


def test_elevation_detection_and_truthful_focus_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # list_windows exposes boolean is_elevated metadata.
    wins = win_mod.list_windows()
    assert isinstance(wins, list)
    for w in wins:
        assert isinstance(w["is_elevated"], bool)

    # Medium-IL + ERROR_ACCESS_DENIED on OpenProcessToken => treated as elevated.
    class _FakeK32:
        def OpenProcess(self, _acc: int, _inh: bool, _pid: int) -> int:
            return 123

        def CloseHandle(self, _h: Any) -> bool:
            return True

    class _FakeA32AccessDenied:
        def OpenProcessToken(self, _h: Any, _acc: int, _out: Any) -> bool:
            ctypes.set_last_error(5)
            return False

    monkeypatch.setattr(win_mod, "_get_kernel32", lambda: _FakeK32())
    monkeypatch.setattr(win_mod, "_get_advapi32", lambda: _FakeA32AccessDenied())
    monkeypatch.setattr(win_mod, "is_current_process_elevated", lambda: False)
    assert win_mod.is_process_elevated(999999) is True

    # Self-elevated => UIPI is NOT blocked even for elevated target windows.
    monkeypatch.setattr(win_mod, "is_current_process_elevated", lambda: True)
    monkeypatch.setattr(win_mod, "is_window_elevated", lambda _hwnd: True)
    assert win_mod.is_window_uipi_blocked(1234) is False

    # focus_window truthful verification: owned popup counts, stuck focus fails, UIPI flagged.
    class _FakeFocusUser32:
        def __init__(self, fg: int, *, root_owner: int = 0, owner: int = 0) -> None:
            self._fg = fg
            self._root_owner = root_owner
            self._owner = owner

        def IsIconic(self, _h: Any) -> bool:
            return False

        def ShowWindow(self, _h: Any, _cmd: int) -> bool:
            return True

        def GetForegroundWindow(self) -> int:
            return self._fg

        def SetForegroundWindow(self, _h: Any) -> bool:
            return True

        def GetAncestor(self, _h: Any, _flags: int) -> int:
            return self._root_owner

        def GetWindow(self, _h: Any, _cmd: int) -> int:
            return self._owner

    monkeypatch.setattr(
        win_mod,
        "_find_window",
        lambda **_kw: {"hwnd": 100, "title": "TargetApp", "process_name": "target.exe"},
    )
    monkeypatch.setattr(win_mod, "get_window_title", lambda hwnd: f"win-{hwnd}")
    monkeypatch.setattr(win_mod, "is_window_elevated", lambda _hwnd: False)
    monkeypatch.setattr(win_mod, "is_window_uipi_blocked", lambda _hwnd: False)

    # Owned popup in foreground succeeds.
    monkeypatch.setattr(win_mod, "_get_user32", lambda: _FakeFocusUser32(200, root_owner=100))
    ok_res = win_mod.focus_window(hwnd=100, verify_timeout_ms=20)
    assert ok_res["ok"] is True
    assert ok_res["window"]["is_foreground"] is True

    # Foreground stuck on unrelated window => ok=False, focus_failed.
    monkeypatch.setattr(win_mod, "_get_user32", lambda: _FakeFocusUser32(999))
    fail_res = win_mod.focus_window(hwnd=100, verify_timeout_ms=20)
    assert fail_res["ok"] is False
    assert fail_res["reason"] == "focus_failed"
    assert fail_res["foreground_hwnd"] == 999
    assert fail_res["window"]["is_foreground"] is False

    # Elevated target blocked by UIPI => elevated_window_uipi.
    monkeypatch.setattr(win_mod, "is_window_elevated", lambda _hwnd: True)
    monkeypatch.setattr(win_mod, "is_window_uipi_blocked", lambda _hwnd: True)
    uipi_res = win_mod.focus_window(hwnd=100, verify_timeout_ms=20)
    assert uipi_res["ok"] is False
    assert uipi_res["reason"] == "elevated_window_uipi"
    assert uipi_res["uipi_blocked"] is True


def test_clipboard_validation_and_bounded_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    # Reject embedded NUL and unpaired UTF-16 surrogates cleanly.
    nul_res = clip_mod.set_clipboard_text("abc\x00def")
    assert nul_res["ok"] is False
    surr_res = clip_mod.set_clipboard_text("bad\ud800text")
    assert surr_res["ok"] is False

    # EmptyClipboard failure returns ok=False.
    class _FailEmptyUser32:
        def OpenClipboard(self, _h: Any) -> bool:
            return True

        def EmptyClipboard(self) -> bool:
            ctypes.set_last_error(5)
            return False

        def CloseClipboard(self) -> bool:
            return True

    monkeypatch.setattr(clip_mod, "_get_user32", lambda: _FailEmptyUser32())
    empty_res = clip_mod.set_clipboard_text("hello")
    assert empty_res["ok"] is False
    assert "EmptyClipboard" in empty_res["error"]

    # Bounded read respects GlobalSize on non-NUL-terminated buffer and trims split surrogate.
    payload_bytes = ("A" * 10 + "😀").encode("utf-16-le")  # NO NUL terminator
    buf = ctypes.create_string_buffer(payload_bytes, len(payload_bytes))

    class _FakeReadUser32:
        def OpenClipboard(self, _h: Any) -> bool:
            return True

        def IsClipboardFormatAvailable(self, _fmt: int) -> bool:
            return True

        def GetClipboardData(self, _fmt: int) -> int:
            return 1

        def CloseClipboard(self) -> bool:
            return True

    class _FakeReadKernel32:
        def GlobalSize(self, _h: Any) -> int:
            return len(payload_bytes)

        def GlobalLock(self, _h: Any) -> int:
            return ctypes.addressof(buf)

        def GlobalUnlock(self, _h: Any) -> bool:
            return True

    monkeypatch.setattr(clip_mod, "_get_user32", lambda: _FakeReadUser32())
    monkeypatch.setattr(clip_mod, "_get_kernel32", lambda: _FakeReadKernel32())
    full_res = clip_mod.get_clipboard_text(max_chars=100)
    assert full_res["ok"] is True
    assert full_res["has_text"] is True
    assert full_res["text"] == "A" * 10 + "😀"
    assert full_res["truncated"] is False

    trunc_res = clip_mod.get_clipboard_text(max_chars=5)
    assert trunc_res["ok"] is True
    assert trunc_res["text"] == "A" * 5
    assert trunc_res["truncated"] is True

    # Trims split high surrogate when bounded read ends inside an emoji.
    # 5 ASCII chars + 1 emoji = 7 code units; limit=3 => read_units = 8 >= 7 (fits).
    # Build 20 ASCII + emoji placed at unit boundary 5: read_units for max_chars=2 is (2+1)*2=6 units.
    edge_bytes = ("A" * 5 + "😀" + "B" * 4).encode("utf-16-le")
    edge_buf = ctypes.create_string_buffer(edge_bytes, len(edge_bytes))

    class _FakeEdgeKernel32(_FakeReadKernel32):
        def GlobalSize(self, _h: Any) -> int:
            return len(edge_bytes)

        def GlobalLock(self, _h: Any) -> int:
            return ctypes.addressof(edge_buf)

    monkeypatch.setattr(clip_mod, "_get_kernel32", lambda: _FakeEdgeKernel32())
    edge_res = clip_mod.get_clipboard_text(max_chars=2)
    assert edge_res["ok"] is True
    assert edge_res["text"] == "AA"
    assert edge_res["truncated"] is True
    assert "\ufffd" not in edge_res["text"]


def test_input_tools_read_guards_and_uipi_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _make_app(tmp_path)
    tools = _register_input_tools(monkeypatch)
    monkeypatch.setattr(input_mod, "get_clipboard_text", lambda max_chars=20000: {"ok": True, "text": "secret"})
    monkeypatch.setattr(input_mod, "window_op", lambda **_kw: {"ok": True, "windows": []})

    # Guide-only allows both clipboard_action("get") and window_action("list").
    app.state.activate_session(guide_only=True)
    assert json.loads(tools["clipboard_action"](_FakeCtx(app), action="get"))["ok"] is True
    assert json.loads(tools["window_action"](_FakeCtx(app), action="list").content[0].text)["ok"] is True

    # Pause blocks clipboard_action("get") but allows window_action("list").
    app.state.set_guide_only(False)
    app.state.set_paused(True)
    clip_paused = json.loads(tools["clipboard_action"](_FakeCtx(app), action="get"))
    assert clip_paused["blocked"] is True
    assert clip_paused["reason"] == "paused_by_user_f10"
    assert json.loads(tools["window_action"](_FakeCtx(app), action="list").content[0].text)["ok"] is True

    # Cancel blocks both.
    app.state.set_paused(False)
    app.state.cancel_current_task()
    assert json.loads(tools["clipboard_action"](_FakeCtx(app), action="get"))["cancelled"] is True
    assert json.loads(tools["window_action"](_FakeCtx(app), action="list").content[0].text)["cancelled"] is True

    # Elevated foreground blocks keyboard_action & clipboard_action("paste").
    app.state.clear_cancel()
    monkeypatch.setattr(input_mod, "get_foreground_hwnd", lambda: 555)
    monkeypatch.setattr(input_mod, "is_window_uipi_blocked", lambda h: h == 555)
    monkeypatch.setattr(input_mod, "get_window_title", lambda _h: "Admin CMD")
    monkeypatch.setattr(input_mod, "get_window_process_name", lambda _h: "cmd.exe")

    kb_res = json.loads(tools["keyboard_action"](_FakeCtx(app), action="type", text="hi").content[0].text)
    assert kb_res["ok"] is False
    assert kb_res["reason"] == "elevated_window_uipi"
    assert kb_res["uipi_blocked"] is True

    paste_res = json.loads(tools["clipboard_action"](_FakeCtx(app), action="paste", text="hi"))
    assert paste_res["ok"] is False
    assert paste_res["reason"] == "elevated_window_uipi"

    # mouse_action checks the TARGET POINT window, not the foreground window.
    clicked: list[str] = []
    monkeypatch.setattr(
        mouse_exec_mod,
        "_DEFAULT_MOUSE_OPS",
        mouse_exec_mod.MouseOps(
            resolve_monitor=lambda _m: {"index": 1, "left": 0, "top": 0, "width": 1000, "height": 1000},
            normalized_to_screen=lambda x, y, _mon: (int(x), int(y)),
            get_cursor_pos=lambda: (0, 0),
            mouse_move=lambda _x, _y: None,
            mouse_click=lambda *_a, **_k: clicked.append("click"),
            mouse_drag=lambda *_a, **_k: None,
            mouse_path=lambda *_a, **_k: {},
            mouse_scroll=lambda *_a, **_k: None,
            show_click_pulse=lambda *_a, **_k: True,
            check_point_uipi=lambda px, _py: (
                {"reason": "elevated_window_uipi", "uipi_blocked": True, "hwnd": 555, "error": "UIPI"}
                if px >= 500
                else None
            ),
        ),
    )
    ok_click = json.loads(tools["mouse_action"](_FakeCtx(app), action="click", x=100, y=100).content[0].text)
    assert ok_click["ok"] is True
    assert clicked == ["click"]

    blocked_click = json.loads(tools["mouse_action"](_FakeCtx(app), action="click", x=600, y=100).content[0].text)
    assert blocked_click["ok"] is False
    assert blocked_click["reason"] == "elevated_window_uipi"
    assert clicked == ["click"]


def test_action_sequence_overall_timeout_and_uipi_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _make_app(tmp_path)
    assert validate_steps([ActionStep(op="wait", seconds=-1.0)]) is not None
    assert validate_steps([ActionStep(op="wait", seconds=float("inf"))]) is not None

    # Overall timeout cuts short a long wait and skips subsequent steps.
    calls: list[str] = []
    monkeypatch.setattr(seq_mod, "keyboard_type", lambda t, should_stop=None: (calls.append(t), len(t))[1])
    monkeypatch.setattr(seq_mod, "is_window_uipi_blocked", lambda _h: False)

    res = execute_action_sequence(
        app,
        [ActionStep(op="wait", seconds=5.0), ActionStep(op="type", text="never")],
        timeout_sec=0.15,
        default_delay_ms=0,
    )
    data = json.loads(res.content[0].text)
    assert data["ok"] is False
    assert data["stop_reason"] == "sequence_timeout"
    assert data["stopped_at"] == 0
    assert data["elapsed_sec"] < 1.0
    assert calls == []

    # Elevated foreground aborts keyboard step in sequence with elevated_window_uipi.
    monkeypatch.setattr(seq_mod, "get_foreground_hwnd", lambda: 777)
    monkeypatch.setattr(seq_mod, "is_window_uipi_blocked", lambda h: h == 777)
    monkeypatch.setattr(seq_mod, "get_window_title", lambda _h: "Task Manager")
    monkeypatch.setattr(seq_mod, "get_window_process_name", lambda _h: "Taskmgr.exe")

    res_uipi = execute_action_sequence(
        app,
        [ActionStep(op="type", text="blocked")],
        default_delay_ms=0,
    )
    data_uipi = json.loads(res_uipi.content[0].text)
    assert data_uipi["ok"] is False
    assert data_uipi["stop_reason"] == "elevated_window_uipi"
    assert data_uipi["uipi_blocked"] is True
    assert calls == []
