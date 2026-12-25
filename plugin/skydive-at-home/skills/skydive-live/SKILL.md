---
name: skydive-live
description: Live Windows 11 computer-use loop with toggle F8 (audio .mp3) and F9 (screen+audio .mp4) steering, F10 pause, Shift+F10 stop/cancel task, offline TTS, and click-through screen highlight overlays. Activate when the user wants desktop control, real-time guided computer use, or Skydive-style voice/video steering.
---

# Skydive at Home — Live Computer-Use Loop

Use this skill whenever operating Windows 11 via the `skydive-at-home` MCP server.

## Mandatory Steering Rule

Every `skydive-at-home` tool response may include a non-empty `pending_guidance` list (and mutating tools automatically abort and return `blocked: true` when the user spoke/recorded while you were acting).

Whenever `pending_guidance` is non-empty:
1. **STOP** before performing any mouse, keyboard, window, clipboard, or launch action.
2. Immediately call `read_file` on **every** path in `pending_guidance`:
   - `.mp3` clips come from the audio recording key (default **F8**, tap to toggle start/stop).
   - `.mp4` clips come from the screen+audio recording key (default **F9**, tap to toggle start/stop).
3. Right after `read_file` finishes reading those clips, call `ack_guidance()` (can run in parallel with your next action) to delete them immediately. Auto-cleanup also removes previously delivered clips on later tool calls after the short grace period, via background TTL cleanup, and sweeps orphaned clips automatically on server startup and session start/stop.
4. Adapt your plan based on what the user said and showed before continuing.

## Recommended Live Loop

1. Call `screenshot(monitor="active")` to see the current screen and cursor.
   - Coordinates are **normalized `0..1000`** relative to the captured monitor.
   - Need to read tiny text/icons? Call `screenshot(region=[x, y, width, height])` for a **full native-resolution zoomed crop**.
2. Need exact clickable bounds in a dense Windows app? Call `inspect_ui()` (Windows UI Automation) for normalized control coordinates.
3. Execute **1–2 small, interruptible actions**:
   - `mouse_action`: click/drag/scroll (`scroll_delta` vertical, `scroll_x` horizontal, `modifiers=["ctrl"]` or `["shift"]` for modified clicks).
   - `keyboard_action`: `type` (Unicode), `press` (`repeat=1..50`), or `hotkey` (paced with scan codes; supports `ctrl+-`, `ctrl++`, `win+r`, etc.).
   - `clipboard_action`: prefer `paste` over `type` for long text/code (faster, avoids auto-indent), and use `get` after `Ctrl+C` to read exact copied text/logs/URLs.
   - `open_target(target, args="")`: launch apps, files, folders, or URLs directly via ShellExecute.
   - `window_action`: prefer `focus(title="...")` over Alt-Tab guessing.
4. Use `wait(seconds)` when waiting for apps/pages to load — it wakes immediately if the user presses F8/F9/F10/Shift+F10.
5. Re-capture `screenshot` to verify the outcome.
6. Use `speak("...")` for brief 1-sentence spoken updates and `highlight(x, y, width, height, label="...")` to visually point at UI elements without clicking.
7. In an ongoing live session when waiting for the user's next instruction, call `wait_for_guidance(timeout_sec=120)`.

## Session Lifecycle (Dormant by Default)

On Antigravity startup, the screen border overlay and global `F8`/`F9`/`F10`/`Shift+F10` hotkeys stay **OFF** so nothing records or overlays before you enter a Skydive session.
- **Start:** Call `start_session()` (or any active desktop/steering tool like `screenshot` or `wait_for_guidance`) when beginning a Skydive session.
- **End:** Always call `stop_session()` (or `set_status("off")`) immediately whenever finishing a desktop task, ending Skydive mode, or switching away from desktop control to coding/chat so the border disappears and `F8`/`F9`/`F10`/`Shift+F10` release right away. `wait_for_guidance` also auto-stops the session on timeout, and idle sessions auto-stop after 90 seconds.

## Hotkeys, Screen Border & Safety

While a session is active, the click-through screen border shows live status (hidden from screenshots/recordings):
- **Green**: Ready (`SKYDIVE · READY`), waiting in `wait_for_guidance` (`LISTENING`), or cancelled via `Shift+F10` (`STOPPED · READY`)
- **Orange**: Antigravity is actively working (`WORKING`)
- **Blue**: Recording **F8** (audio `.mp3`), recording **F9** (video+audio `.mp4`), or saving clip
- **Red**: Paused (**F10**)

When you finish a task while keeping the session open (and are **not** immediately calling `wait_for_guidance`), call `set_status("ready")` so the border returns to Green. When you are done with Skydive mode altogether, call `stop_session()`.

- **Tap `F8`** (configurable via `SKYDIVE_KEY_AUDIO`, toggle by default via `SKYDIVE_RECORDING_MODE`): Tap once to start recording audio → `.mp3`, tap again to stop & save (or hold when `SKYDIVE_RECORDING_MODE=hold`).
- **Tap `F9`** (configurable via `SKYDIVE_KEY_VIDEO`, toggle by default via `SKYDIVE_RECORDING_MODE`): Tap once to start recording screen + cursor + audio → `.mp4`, tap again to stop & save (or hold when `SKYDIVE_RECORDING_MODE=hold`).
- **Tap `F10`** (configurable via `SKYDIVE_KEY_PAUSE`): Pause / resume agent input.
- **Tap `Shift+F10`** (configurable via `SKYDIVE_KEY_STOP`): Stop / cancel all current tasks and in-flight recordings, staying active in standby waiting for a new `F8`/`F9` recording.

If any tool returns `reason: "cancelled_by_user"` or `status: "cancelled_by_user"`, **immediately abandon the previous task** and call `wait_for_guidance()` to wait for the user's new `F8`/`F9` recording (only call `start_session()` if the user gives a new task directly in chat).

If any tool returns `reason: "paused_by_user_f10"` or `status: "interrupted_by_pause"`, stop acting immediately and wait for the user to resume. Never override `set_paused(false)` unless explicitly asked.
