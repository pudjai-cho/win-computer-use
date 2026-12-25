---
name: win-computer-use
description: Live Windows 11 computer-use loop with toggle F8 (audio .mp3) and F9 (screen+audio .mp4) steering, F10 pause, Shift+F10 stop/cancel, offline WinRT OCR, deep UIA, guide-only mode, live mic meter border, TTS, and managed click-through highlights. Activate when the user wants desktop control, real-time guided computer use, or finding/pointing at Windows UI elements.
---

# Win Computer Use — Live Desktop Control Loop

Use this skill whenever operating Windows 11 via the `win-computer-use` MCP server.

## Mandatory Steering Rule

Every active `win-computer-use` tool response may include a non-empty `pending_guidance` list (and mutating tools automatically abort and return `blocked: true` when the user spoke/recorded while you were acting).

Whenever `pending_guidance` is non-empty:
1. **STOP** before performing any mouse, keyboard, window, clipboard, or launch action.
2. Immediately call `read_file` on **every** path in `pending_guidance`:
   - `.mp3` clips come from the audio recording key (default **F8**, tap to toggle start/stop).
   - `.mp4` clips come from the screen+audio recording key (default **F9**, tap to toggle start/stop).
   - Check `audio_silent` on each clip metadata object. If `audio_silent: true`, tell the user immediately (aloud via `speak`) that the recording captured silent/quiet microphone audio and ask them to repeat with `F8` or check their mic.
3. Right after `read_file` finishes reading those clips, call `ack_guidance()` (can run in parallel with your next action) to delete them immediately. Auto-cleanup also removes delivered clips on later tool calls after the 10s grace period, via background TTL cleanup, and sweeps orphaned clips on server startup and session start/stop. `get_status()` is strictly read-only and never drains or deletes clips.
4. Adapt your plan based on what the user said and showed before continuing.

## Recommended Live Loop

1. Use `window_action(action="list")` to see visible apps with `process_name` and `class_name` (shell/overlay noise is filtered out). Prefer `window_action(action="focus", title="...")` or `process="..."` over Alt-Tab guessing.
2. Capture what you need efficiently:
   - `screenshot(window_only=True, grid=True)` gives sharper text inside a floating window plus subtle `0..1000` monitor-normalized coordinate ticks.
   - `screenshot(region=[x, y, width, height])` captures a zoomed native-res crop.
3. Locate controls accurately before clicking:
   - Call `inspect_ui(query="...")` (wrapper-aware deep UIA traversal reaches nested controls).
   - If `uia_sparse: true` (common in Electron/Chromium/custom-rendered apps) or you want to locate visible text directly, call `ocr_screen(query="...", window_only=True)` (offline WinRT OCR returning exact normalized `0..1000` word-span boxes and centers).
