# Win Computer Use (`win-computer-use`)

A modular, Windows 11-native computer-use MCP server for Antigravity with offline WinRT OCR, deep wrapper-aware UI Automation, real-time text/voice/video steering, live mic meter border, guide-only mode, offline Kokoro ONNX neural TTS (with SAPI fallback), bottom-center subtitle overlay, and managed highlight overlays:

- **Tap `F7`** *(configurable)*: Toggle floating Spotlight-style **text steering popup** *(immediately stops in-flight TTS speech & clears subtitles; holds agent input while typing; `Enter` sends inline text directly in `pending_guidance` with no `read_file`/`ack_guidance` needed, `Shift+Enter` inserts a newline, `Esc` or `F7` cancels and restores focus)*
- **Tap `F8`** *(configurable, toggle by default)*: Tap once to start recording voice → `.mp3` (16 kHz mono, 64 kbps), tap again to stop & save *(immediately stops any in-flight TTS speech & clears subtitles; active anytime during a session, including while `WORKING` and `PAUSED`; recording while `PAUSED` stays paused until you press `F10` to resume)*
- **Tap `F9`** *(configurable, toggle by default)*: Tap once to start recording screen (monitor under cursor, live cursor + click rings) + mic → `.mp4` (H.264 + 44.1 kHz AAC, 5 FPS, max 1280px wide, wall-clock paced with no `-shortest` audio truncation), tap again to stop & save *(immediately stops any in-flight TTS speech & clears subtitles; active anytime during a session, including while `WORKING` and `PAUSED`; recording while `PAUSED` stays paused until you press `F10` to resume)*
- **Tap `F10`** *(configurable)*: Emergency **Pause / Resume** all agent input *(always active during a session)*
- **Tap `Shift+F8`** *(configurable)*: **Mute / Unmute TTS** audio playback while keeping bottom-center subtitles visible for a reading delay and showing `MUTED` on the status pill *(always active during a session)*
- **Tap `Shift+F9`** *(configurable)*: Toggle the top-left **TTS Speech History** HUD overlay card showing recent timestamped utterances (including muted entries) *(always active during a session)*
- **Tap `Shift+F10`** *(configurable)*: **Stop / Cancel** all current tasks, in-flight speech/subtitles & recordings, switching to Green `STOPPED` so you can record a new `F8`/`F9` clip mid-task *(always active during a session)*
- **Tap `Ctrl+Shift+F10`** *(configurable)*: **Exit** — ends the session completely (hides the border & subtitles, cancels speech, clears highlights, releases all hotkeys, aborts recordings, cleans up clips, and stops the agent until a new session is started) *(always active during a session)*

Every recording tracks peak/RMS dBFS levels, shows a live elapsed timer + OBS-style green/yellow/red dB meter bar with peak hold (or `NO MIC`) on the recording border pill, plays a `silent_warning` cue if silent, and attaches `audio_peak_db`, `audio_rms_db`, and `audio_silent` metadata to the clip.

## Screen Border Status Overlay (Active Only During a Session)

On Antigravity boot, `win-computer-use` stays **dormant** — the border overlay is hidden and `F7`/`F8`/`F9`/`F10`/`Shift+F8`/`Shift+F9`/`Shift+F10`/`Ctrl+Shift+F10` are **not** hooked until a session starts (`start_session` or any active desktop/steering tool). After finishing a live desktop task, the agent stays in green `LISTENING` mode (`wait_for_guidance`, keeping the crossed-off top-right task checklist visible) so you can give follow-up instructions without restarting. Calling `stop_session()` / `set_status("off")`, pressing `Ctrl+Shift+F10`, or timing out in `wait_for_guidance` (2 minutes by default) hides the border, clears highlights and checklist, and releases the hotkeys. The idle watchdog never auto-stops while tasks/subtasks are unfinished, while `PAUSED` (`F10`), or while `F8`/`F9` clips are queued; it auto-stops after 90 seconds only when finished/ready/stopped (with a 30-minute safety cap when working with no tasks set).

