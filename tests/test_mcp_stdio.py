"""End-to-end MCP stdio client test verifying all 22 tools, read-only status, guide-only mode, OCR, and safety guards."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@pytest.mark.asyncio
async def test_mcp_stdio_handshake_and_all_tools(tmp_path: Path) -> None:
    rec_dir = tmp_path / "recordings"
    rec_dir.mkdir(parents=True, exist_ok=True)
    old_mp3 = rec_dir / "old.mp3"
    old_mp4 = rec_dir / "old.mp4"
    stale_tmp = rec_dir / "_tmp_stale.wav"
    for f in (old_mp3, old_mp4, stale_tmp):
        f.write_bytes(b"stale")

    env = dict(os.environ)
    env["WIN_COMPUTER_USE_DISABLE_HOTKEYS"] = "1"
    env["WIN_COMPUTER_USE_DISABLE_BORDER"] = "1"
    env["WIN_COMPUTER_USE_BEEPS"] = "0"
    env["WIN_COMPUTER_USE_CLICK_FEEDBACK"] = "0"
    env["WIN_COMPUTER_USE_RECORDINGS_DIR"] = str(rec_dir)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "win_computer_use_mcp"],
        env=env,
    )

    async with (
        stdio_client(server_params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        init_res = await session.initialize()
        assert init_res.instructions
        assert "action_sequence" in init_res.instructions
        listed = await session.list_tools()
        names = {t.name for t in listed.tools}
        expected = {
            "screenshot",
            "ocr_screen",
            "mouse_action",
            "keyboard_action",
            "window_action",
            "clipboard_action",
            "open_target",
            "inspect_ui",
            "wait_for_change",
            "action_sequence",
            "start_session",
            "stop_session",
            "set_guide_only",
            "wait",
            "wait_for_guidance",
            "ack_guidance",
            "set_status",
            "set_tasks",
            "get_status",
            "speak",
            "highlight",
            "set_paused",
        }
        assert expected == names

        by_name = {t.name: t for t in listed.tools}
        for tool in listed.tools:
            assert tool.annotations is not None
        for ro_name in ("get_status", "screenshot", "ocr_screen", "inspect_ui", "wait_for_change", "wait"):
            assert by_name[ro_name].annotations.read_only_hint is True
        for mut_name in ("mouse_action", "keyboard_action", "window_action", "clipboard_action", "open_target", "action_sequence"):
            assert by_name[mut_name].annotations.read_only_hint is False
            assert by_name[mut_name].annotations.destructive_hint is True
        mouse_props = by_name["mouse_action"].input_schema["properties"]
        for field_name in ("points", "curve", "radius", "grid"):
            assert "description" in mouse_props[field_name] or field_name == "grid"
        assert "grid" in by_name["keyboard_action"].input_schema["properties"]
        assert "grid" in by_name["window_action"].input_schema["properties"]
        seq_props = by_name["action_sequence"].input_schema["properties"]
        assert "timeout_sec" in seq_props
        assert "description" in seq_props["steps"]
        step_op_enum = set(
            by_name["action_sequence"].input_schema["$defs"]["ActionStep"]["properties"]["op"]["enum"]
        )
        for new_op in ("open", "maximize", "minimize", "restore", "clipboard_get"):
            assert new_op in step_op_enum

        status_res = await session.call_tool("get_status", {})
        assert not status_res.is_error
        status_data = json.loads(status_res.content[0].text)
        assert status_data["ok"] is True
        assert status_data["session_active"] is False
        assert status_data["guide_only"] is False
        assert status_data["session_working_idle_timeout_sec"] == 1800.0
        assert status_data["auto_delete_grace_sec"] == 10.0
        assert status_data["visual_status"]["mode"] == "inactive"
        assert status_data["subtitles_enabled"] is True
        assert status_data["tts_muted"] is False
        assert status_data["tts_history_visible"] is False
        assert status_data["border_overlay"]["exclude_from_capture"] is False
        assert status_data["overlay_exclude_capture"] is False
        assert "active_backend" in status_data["tts"]
        assert "muted" in status_data["tts"]
        assert "model_ready" in status_data["tts"]
        assert status_data["auto_delete_after_read"] is True
        assert "F7" in status_data["hotkeys"]["bindings"]
        assert "F8" in status_data["hotkeys"]["bindings"]
        assert "SHIFT+F8" in status_data["hotkeys"]["bindings"]
        assert "SHIFT+F9" in status_data["hotkeys"]["bindings"]
        assert "CTRL+SHIFT+F9" not in status_data["hotkeys"]["bindings"]
        assert "SHIFT+F10" in status_data["hotkeys"]["bindings"]
        assert "CTRL+SHIFT+F10" in status_data["hotkeys"]["bindings"]
        assert status_data["hotkeys"]["recording_mode"] == "toggle"
        assert not old_mp3.exists() and not old_mp4.exists() and not stale_tmp.exists()

        # start_session with guide_only blocks mutating tools while allowing read/point tools
        start_res = await session.call_tool("start_session", {"guide_only": True})
        start_data = json.loads(start_res.content[0].text)
        assert start_data["session_active"] is True
        assert start_data["guide_only"] is True
        assert start_data["visual_status"]["guide_only"] is True

        blocked_click = await session.call_tool("mouse_action", {"action": "click", "x": 100, "y": 100})
        blocked_click_data = json.loads(blocked_click.content[0].text)
        assert blocked_click_data["blocked"] is True
        assert blocked_click_data["reason"] == "guide_only_mode"

        seq_go = await session.call_tool(
            "action_sequence",
            {
                "steps": [
                    {"op": "wait", "seconds": 0.05},
                    {"op": "click", "x": 100, "y": 100},
                ],
                "default_delay_ms": 0,
            },
        )
        seq_go_data = json.loads(seq_go.content[0].text)
        assert seq_go_data["blocked"] is True
        assert seq_go_data["reason"] == "guide_only_mode"
        assert seq_go_data["completed_count"] == 1
        assert seq_go_data["stopped_at"] == 1

        go_off = await session.call_tool("set_guide_only", {"enabled": False})
        assert json.loads(go_off.content[0].text)["guide_only"] is False

        ack_res = await session.call_tool("ack_guidance", {})
        assert not ack_res.is_error
        assert json.loads(ack_res.content[0].text)["ok"] is True

        ws_res = await session.call_tool("set_status", {"status": "working", "detail": "test"})
        assert json.loads(ws_res.content[0].text)["visual_status"]["mode"] == "working"

        tasks_res = await session.call_tool(
            "set_tasks",
            {
                "steps": [
                    {"title": "Pause song", "status": "done"},
                    {
                        "title": "Play theme",
                        "status": "in_progress",
                        "subtasks": [
                            {"title": "Focus player", "status": "done"},
                            {"title": "Search track", "status": "in_progress"},
                        ],
                    },
                ]
            },
        )
        tasks_data = json.loads(tasks_res.content[0].text)
        assert tasks_data["ok"] is True
        assert len(tasks_data["tasks"]) == 2
        assert tasks_data["tasks"][1]["subtasks"][1]["title"] == "Search track"
        assert tasks_data["visual_status"]["tasks"] == tasks_data["tasks"]

        edited_res = await session.call_tool(
            "set_tasks",
            {
                "steps": [
                    {"title": "Pause song", "status": "done"},
                    {
                        "title": "Play theme",
                        "status": "in_progress",
                        "subtasks": [
                            {"title": "Focus player", "status": "done"},
                            {"title": "Dismiss popup", "status": "done"},
                            {"title": "Search track", "status": "skipped"},
                            {"title": "Pick local MP3", "status": "in_progress"},
                        ],
                    },
                ]
            },
        )
        edited_data = json.loads(edited_res.content[0].text)
        assert len(edited_data["tasks"][1]["subtasks"]) == 4
        assert edited_data["tasks"][1]["subtasks"][2]["status"] == "skipped"

        status_with_tasks = json.loads((await session.call_tool("get_status", {})).content[0].text)
        assert status_with_tasks["visual_status"]["tasks"] == edited_data["tasks"]

        done_res = await session.call_tool(
            "set_tasks",
            {
                "steps": [
                    {"title": "Pause song", "status": "done"},
                    {"title": "Play theme", "status": "done"},
                ]
            },
        )
        assert all(t["status"] == "done" for t in json.loads(done_res.content[0].text)["tasks"])

        clr_res = await session.call_tool("set_tasks", {"clear": True})
        clr_data = json.loads(clr_res.content[0].text)
        assert clr_data["ok"] is True
        assert clr_data["tasks"] == []
        assert clr_data["visual_status"]["tasks"] == []

        rs_res = await session.call_tool("set_status", {"status": "ready"})
        assert json.loads(rs_res.content[0].text)["visual_status"]["mode"] == "ready"
        off_res = await session.call_tool("set_status", {"status": "off"})
        assert json.loads(off_res.content[0].text)["session_active"] is False

        await session.call_tool("start_session", {})
        stray_mp4 = rec_dir / "stray.mp4"
        stray_mp4.write_bytes(b"orphan")
        stop_res = await session.call_tool("stop_session", {})
        assert json.loads(stop_res.content[0].text)["session_active"] is False
        assert not stray_mp4.exists()

        await session.call_tool("start_session", {})
        wfg_res = await session.call_tool("wait_for_guidance", {"timeout_sec": 1.0})
        wfg_data = json.loads(wfg_res.content[0].text)
        assert wfg_data["status"] == "timeout"
        assert wfg_data["auto_stopped"] is True
        assert wfg_data["session_active"] is False
        post_wfg = json.loads((await session.call_tool("get_status", {})).content[0].text)
        assert post_wfg["session_active"] is False
        assert post_wfg["visual_status"]["mode"] == "inactive"

        shot_res = await session.call_tool(
            "screenshot", {"monitor": "primary", "max_width": 640, "grid": True}
        )
        assert not shot_res.is_error
        assert "image" in [c.type for c in shot_res.content]
        assert json.loads(shot_res.content[1].text)["grid"] is True

        zoom_res = await session.call_tool(
            "screenshot", {"monitor": "primary", "region": [200, 200, 300, 300]}
        )
        assert not zoom_res.is_error
        zoom_meta = json.loads(zoom_res.content[1].text)
        assert zoom_meta["region_normalized"] == [200.0, 200.0, 300.0, 300.0]

        ocr_res = await session.call_tool(
            "ocr_screen", {"monitor": "primary", "region": [0, 0, 200, 100]}
        )
        assert not ocr_res.is_error
        assert json.loads(ocr_res.content[0].text)["ok"] is True

        wfc_res = await session.call_tool(
            "wait_for_change", {"timeout_sec": 0.25, "monitor": "primary"}
        )
        assert not wfc_res.is_error
        assert json.loads(wfc_res.content[0].text)["ok"] is True

        hl_res = await session.call_tool(
            "highlight", {"box": [100, 100, 120, 60], "label": "Test", "duration_ms": 2000}
        )
        assert json.loads(hl_res.content[0].text)["ok"] is True
        hl_clear = await session.call_tool("highlight", {"clear": True})
        assert json.loads(hl_clear.content[0].text)["ok"] is True

        clip_res = await session.call_tool("clipboard_action", {"action": "get", "max_chars": 200})
        assert not clip_res.is_error
        assert json.loads(clip_res.content[0].text)["ok"] is True

        wait_res = await session.call_tool("wait", {"seconds": 0.1})
        assert not wait_res.is_error
        assert json.loads(wait_res.content[0].text)["status"] == "completed"

        seq_ok = await session.call_tool(
            "action_sequence",
            {"steps": [{"op": "wait", "seconds": 0.05}], "default_delay_ms": 0},
        )
        assert not seq_ok.is_error
        seq_ok_data = json.loads(seq_ok.content[0].text)
        assert seq_ok_data["ok"] is True
        assert seq_ok_data["completed_count"] == 1

        seq_empty = await session.call_tool("action_sequence", {"steps": []})
        assert not seq_empty.is_error
        assert json.loads(seq_empty.content[0].text)["ok"] is False

        pause_res = await session.call_tool("set_paused", {"paused": True})
        assert json.loads(pause_res.content[0].text)["paused"] is True
        for tool, args in [
            ("keyboard_action", {"action": "press", "keys": "a"}),
            ("clipboard_action", {"action": "get"}),
            ("clipboard_action", {"action": "set", "text": "blocked"}),
            ("open_target", {"target": "notepad.exe"}),
            ("action_sequence", {"steps": [{"op": "press", "keys": "a"}]}),
        ]:
            blocked = await session.call_tool(tool, args)
            data = json.loads(blocked.content[0].text)
            assert data["blocked"] is True
            assert data["reason"] == "paused_by_user_f10"
        await session.call_tool("set_paused", {"paused": False})
