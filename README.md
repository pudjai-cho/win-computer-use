# Skydive at Home

A modular, Windows 11-native **Skydive-style** computer-use MCP server for Antigravity with real-time voice & video steering:

- **Tap `F8`** *(configurable, toggle by default)*: Tap once to start recording voice → `.mp3` (16 kHz mono, 64 kbps), tap again to stop & save
- **Tap `F9`** *(configurable, toggle by default)*: Tap once to start recording screen (monitor under cursor, live cursor + click rings) + mic → `.mp4` (H.264 + AAC, 5 FPS, max 1280px wide), tap again to stop & save
- **Tap `F10`** *(configurable)*: Emergency **Pause / Resume** all agent input
- **Tap `Shift+F10`** *(configurable)*: **Stop / Cancel** all current tasks & in-flight recordings, staying in standby for a new `F8`/`F9` recording

Antigravity's `read_file` natively supports both `.mp3` and `.mp4`. When you toggle `F8` or `F9` off (or release them in `hold` mode), the MCP server queues the clip and returns it on the next tool call (aborting stale mid-flight actions) or wakes up `wait` / `wait_for_guidance`.

## Screen Border Status Overlay (Active Only During a Session)

On Antigravity boot, Skydive stays **dormant** — the border overlay is hidden and `F8`/`F9`/`F10`/`Shift+F10` are **not** hooked until you start a Skydive session in chat (`start_session` or any active desktop/steering tool). Calling `stop_session()` / `set_status("off")`, timing out in `wait_for_guidance`, or staying idle for 90 seconds hides the border and releases the hotkeys.

While active, the click-through screen border + compact top-center pill displays live state (excluded from screenshots and recordings via `WDA_EXCLUDEFROMCAPTURE`):

| Color | State | Meaning |
| :--- | :--- | :--- |
| **Green** (`#22C55E` / `#10B981`) | Ready / Listening / Stopped | Session active & ready, waiting in `wait_for_guidance`, or cancelled via `Shift+F10` (`STOPPED · READY`) |
| **Orange** (`#F97316`) | Working | Antigravity is running an action (auto-returns to Green after hold) |
| **Blue** (`#3B82F6` / `#0EA5E9` / `#2563EB`) | Recording / Saving | Recording `F8` (audio), recording `F9` (video+audio), or encoding clip |
| **Red** (`#EF4444`) | Paused | Agent input frozen via `F10` |

## Tools (17 total)

### Desktop Control (`tools/desktop.py`)
| Tool | Purpose |
| :--- | :--- |
| `screenshot` | Capture JPEG screenshot or zoomed native-res `region=[x, y, w, h]` (`0..1000` coords) |
| `mouse_action` | `move`, `click`, `double_click`, `right_click`, `middle_click`, `drag`, `scroll` (V+H `scroll_x`, `modifiers`) |
| `keyboard_action` | `type` (Unicode), `press` (`repeat` 1..50), `hotkey` (scan codes + modifier pacing; supports `ctrl+-`, `ctrl++`) |
| `window_action` | `list`, `focus`, `minimize`, `maximize`, `restore`, `close` |
| `clipboard_action` | `get` (read exact copied context), `set`, `paste` (set + `Ctrl+V`) |
| `open_target` | Launch apps, folders, files, or URLs directly via ShellExecute |
| `inspect_ui` | Query active window controls via DPI-aware Windows UI Automation (`0..1000` boxes) |

### Session & Steering (`tools/session.py`)
| Tool | Purpose |
| :--- | :--- |
| `start_session` | Show screen border overlay and enable global `F8`/`F9`/`F10`/`Shift+F10` hotkeys |
| `stop_session` | Hide screen border overlay, release `F8`/`F9`/`F10`/`Shift+F10`, and clean read clips |
| `wait` | Interruptible wait (0.05–30s); wakes immediately on pause, stop/cancel, or F8/F9 guidance |
| `wait_for_guidance` | Block until the user finishes an audio (`.mp3`) or video+audio (`.mp4`) clip; auto-stops session on timeout |
| `ack_guidance` | Delete delivered `.mp3`/`.mp4` clips immediately after reading them via `read_file` |
| `get_status` | Read-only status: session state, visual border, hotkeys, monitors, active mic, recent clips |
| `set_status` | Set screen border to Green (`ready`), Orange (`working`), or hide & deactivate (`off`) |
| `speak` | Non-blocking offline Windows SAPI text-to-speech |
| `highlight` | Temporary transparent click-through highlight box + label overlay |
| `set_paused` | Explicitly set pause state (same state toggled by pause hotkey) |

