---
name: win-computer-use
description: Live Windows 11 computer-use loop with toggle F8 (audio .mp3) and F9 (screen+audio .mp4) steering, F10 pause, Shift+F8 TTS mute, Shift+F9 TTS speech history overlay, Shift+F10 stop/cancel, Ctrl+Shift+F10 exit, offline WinRT OCR, deep UIA, guide-only mode, live mic meter border, offline Kokoro ONNX neural TTS with bottom-center subtitles, and managed click-through highlights. Activate when the user wants desktop control, real-time guided computer use, or finding/pointing at Windows UI elements.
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
   - Check `duration_sec` on each clip before calling `read_file`:
     - For `.mp3` clips longer than 5 min (`duration_sec > 300`), pass `AudioOptions(StartTime=0, EndTime=...)` (up to 30 min / `1800000` ms per read; chunk if longer).
     - For `.mp4` clips longer than 1 min (`duration_sec > 60`), pass `VideoOptions` sized to stay within the 600-frame limit (e.g., `StartTime=0, EndTime=duration_ms, FPS=1` up to 10 min, or skim first with `ContentLayers=["transcript"]` and low `FPS` `0.2–0.5`, then inspect key timestamps at `1–2` FPS).
   - Check `audio_silent` on each clip metadata object. If `audio_silent: true`, tell the user immediately (aloud via `speak`) that the recording captured silent/quiet microphone audio and ask them to repeat with `F8` or check their mic.
3. Right after `read_file` finishes reading those clips, call `ack_guidance()` (can run in parallel with your next action) to delete them immediately. Auto-cleanup also removes delivered clips on later tool calls after the 10s grace period, via background TTL cleanup, and sweeps orphaned clips on server startup and session start/stop. `get_status()` is strictly read-only and never drains or deletes clips.
4. Adapt your plan based on what the user said and showed before continuing.

## Recommended Live Loop

0. **Prefer the highest-level interface first:** Use CLI/PowerShell/APIs for file/system tasks and `chrome-devtools` MCP for browser tasks before falling back to pixel GUI control.
1. Use `window_action(action="list")` to see visible apps with `process_name`, `class_name`, and `is_elevated` (shell/overlay noise is filtered out; elevated Administrator windows are flagged because Windows UIPI blocks input from a non-elevated server). Prefer `window_action(action="focus", title="...")` or `process="..."` over Alt-Tab guessing — `focus` verifies `GetForegroundWindow()` and reports `ok: false` (`reason: "focus_failed"` or `"elevated_window_uipi"`) if Windows blocks focus.
2. Capture what you need efficiently (and **parallelize independent read-only calls** like `screenshot` + `inspect_ui` + `ack_guidance` in the same turn):
   - `screenshot(window_only=True, grid=True)` gives sharper text inside a floating window plus subtle `0..1000` monitor-normalized coordinate ticks.
   - `screenshot(region=[x, y, width, height])` captures a zoomed native-res crop.