While active, the click-through screen border + two-part top-center pill (**bold state badge** on the left + dark-slate **active hotkey hints tray** on the right) + optional **top-right task checklist card** (showing each task with `▸` active highlight, dimmed strikethrough for finished steps, compact `done/total` subtask counters, and auto-expanded nested subtasks for the active task) + toggleable **top-left TTS history HUD card** (`Shift+F9`, showing recent timestamped utterances including `[M]` muted entries) + **bottom-center TTS subtitle bar** (anchored above the taskbar, shown immediately on `speak()` and lingering briefly after playback finishes; stays visible for a reading delay when TTS is muted) displays live state. By default, overlays are **Shareable** (visible on screen share), while an automatic ref-counted **AI Capture Shield** (`2× DwmFlush → 15 ms → 1× DwmFlush` for `screenshot`/`ocr_screen`, persistent shield across `F9` video recordings, and painted-rect `NaN` masking for `wait_for_change`/`detect_change`) keeps them invisible to the AI. The `Ctrl+Shift+F9` Share/Hide toggle hotkey is **disabled and hidden from the pill by default** (`SHARE_HOTKEY_ENABLED_DEFAULT = False` in `config.py` / `WIN_COMPUTER_USE_ENABLE_SHARE_HOTKEY=0`); re-enable it in code (or via env) to switch overlays to **Local-only** (`WDA_EXCLUDEFROMCAPTURE`, showing `· LOCAL ONLY` on the pill):

| Color | State | Meaning |
| :--- | :--- | :--- |
| **Green** (`#22C55E` / `#10B981`) | Listening / Stopped / Explicit Ready | `LISTENING`, `STOPPED`, or `READY` (optional `· MUTED` / `· LOCAL ONLY`) · `F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit` |
| **Teal** (`#14B8A6`) | Guide-Only | Safe mode when idle/listening/stopped: observation, OCR, UIA, highlight, speak, and window focus allowed; mutating actions blocked (`READY · GUIDE ONLY`, `LISTENING · GUIDE ONLY`, or `STOPPED · GUIDE ONLY`, optional `· MUTED` / `· LOCAL ONLY` · all 8 keys) |
| **Orange** (`#F97316`) | Working / Thinking | Shows automatic readable tool labels (`WORKING · Opening Firefox`, `WORKING · Hotkey Ctrl+T`), optional persistent task labels (`WORKING · Opening Firefox · Clicking`), or `THINKING` / `THINKING · GUIDE ONLY` (optional `· MUTED` / `· LOCAL ONLY`) after ~1.5s between tool calls when no task label is pinned · all 8 keys |
| **Violet** (`#8B5CF6`) | Steering Queued | A saved `F7`/`F8`/`F9` steering item is waiting for the agent to read (`STEERING QUEUED` or `STEERING QUEUED (N)`, optional `· GUIDE ONLY` / `· MUTED` / `· LOCAL ONLY` · `F7 Text · F8 Audio · F9 Screen · F10 Pause · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Cancel · Ctrl+Shift+F10 Exit`) |
| **Cyan** (`#06B6D4`) | Typing Steering | Floating `F7` text steering popup is open (`TYPING STEERING`, optional `· PAUSED` / `· GUIDE ONLY` / `· MUTED` / `· LOCAL ONLY` · `Enter Send · Shift+Enter Newline · Esc Cancel · Shift+F10 Stop · Ctrl+Shift+F10 Exit`) — holds agent input while typing |
| **Blue** (`#3B82F6` / `#0EA5E9` / `#2563EB`) | Recording / Saving | `REC AUDIO <timer>` / `REC SCREEN <timer>` (optional `· PAUSED` and/or `· NO MIC`) · `F8/F9 Done · Shift+F10 Cancel · Ctrl+Shift+F10 Exit` with OBS-style dB meter bar (peak hold), or `SAVING CLIP...` · `Shift+F10 Cancel · Ctrl+Shift+F10 Exit` |
| **Red** (`#EF4444`) | Paused | Agent input frozen via `F10` (`PAUSED`, `PAUSED · STEERING QUEUED`, `PAUSED · N CLIPS QUEUED`, or `PAUSED · GUIDE ONLY`, optional `· MUTED` / `· LOCAL ONLY` · `F10 Resume · F7 Text · F8 Audio · F9 Screen · Shift+F8 Mute · Shift+F9 Log · Shift+F10 Stop · Ctrl+Shift+F10 Exit`) |

## Tools (22 total)

