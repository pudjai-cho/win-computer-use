"""End-to-end MCP stdio client test verifying all 13 tools and safety guards."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest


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
    env["SKYDIVE_DISABLE_HOTKEYS"] = "1"
    env["SKYDIVE_DISABLE_BORDER"] = "1"
    env["SKYDIVE_BEEPS"] = "0"
    env["SKYDIVE_RECORDINGS_DIR"] = str(rec_dir)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "skydive_mcp"],
        env=env,
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = {t.name for t in listed.tools}
            expected = {
                "screenshot",
                "mouse_action",
                "keyboard_action",
                "window_action",
                "clipboard_action",
                "open_target",
                "inspect_ui",
                "start_session",
                "stop_session",
                "wait",
                "wait_for_guidance",
                "ack_guidance",
                "set_status",
                "get_status",
                "speak",
                "highlight",
                "set_paused",
            }
            assert expected == names

            status_res = await session.call_tool("get_status", {})
            assert not status_res.is_error
            status_data = json.loads(status_res.content[0].text)
            assert status_data["ok"] is True
            assert status_data["session_active"] is False
            assert status_data["visual_status"]["mode"] == "inactive"
            assert status_data["auto_delete_after_read"] is True
            assert "F8" in status_data["hotkeys"]["bindings"]
            assert "SHIFT+F10" in status_data["hotkeys"]["bindings"]
            assert status_data["hotkeys"]["recording_mode"] == "toggle"
            assert not old_mp3.exists() and not old_mp4.exists() and not stale_tmp.exists()

            start_res = await session.call_tool("start_session", {})
            assert json.loads(start_res.content[0].text)["session_active"] is True
            assert json.loads(start_res.content[0].text)["visual_status"]["mode"] == "ready"

            ack_res = await session.call_tool("ack_guidance", {})
            assert not ack_res.is_error
            assert json.loads(ack_res.content[0].text)["ok"] is True

            ws_res = await session.call_tool("set_status", {"status": "working", "detail": "test"})
            assert json.loads(ws_res.content[0].text)["visual_status"]["mode"] == "working"
            rs_res = await session.call_tool("set_status", {"status": "ready"})
            assert json.loads(rs_res.content[0].text)["visual_status"]["mode"] == "ready"
            off_res = await session.call_tool("set_status", {"status": "off"})
            assert json.loads(off_res.content[0].text)["session_active"] is False

            # Explicit stop_session keeps server dormant cleanly and sweeps stray files
            await session.call_tool("start_session", {})
            stray_mp4 = rec_dir / "stray.mp4"
            stray_mp4.write_bytes(b"orphan")
            stop_res = await session.call_tool("stop_session", {})
            assert json.loads(stop_res.content[0].text)["session_active"] is False
            assert not stray_mp4.exists()

            # wait_for_guidance auto-stops session on timeout
            await session.call_tool("start_session", {})
            wfg_res = await session.call_tool("wait_for_guidance", {"timeout_sec": 1.0})
            wfg_data = json.loads(wfg_res.content[0].text)
            assert wfg_data["status"] == "timeout"
            assert wfg_data["auto_stopped"] is True
            assert wfg_data["session_active"] is False
            post_wfg = json.loads((await session.call_tool("get_status", {})).content[0].text)
            assert post_wfg["session_active"] is False
            assert post_wfg["visual_status"]["mode"] == "inactive"

            shot_res = await session.call_tool("screenshot", {"monitor": "primary", "max_width": 640})
            assert not shot_res.is_error
            assert "image" in [c.type for c in shot_res.content]

            zoom_res = await session.call_tool(
                "screenshot", {"monitor": "primary", "region": [200, 200, 300, 300]}
            )
            assert not zoom_res.is_error
            zoom_meta = json.loads(zoom_res.content[1].text)
            assert zoom_meta["region_normalized"] == [200.0, 200.0, 300.0, 300.0]

            clip_res = await session.call_tool("clipboard_action", {"action": "get", "max_chars": 200})
            assert not clip_res.is_error
            assert json.loads(clip_res.content[0].text)["ok"] is True

            wait_res = await session.call_tool("wait", {"seconds": 0.1})
            assert not wait_res.is_error
            assert json.loads(wait_res.content[0].text)["status"] == "completed"

            # Pause guard covers keyboard, clipboard write, and open_target
            pause_res = await session.call_tool("set_paused", {"paused": True})
            assert json.loads(pause_res.content[0].text)["paused"] is True
            for tool, args in [
                ("keyboard_action", {"action": "press", "keys": "a"}),
                ("clipboard_action", {"action": "set", "text": "blocked"}),
                ("open_target", {"target": "notepad.exe"}),
            ]:
                blocked = await session.call_tool(tool, args)
                data = json.loads(blocked.content[0].text)
                assert data["blocked"] is True
                assert data["reason"] == "paused_by_user_f10"
            await session.call_tool("set_paused", {"paused": False})