3. Locate controls accurately before clicking:
   - Call `inspect_ui(query="...")` (compiled C# `CacheRequest` deep UIA traversal reaches nested controls fast).
   - If `uia_sparse: true` (common in Electron/Chromium/custom-rendered apps) or you want to locate visible text directly, call `ocr_screen(query="...", window_only=True)` (offline WinRT OCR returning exact normalized `0..1000` word-span boxes and centers).
4. Execute **short, interruptible actions** — use `action_sequence` for deterministic 2–6 step chains:
   - `action_sequence(steps=[...], timeout_sec=30.0, screenshot_after=True, window_only=True)`: flat `op` schema (max 15 steps, overall cooperative wall-clock `timeout_sec` clamped `0.1..120s` returning `stop_reason: "sequence_timeout"`) supporting `click`, `double_click`, `right_click`, `middle_click`, `move`, `drag`, `drag_path`, `move_path`, `scroll`, `click_ui`, `click_text`, `type`, `press`, `hotkey`, `paste` (omitting `text` sends `Ctrl+V` using the current clipboard), `clipboard_set`, `focus`, `wait`, `wait_for_change`, `wait_for_ui`, and `wait_for_text`.
     - Ideal for known transitions like `focus` → `hotkey("ctrl+t")` → `type(url)` → `press("enter")` → `wait_for_change` (or `click_ui(query="Settings")` → `wait_for_ui(query="Apply")`, or `click_text(query="Save")` in browsers/Electron apps, or multi-stroke drawing via `drag_path` / `move_path`) in a single round-trip.
     - **`click_ui` / `click_text`** are strictly guarded: fresh UIA / WinRT OCR scan right before clicking, exact single-match-only (aborts on 0 or 2+ matches with candidates), foreground `hwnd` drift guard, `WindowFromPoint` occlusion check, UIPI elevated-window guard, move-settle + click-dwell timing, and post-scan `F8`/`F9`/`F10`/`Shift+F10`/`guide_only` re-check right before clicking (`click_ui` also filters to enabled interactive OS controls).
     - **`wait_for_ui` / `wait_for_text`** are strictly read-only (`wait_for_text` is change-gated to skip redundant OCR passes) and abort with `target_not_found` on timeout when `require_change` is true (default).
     - Re-checks `F8`/`F9`/`F10`/`Shift+F10`, `guide_only`, UIPI elevation (foreground for keyboard/paste, target point window for mouse), and the overall deadline before **every** step, uses op-aware interruptible delays (`50 ms` type/move/clipboard_set, `80 ms` press/paste/scroll, `120 ms` clicks/drag/hotkey/focus), and smart-settles `screenshot_after`.
     - **Safety rule:** Never bury destructive or irreversible commit clicks (`Delete`, `Send`, `Pay`, `Confirm`, `Uninstall`, UAC/security prompts) inside a blind `action_sequence` — confirm visually first.
     - Still use single-step tools whenever the next target depends on dynamic UI you haven't seen yet (search results, popups, dialogs, ads).
   - `mouse_action`: click/drag/scroll (`scroll_delta` vertical, `scroll_x` horizontal, `modifiers`), plus `drag_path` / `move_path` for smooth curved strokes or pointer paths (`curve`: `spline` Catmull-Rom, `polyline`, `bezier`, or `arc` circle/ellipse with `x,y,radius,radius_y,start_angle,end_angle`; `closed`, `steps`, `button`, `duration_ms`). Clicks settle ~25 ms after moving and hold ~20 ms on button-down. Pass `screenshot_after=True` (with optional `grid=True`) to avoid an extra round-trip; `scroll` automatically reports `screen_changed` / `diff_pct` (and `detect_change=True` on clicks uses settled post-render diff). Clicks show a brief visual click-pulse ring. For **cross-monitor drags** (even with mismatched resolutions), pass `monitor="1", end_monitor="2"` (or `end_monitor` in `action_sequence`).
   - **Multi-monitor:** `window_only=True`, `inspect_ui`, `click_ui`, and `click_text` automatically follow the target window's monitor (and `click_ui`/`click_text` use direct physical screen pixels). To move a window to another monitor, use `keyboard_action("hotkey", keys="win+shift+right")` / `"win+shift+left"`.
   - `keyboard_action`: `type` (Unicode), `press` (`repeat=1..50`), or `hotkey` (supports `ctrl+-`, `ctrl++`, `win+r`, etc.). Supports `screenshot_after=True` and optional `grid=True`.
   - `clipboard_action`: prefer `paste` over `type` for long text/code (omitting `text` sends `Ctrl+V` using the current clipboard); use `get` after `Ctrl+C` to read exact text (`get` is blocked during F10 Pause, Stop, Exit, active recording, and unread guidance to protect copied secrets; `window_action("list")` follows read-only guards).
   - `open_target(target, args="")`: launch apps, files, folders, or URLs directly via ShellExecute.
5. Waiting for UI updates:
   - Prefer `wait_for_change(timeout_sec=3.0, window_only=True, screenshot_after=True)` over fixed sleeps when clicking navigation/tabs/settings — it settles after animations and wakes immediately on pause, stop, or guidance.
   - Use `wait(seconds)` when waiting for a known delay.
6. Communicate and point clearly:
   - Use `speak("...")` for brief 1-sentence spoken updates (uses offline CPU-only dual Kokoro ONNX TTS — v1.0 for English, v1.1-zh with Mandarin tone sandhi, Taiwan pronunciation overrides, and `s2twp` subtitles for Chinese — with automatic SAPI fallback, bottom-center subtitle overlay above the taskbar, and immediate cancellation on `F8`, `F9`, `Shift+F10`, or `Ctrl+Shift+F10`).
   - Use `highlight(x, y, width, height, centered=True, label="...")` or `highlight(box=[x, y, w, h], label="...")` to point without clicking; call `highlight(clear=True)` to dismiss early.
   - When the user only wants you to find and point at UI (no accidental clicks near sensitive controls like billing or remote access), use `start_session(guide_only=True)` or `set_guide_only(True)` — observation, OCR, UIA, highlight, speak, and `window_action("focus")` still work while mutating actions are blocked.
7. When finishing a live desktop task, mark all steps `"done"` via `set_tasks(...)`, speak a concise update via `speak(...)`, and call `wait_for_guidance(timeout_sec=120)` to transition to green `LISTENING` mode (keeping the crossed-off checklist visible for the next instruction; auto-stops after 2 minutes of silence).

## Session Lifecycle (Dormant by Default)

On Antigravity startup, the border overlay and global `F8`/`F9`/`F10`/`Shift+F10`/`Ctrl+Shift+F10` hotkeys stay **OFF**.
- **Start:** Call `start_session()` (or `start_session(guide_only=True)`, optional `task="Opening Firefox"` for a single-step label) when beginning a session.
- **Task checklist:** For multi-step desktop tasks, break the plan into 2–12 short steps via `set_tasks(steps=[{"title": "...", "status": "in_progress"}, {"title": "...", "status": "pending"}])` instead of stuffing a long multi-step sentence into `set_status("working", detail=...)`. Update statuses as you go (`"in_progress"` highlights the active step and shows `i/n Title` on the orange pill; `"done"` / `"skipped"` crosses it out with dimmed strikethrough text on the top-right checklist card; `"failed"` marks an error). Mark all steps `"done"` when finished — the completed checklist stays visible during green `LISTENING` mode until a new recording/task starts or the session ends.
- **Task label:** For quick single-step tasks, call `set_status("working", detail="...")` to pin a short label (pass `detail=""` to clear it). Tool calls also automatically show readable action labels (`Opening Firefox`, `Focusing Chrome`, `Clicking "Settings"`, `Hotkey Ctrl+T`, etc.), and the badge switches to `THINKING` between tool calls after ~1.5s when no active step or task label is pinned.
- **After finishing a task:** Stay in green `LISTENING` mode by calling `wait_for_guidance(timeout_sec=120)` so the user can give follow-up `F8`/`F9` instructions without restarting the session (it auto-stops after 2 minutes of silence). Only call `stop_session()` (or `set_status("off")`) when the user explicitly asks to exit/stop or when switching away to non-desktop coding/chat work. Pressing `Ctrl+Shift+F10` ends the session immediately as well, and idle sessions auto-stop after 90 seconds.

## Hotkeys & Screen Border

While active, the click-through border + two-part top-center pill (**bold state badge** on the left + dark-slate **active hotkey hints tray** on the right) is excluded from screenshots/recordings:
- **Green** (`#22C55E` / `#10B981`): Waiting/idle for you — `LISTENING`, `STOPPED`, or explicit `READY` · `F8 Audio · F9 Screen · F10 Pause · Shift+F10 Stop · Ctrl+Shift+F10 Exit`
- **Teal** (`#14B8A6`): Guide-only mode when idle/listening/stopped (`READY · GUIDE ONLY`, `LISTENING · GUIDE ONLY`, or `STOPPED · GUIDE ONLY` · all 5 keys — mutating actions blocked)
- **Orange** (`#F97316`): Working / Thinking (`WORKING · Opening Firefox · Clicking`, `WORKING · Hotkey Ctrl+T`, `WORKING · GUIDE ONLY · ...`, or `THINKING` / `THINKING · GUIDE ONLY` after ~1.5s idle when no task is pinned · `F8 Audio · F9 Screen · F10 Pause · Shift+F10 Stop · Ctrl+Shift+F10 Exit`) — stays active throughout the session until `wait_for_guidance()`, `Shift+F10`, `Ctrl+Shift+F10`, `set_status("ready")`, or `stop_session()`
- **Violet** (`#8B5CF6`): Steering clip saved & waiting for the agent to read (`STEERING QUEUED` or `STEERING QUEUED (N)`, optional `· GUIDE ONLY` · `F8 Audio · F9 Screen · F10 Pause · Shift+F10 Cancel · Ctrl+Shift+F10 Exit`) — clears automatically as soon as the agent picks up the clip (`reading guidance`)
- **Blue** (`#3B82F6` / `#0EA5E9` / `#2563EB`): Recording (`REC AUDIO <timer>` / `REC SCREEN <timer>`, with optional `· PAUSED` and/or `· NO MIC` · `F8/F9 Done · Shift+F10 Cancel · Ctrl+Shift+F10 Exit`) with live timer & OBS-style green/yellow/red dB meter bar (peak hold), or `SAVING CLIP... · Shift+F10 Cancel · Ctrl+Shift+F10 Exit`
- **Red** (`#EF4444`): Paused (`PAUSED`, `PAUSED · STEERING QUEUED`, `PAUSED · N CLIPS QUEUED`, or `PAUSED · GUIDE ONLY` · `F10 Resume · F8 Audio · F9 Screen · Shift+F10 Stop · Ctrl+Shift+F10 Exit`)

- **Tap `F8`** (`WIN_COMPUTER_USE_KEY_AUDIO`): Toggle audio recording → `.mp3` *(immediately stops in-flight TTS/subtitles; active anytime during a session, including while `WORKING` and `PAUSED`; recording while `PAUSED` stays paused until you press `F10` to resume)*
- **Tap `F9`** (`WIN_COMPUTER_USE_KEY_VIDEO`): Toggle screen + cursor + audio recording → `.mp4` *(immediately stops in-flight TTS/subtitles; active anytime during a session, including while `WORKING` and `PAUSED`; recording while `PAUSED` stays paused until you press `F10` to resume)*
- **Tap `F10`** (`WIN_COMPUTER_USE_KEY_PAUSE`): Pause / resume agent input *(always active during a session, including while Orange `WORKING`)*
- **Tap `Shift+F8`** (`WIN_COMPUTER_USE_KEY_MUTE`): Mute / unmute TTS audio playback while keeping bottom-center subtitles visible for a reading delay and showing `MUTED` on the top pill *(always active during a session)*
- **Tap `Shift+F9`** (`WIN_COMPUTER_USE_KEY_HISTORY`): Toggle the top-left **TTS Speech History** HUD overlay card showing recent timestamped utterances including `[M]` muted entries *(always active during a session)*
- **Tap `Shift+F10`** (`WIN_COMPUTER_USE_KEY_STOP`): Stop / cancel current task, in-flight TTS/subtitles, and recordings, switching to Green `STOPPED` *(always active during a session)*
- **Tap `Ctrl+Shift+F10`** (`WIN_COMPUTER_USE_KEY_EXIT`): Exit — ends the session completely (hides border/subtitles, cancels speech, clears highlights, releases all hotkeys, aborts recordings, cleans up clips, and stops the agent) *(always active during a session)*

If any tool returns `status: "recording_in_progress"` or `reason: "recording_in_progress"`, the user is still recording a longer clip — do **NOT** stop the session; immediately call `wait_for_guidance()` to keep waiting until they finish. If any tool returns `reason: "session_ended_by_user"` or `status: "session_ended_by_user"`, stop completely and do **NOT** call `wait_for_guidance()` or any desktop tool again until the user asks to start a new session in chat. If any tool returns `reason: "cancelled_by_user"`, abandon the previous task immediately and call `wait_for_guidance()`. If any tool returns `reason: "paused_by_user_f10"`, stop acting immediately and wait for the user to resume (never call `set_paused(false)` unless explicitly asked).