### Desktop Control (`tools/capture.py`, `tools/input.py`, `tools/sequence.py`, 10 tools)
| Tool | Purpose |
| :--- | :--- |
| `screenshot` | Capture monitor, window (`window_only=True` or `hwnd`), or zoomed `region=[x, y, w, h]` JPEG; optional `0..1000` `grid` overlay |
| `ocr_screen` | Offline Windows 11 WinRT OCR on screen/window/region returning normalized `0..1000` line boxes or tight `query` word-span matches |
| `mouse_action` | `move`, `click`, `double_click`, `right_click`, `middle_click`, `drag`, `drag_path`, `move_path` (`spline`, `polyline`, `bezier`, `arc` curves), `scroll` (V+H, `modifiers`, move-settle + click dwell, click pulse ring, settled `detect_change`, `screenshot_after`, optional `grid`) |
| `keyboard_action` | `type` (Unicode), `press` (`repeat` 1..50), `hotkey` (scan codes + pacing; supports `ctrl+-`, `ctrl++`); optional `screenshot_after` and `grid` |
| `window_action` | `list` (with `process_name`/`class_name`/`is_elevated`, shell/overlay noise filtered), `focus` (verifies foreground window and flags UIPI-blocked elevated windows), `minimize`, `maximize`, `restore`, `close` (match by `title`, `process`, or `hwnd`; optional `screenshot_after` and `grid`) |
| `clipboard_action` | `get` (read exact copied context), `set`, `paste` (set + `Ctrl+V`, or `Ctrl+V` current clipboard when `text` is empty) |
| `open_target` | Launch apps, folders, files, or URLs directly via ShellExecute |
| `inspect_ui` | Wrapper-aware deep Windows UI Automation (`0..1000` boxes, `query` filter, balanced `Document`/chrome BFS, `uia_sparse` & 0-match OCR hints) |
| `wait_for_change` | Poll for visual screen/window/region change and settle before returning; wakes immediately on pause, stop, or guidance |
| `action_sequence` | Preferred batch tool (1..15 steps, flat `op` schema, overall `timeout_sec` deadline): supports `open`, `focus` (optional polling `timeout_sec`), `maximize`/`minimize`/`restore`, mouse/curved `drag_path`/`move_path`, guarded `click_ui`/`click_text`, `type`/`press`/`hotkey`/`paste`/`clipboard_set`/`clipboard_get`, and `wait`/`wait_for_change`/`wait_for_ui`/`wait_for_text` with per-step F8/F9/F10/Shift+F10/guide-only/UIPI guards, fail-fast stop on error/`no_change` (`require_change` defaults true on `wait_for_change`/`wait_for_ui`/`wait_for_text`, false on input ops), and optional final `screenshot_after` |

### Session & Steering (`tools/session.py`, 12 tools)
| Tool | Purpose |
| :--- | :--- |
| `start_session` | Show screen border overlay and enable global `F8`/`F9`/`F10`/`Shift+F8`/`Shift+F9`/`Shift+F10`/`Ctrl+Shift+F10` hotkeys (optional `guide_only=True`, optional `task="Opening Firefox"`) |
| `stop_session` | Hide border overlay and highlights, release hotkeys, and clean read clips |
| `set_guide_only` | Toggle guide-only mode (blocks mutating mouse/keyboard/clipboard-write/launch actions) |
| `wait` | Interruptible wait (0.05–30s); wakes immediately on pause, stop/cancel, or guidance |
| `wait_for_guidance` | Block until the user finishes an audio (`.mp3`) or video+audio (`.mp4`) clip; auto-stops session on timeout |
| `ack_guidance` | Delete delivered `.mp3`/`.mp4` clips immediately after reading them via `read_file` |
| `get_status` | Strictly read-only status (never drains or deletes clips): session state, `guide_only`, border, hotkeys, monitors, active mic, recent/pending clips |
| `set_status` | Set screen border to Green (`ready`), Orange (`working`, where `detail` pins a persistent high-level task label like `"Opening Firefox"`), or hide & deactivate (`off`) |
| `set_tasks` | Show or revise the top-right click-through task checklist card with optional nested `subtasks` (active task auto-expands, collapsed tasks show `done/total`, finished steps crossed out with dimmed strikethrough, active step reflected as `i/n Task › Subtask` on the orange pill), or `clear=True` to hide it |
| `speak` | Non-blocking offline Kokoro ONNX neural TTS (with automatic Windows SAPI fallback) and bottom-center subtitle overlay; optional `voice` override |
| `highlight` | Managed click-through highlight box (`x,y,width,height` or `box=[x,y,w,h]`, `centered`, `replace`, `exclude_from_capture`, `clear=True`) with Segoe UI label |
| `set_paused` | Explicitly set pause state (same state toggled by pause hotkey) |

## Architecture