## Architecture

```text
src/skydive_mcp/
├── config.py, state.py, app.py, server.py, selftest.py
├── win32/     # dpi, send_input, keyboard, mouse, windows, clipboard, launcher, uia, overlay
├── media/     # beeps, ffmpeg, screenshot, recorder, hotkeys, tts
└── tools/     # desktop (7 tools), session (6 tools)
```

## Setup & Self-Test

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\skydive-test.exe
```

Manage or toggle the Antigravity plugin anytime at [Skydive at Home](customization://skydive-at-home).

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `SKYDIVE_RECORDINGS_DIR` | `./recordings` | Where `.mp3`/`.mp4` clips are saved |
| `SKYDIVE_MONITOR` | `cursor` | `cursor` (default), `primary`, `all`, or monitor index (`1`, `2`, ...) |
| `SKYDIVE_KEY_AUDIO` | `f8` | Audio recording hotkey |
| `SKYDIVE_KEY_VIDEO` | `f9` | Screen+audio recording hotkey |
| `SKYDIVE_KEY_PAUSE` | `f10` | Pause/resume toggle hotkey |
| `SKYDIVE_KEY_STOP` | `shift+f10` | Cancel current task & wait for a new recording hotkey |
| `SKYDIVE_RECORDING_MODE` | `toggle` | `toggle` (tap once to start, tap again to stop) or `hold` (push-to-talk) |
| `SKYDIVE_VIDEO_FPS` | `5` | Capture FPS for video clips |
| `SKYDIVE_VIDEO_MAX_WIDTH` | `1280` | Max width in pixels for video clips |
| `SKYDIVE_SCREENSHOT_MAX_WIDTH` | `1280` | Max width in pixels for `screenshot` |
| `SKYDIVE_MAX_CLIPS` | `30` | Keep latest N clips (older clips auto-pruned) |
| `SKYDIVE_AUTO_DELETE_AFTER_READ` | `1` | Auto-delete delivered clips after read, sweep orphaned clips on startup/start/stop, and run background TTL cleanup |
| `SKYDIVE_AUTO_DELETE_GRACE_SEC` | `2.0` | Grace period before fallback auto-cleanup on later tool calls |
| `SKYDIVE_AUTO_DELETE_DELIVERED_TTL_SEC` | `45.0` | Seconds before background watchdog deletes delivered clips without waiting for another tool call (`0` disables) |
| `SKYDIVE_BORDER_OVERLAY` | `1` | Enable click-through screen border status overlay during sessions |
| `SKYDIVE_BORDER_EXCLUDE_CAPTURE` | `1` | Hide status border from screenshots/recordings (`WDA_EXCLUDEFROMCAPTURE`) |
| `SKYDIVE_WORKING_HOLD_SEC` | `8.0` | Seconds Orange `WORKING` border lingers after an action finishes |
| `SKYDIVE_AUTO_START_ON_BOOT` | `0` | Set `1` to show border & hook hotkeys immediately on Antigravity launch |
| `SKYDIVE_SESSION_IDLE_TIMEOUT_SEC` | `90` | Auto-stop inactive session after N seconds (`0` disables auto-stop) |
| `SKYDIVE_MIN_HOLD_SEC` | `0.25` | Minimum key hold duration before saving |
| `SKYDIVE_SWALLOW_HOTKEYS` | `1` | Intercept hotkeys so focused apps don't receive them |
| `SKYDIVE_DISABLE_HOTKEYS` | `0` | Set `1` to disable global keyboard hook (used in tests) |
| `SKYDIVE_AUDIO_DEVICE` | *(default mic)* | Optional `sounddevice` input device index or name |
| `SKYDIVE_BEEPS` | `1` | Subtle audio feedback beeps on record start/stop/pause |
| `SKYDIVE_FFMPEG_PATH` | *(auto)* | Custom path to `ffmpeg.exe` |