4. Execute **short, interruptible actions** — use `action_sequence` for deterministic 2–6 step chains:
   - `action_sequence(steps=[...], screenshot_after=True, window_only=True)`: flat `op` schema (max 15 steps) supporting `click`, `double_click`, `right_click`, `middle_click`, `move`, `drag`, `scroll`, `type`, `press`, `hotkey`, `paste`, `clipboard_set`, `focus`, `wait`, and `wait_for_change`.
     - Ideal for known transitions like `focus` → `hotkey("ctrl+t")` → `type(url)` → `press("enter")` → `wait_for_change` in a single round-trip.
     - Re-checks `F8`/`F9`/`F10`/`Shift+F10` and `guide_only` before **every** step, uses interruptible delays (`default_delay_ms=120`), and stops immediately on error or `no_change`.
     - `wait_for_change` defaults to `require_change=True` (aborts remaining steps if the screen doesn't change; pass `require_change=False` for best-effort settle). Input ops default to `require_change=False` (opt-in assertion on critical clicks/keys).
     - Still use single-step tools whenever the next target depends on dynamic UI you haven't seen yet (search results, popups, dialogs, ads).
   - `mouse_action`: click/drag/scroll (`scroll_delta` vertical, `scroll_x` horizontal, `modifiers`). Pass `screenshot_after=True` to avoid an extra round-trip; `scroll` automatically reports `screen_changed` / `diff_pct` (or pass `detect_change=True` on clicks). Clicks show a brief visual click-pulse ring.
   - `keyboard_action`: `type` (Unicode), `press` (`repeat=1..50`), or `hotkey` (supports `ctrl+-`, `ctrl++`, `win+r`, etc.). Supports `screenshot_after=True`.
   - `clipboard_action`: prefer `paste` over `type` for long text/code; use `get` after `Ctrl+C` to read exact text.
   - `open_target(target, args="")`: launch apps, files, folders, or URLs directly via ShellExecute.
5. Waiting for UI updates:
   - Prefer `wait_for_change(timeout_sec=3.0, window_only=True, screenshot_after=True)` over fixed sleeps when clicking navigation/tabs/settings — it settles after animations and wakes immediately on pause, stop, or guidance.
   - Use `wait(seconds)` when waiting for a known delay.
6. Communicate and point clearly:
   - Use `speak("...")` for brief 1-sentence spoken updates.
   - Use `highlight(x, y, width, height, centered=True, label="...")` or `highlight(box=[x, y, w, h], label="...")` to point without clicking; call `highlight(clear=True)` to dismiss early.
   - When the user only wants you to find and point at UI (no accidental clicks near sensitive controls like billing or remote access), use `start_session(guide_only=True)` or `set_guide_only(True)` — observation, OCR, UIA, highlight, speak, and `window_action("focus")` still work while mutating actions are blocked.
7. When waiting for the user's next instruction in live mode, call `wait_for_guidance(timeout_sec=120)`.

## Session Lifecycle (Dormant by Default)

On Antigravity startup, the border overlay and global `F8`/`F9`/`F10`/`Shift+F10` hotkeys stay **OFF**.
- **Start:** Call `start_session()` (or `start_session(guide_only=True)`) when beginning a session.
- **End:** Always call `stop_session()` (or `set_status("off")`) immediately when finishing a desktop task or switching away to coding/chat so the border and highlights disappear and `F8`/`F9`/`F10`/`Shift+F10` release right away. `wait_for_guidance` auto-stops on timeout, and idle sessions auto-stop after 90 seconds.

## Hotkeys & Screen Border

While active, the click-through border + pill is excluded from screenshots/recordings:
- **Green** (`#22C55E` / `#10B981`): Only when waiting/idle for you — `LISTENING · F8 Audio · F9 Screen` (`wait_for_guidance`), `STOPPED · F8 Audio · F9 Screen` (`Shift+F10`), or explicit `READY · F8 Audio · F9 Screen` (`set_status("ready")`)
- **Teal** (`#14B8A6`): Guide-only mode when listening/ready (`GUIDE ONLY` — mutating actions blocked)
- **Orange** (`#F97316`): Working (`WORKING` / `WORKING · <action>` / `WORKING · GUIDE ONLY`) — stays active throughout the session while Antigravity is working or thinking, until `wait_for_guidance()`, `Shift+F10`, `set_status("ready")`, or `stop_session()`
- **Blue** (`#3B82F6` / `#0EA5E9` / `#2563EB`): Recording `F8` (audio) / `F9` (screen) with live timer & OBS-style green/yellow/red dB meter bar (peak hold, or `NO MIC`), or `SAVING CLIP...`
- **Red** (`#EF4444`): Paused (`F10`)

- **Tap `F8`** (`WIN_COMPUTER_USE_KEY_AUDIO`): Toggle audio recording → `.mp3` *(only active when the border is Green: `LISTENING`, `STOPPED`, or explicit `READY`; passes through normally while Orange `WORKING`)*
- **Tap `F9`** (`WIN_COMPUTER_USE_KEY_VIDEO`): Toggle screen + cursor + audio recording → `.mp4` *(only active when the border is Green; passes through normally while Orange `WORKING`)*
- **Tap `F10`** (`WIN_COMPUTER_USE_KEY_PAUSE`): Pause / resume agent input *(always active during a session, including while Orange `WORKING`)*
- **Tap `Shift+F10`** (`WIN_COMPUTER_USE_KEY_STOP`): Stop / cancel current task and in-flight recordings, switching to Green `STOPPED` so you can tap `F8`/`F9` to record mid-task *(always active during a session)*

If any tool returns `reason: "cancelled_by_user"`, abandon the previous task immediately and call `wait_for_guidance()`. If any tool returns `reason: "paused_by_user_f10"`, stop acting immediately and wait for the user to resume (never call `set_paused(false)` unless explicitly asked).