```text
src/win_computer_use_mcp/
├── config.py, state.py, _state_payloads.py, guidance_queue.py, task_list.py, tts_history.py, app.py, server.py, selftest.py
├── win32/     # dpi, geometry, input_state, send_input, keyboard, mouse, curves, windows, clipboard, launcher, _ps_worker, uia, ocr, _gdi_window, overlay, border_appearance, status_border, meter_bar, task_card, text_input_popup, tts_history_card, subtitle_bar
├── media/     # beeps, ffmpeg, screenshot, audio, video_capture, recorder, hotkeys, tts, tts_kokoro, tts_kokoro_zh
└── tools/     # _common, _mouse_exec, _labels, _sequence_schema, _sequence_targets, capture, input, sequence, session
```

## Setup & Self-Test

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe scripts\download_models.py --with-en-v1
.\.venv\Scripts\win-computer-use-test.exe
```

`scripts/download_models.py` downloads the lightweight CPU-only `kokoro-int8-multi-lang-v1_1` Mandarin+English ONNX bundle (~140 MiB archive; pass `--with-en-v1` to also download `kokoro-v1.0.int8.onnx` for the full English voice pool). No GPU or PyTorch required.

### Antigravity Plugin Setup

1. Copy `plugin/win-computer-use/` to `%USERPROFILE%\.gemini\config\plugins\win-computer-use\`.
2. If using the virtual environment above, set `"command"` in the installed `mcp_config.json` to `<repo>\.venv\Scripts\python.exe` (the repo template defaults to `"python"`).
3. Enable or toggle **Win Computer Use** in Antigravity's Plugins / Customizations panel.

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WIN_COMPUTER_USE_RECORDINGS_DIR` | `<repo>/recordings` | Where `.mp3`/`.mp4` clips are saved |
| `WIN_COMPUTER_USE_MONITOR` | `cursor` | `cursor` (default), `primary`, `all`, or monitor index (`1`, `2`, ...) |
| `WIN_COMPUTER_USE_KEY_TEXT` | `f7` | Floating text steering popup hotkey |
| `WIN_COMPUTER_USE_KEY_AUDIO` | `f8` | Audio recording hotkey |
| `WIN_COMPUTER_USE_KEY_VIDEO` | `f9` | Screen+audio recording hotkey |
| `WIN_COMPUTER_USE_KEY_PAUSE` | `f10` | Pause/resume toggle hotkey |
| `WIN_COMPUTER_USE_KEY_MUTE` | `shift+f8` | Mute/unmute TTS audio hotkey (keeps subtitles visible) |
| `WIN_COMPUTER_USE_KEY_HISTORY` | `shift+f9` | Toggle on-screen TTS speech history HUD card hotkey |
| `WIN_COMPUTER_USE_KEY_SHARE` | `ctrl+shift+f9` | Overlay Shareable/Local-only toggle hotkey (disabled & hidden by default; see `WIN_COMPUTER_USE_ENABLE_SHARE_HOTKEY`) |
| `WIN_COMPUTER_USE_ENABLE_SHARE_HOTKEY` | `0` | Enable the `Ctrl+Shift+F9` Shareable/Local-only toggle hotkey and status pill hint (`SHARE_HOTKEY_ENABLED_DEFAULT` in `config.py`) |
| `WIN_COMPUTER_USE_KEY_STOP` | `shift+f10` | Cancel current task & wait for a new recording hotkey |
| `WIN_COMPUTER_USE_KEY_EXIT` | `ctrl+shift+f10` | End the session completely (hide border, release hotkeys, stop agent) |
| `WIN_COMPUTER_USE_RECORDING_MODE` | `toggle` | `toggle` (tap once to start, tap again to stop) or `hold` (push-to-talk) |
| `WIN_COMPUTER_USE_VIDEO_FPS` | `5` | Capture FPS for video clips |
| `WIN_COMPUTER_USE_VIDEO_MAX_WIDTH` | `1280` | Max width in pixels for video clips |
| `WIN_COMPUTER_USE_SCREENSHOT_MAX_WIDTH` | `1280` | Max width in pixels for `screenshot` |
| `WIN_COMPUTER_USE_MAX_CLIPS` | `30` | Keep latest N clips (older clips auto-pruned) |
| `WIN_COMPUTER_USE_AUTO_DELETE_AFTER_READ` | `1` | Auto-delete delivered clips after read, sweep orphaned clips, and run TTL cleanup |
| `WIN_COMPUTER_USE_AUTO_DELETE_GRACE_SEC` | `10.0` | Grace period before fallback auto-cleanup on later tool calls |
| `WIN_COMPUTER_USE_AUTO_DELETE_DELIVERED_TTL_SEC` | `45.0` | Seconds before background watchdog deletes delivered clips (`0` disables); clips longer than 30s auto-extend TTL up to `min(600s, duration + 60s)` |
| `WIN_COMPUTER_USE_BORDER_OVERLAY` | `1` | Enable click-through screen border status overlay during sessions |
| `WIN_COMPUTER_USE_BORDER_EXCLUDE_CAPTURE` | `0` | Default to Shareable overlays (`0`, visible on screen share with automatic AI Capture Shield) or start in Local-only mode (`1`, `WDA_EXCLUDEFROMCAPTURE`) |
| `WIN_COMPUTER_USE_SUBTITLES` | `1` | Show bottom-center click-through TTS subtitle overlay above the taskbar |
| `WIN_COMPUTER_USE_SUBTITLE_LINGER_SEC` | `2.0` | Seconds the subtitle stays visible after TTS playback finishes |
| `WIN_COMPUTER_USE_TTS_BACKEND` | `auto` | `auto` (Kokoro ONNX if available, else SAPI), `kokoro`, or `sapi` |
| `WIN_COMPUTER_USE_TTS_VOICE` | `am_santa` | Default Kokoro ONNX English voice name (e.g. `am_santa`, `am_michael`, `am_fenrir`, `bm_george`, `af_heart`) |
| `WIN_COMPUTER_USE_TTS_ZH_VOICE` | `zf_072` | Default Kokoro v1.1-zh Mandarin voice name (`zf_001`..`zf_099`, `zm_009`..`zm_100`, or numeric `sid`) |
| `WIN_COMPUTER_USE_TTS_LANG` | `en-us` | Default Kokoro phonemizer language (`en-us`, `en-gb`, etc.) |
| `WIN_COMPUTER_USE_TTS_MODEL_DIR` | `<repo>/models/kokoro` | Directory containing `kokoro-v1.0.int8.onnx` (or fp16/fp32) and `voices-v1.0.bin` |
| `WIN_COMPUTER_USE_TTS_ZH_MODEL_DIR` | `<repo>/models/kokoro-int8-multi-lang-v1_1` | Directory containing `kokoro-int8-multi-lang-v1_1` (`model.int8.onnx`, `voices.bin`, `tokens.txt`, `lexicon-zh.txt`, optional `lexicon-us-en.txt`) |
| `WIN_COMPUTER_USE_CLICK_FEEDBACK` | `1` | Show brief click-through pulse ring on mouse clicks |
| `WIN_COMPUTER_USE_SILENCE_THRESHOLD_DB` | `-50.0` | Peak dBFS threshold below which recordings are flagged `audio_silent` |
| `WIN_COMPUTER_USE_WORKING_HOLD_SEC` | `1.5` | Seconds the automatic action label lingers on the Orange badge before switching to `THINKING` (or back to the pinned task label) |
| `WIN_COMPUTER_USE_AUTO_START_ON_BOOT` | `0` | Set `1` to show border & hook hotkeys immediately on Antigravity launch |
| `WIN_COMPUTER_USE_SESSION_IDLE_TIMEOUT_SEC` | `90` | Auto-stop idle finished/ready/stopped session after N seconds (`0` disables auto-stop) |
| `WIN_COMPUTER_USE_SESSION_WORKING_IDLE_TIMEOUT_SEC` | `1800` | Safety-cap auto-stop for working sessions with no unfinished tasks after N seconds (`0` disables) |
| `WIN_COMPUTER_USE_PREWARM_WORKERS` | `1` | Pre-warm background UIA and WinRT OCR PowerShell workers on session start (`0` disables) |
| `WIN_COMPUTER_USE_MIN_HOLD_SEC` | `0.25` | Minimum key hold duration before saving |
| `WIN_COMPUTER_USE_MAX_AUDIO_SEC` | `1800` | Max `F8` audio recording duration in seconds before cleanly auto-saving (`0` disables) |
| `WIN_COMPUTER_USE_MAX_VIDEO_SEC` | `600` | Max `F9` screen+audio recording duration in seconds before cleanly auto-saving (`0` disables) |
| `WIN_COMPUTER_USE_SWALLOW_HOTKEYS` | `1` | Intercept hotkeys so focused apps don't receive them |
| `WIN_COMPUTER_USE_DISABLE_HOTKEYS` | `0` | Set `1` to disable global keyboard hook (used in tests) |
| `WIN_COMPUTER_USE_AUDIO_DEVICE` | *(default mic)* | Optional `sounddevice` input device index or name |
| `WIN_COMPUTER_USE_BEEPS` | `1` | Subtle audio feedback beeps on record start/stop/pause/silent_warning |
| `WIN_COMPUTER_USE_FFMPEG_PATH` | *(auto)* | Custom path to `ffmpeg.exe` |
