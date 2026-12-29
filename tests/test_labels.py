"""Tests for human-readable, privacy-safe status border action labels."""

from __future__ import annotations

from win_computer_use_mcp.tools._labels import (
    label_capture_action,
    label_clipboard_action,
    label_highlight,
    label_keyboard_action,
    label_mouse_action,
    label_open_target,
    label_sequence_step,
    label_window_action,
)
from win_computer_use_mcp.tools.sequence import ActionStep


def test_label_open_target_formats_apps_urls_settings_and_paths() -> None:
    assert label_open_target("firefox.exe") == "Opening Firefox"
    assert label_open_target(r"C:\Program Files\Mozilla Firefox\firefox.exe") == "Opening Firefox"
    assert label_open_target("https://www.github.com/org/repo") == "Opening github.com"
    assert label_open_target("ms-settings:display") == "Opening Settings (display)"
    assert label_open_target("ms-settings:") == "Opening Windows Settings"
    assert label_open_target(r"C:\Users\Alice\Documents\Notes") == "Opening Notes"
    assert label_open_target("") == "Opening app"


def test_label_window_mouse_keyboard_clipboard_and_capture() -> None:
    assert label_window_action("focus", process="chrome.exe") == "Focusing Chrome"
    assert label_window_action("close", title="Untitled - Notepad") == "Closing Untitled - Notepad"
    assert label_window_action("minimize") == "Minimizing window"

    assert label_mouse_action("click") == "Clicking"
    assert label_mouse_action("double_click") == "Double-clicking"
    assert label_mouse_action("right_click") == "Right-clicking"
    assert label_mouse_action("middle_click") == "Middle-clicking"
    assert label_mouse_action("move") == "Moving cursor"
    assert label_mouse_action("drag") == "Dragging"
    assert label_mouse_action("drag_path") == "Drawing curve"
    assert label_mouse_action("drag_path", curve="spline") == "Drawing curve"
    assert label_mouse_action("drag_path", curve="bezier") == "Drawing curve"
    assert label_mouse_action("drag_path", curve="polyline") == "Drawing path"
    assert label_mouse_action("drag_path", curve="arc") == "Drawing arc"
    assert label_mouse_action("move_path") == "Moving along curve"
    assert label_mouse_action("scroll", scroll_delta=-3) == "Scrolling down"
    assert label_mouse_action("scroll", scroll_delta=3) == "Scrolling up"
    assert label_mouse_action("scroll", scroll_x=2) == "Scrolling right"
    assert label_mouse_action("scroll", scroll_x=-2) == "Scrolling left"
    assert label_mouse_action("scroll") == "Scrolling"

    assert label_keyboard_action("type") == "Typing text"
    assert label_keyboard_action("hotkey", keys="ctrl++") == "Hotkey Ctrl++"
    assert label_keyboard_action("hotkey", keys="ctrl+-") == "Hotkey Ctrl+-"
    assert label_keyboard_action("hotkey", keys="ctrl+shift+t") == "Hotkey Ctrl+Shift+T"
    assert label_keyboard_action("press", keys="enter", repeat=1) == "Pressing Enter"
    assert label_keyboard_action("press", keys="enter", repeat=3) == "Pressing Enter x3"

    assert label_clipboard_action("paste") == "Pasting text"
    assert label_clipboard_action("set") == "Copying to clipboard"
    assert label_clipboard_action("get") == "Reading clipboard"

    assert label_capture_action("screenshot") == "Taking screenshot"
    assert label_capture_action("screenshot", window_only=True) == "Capturing window"
    assert label_capture_action("screenshot", region=[0, 0, 100, 100]) == "Zooming in"
    assert label_capture_action("ocr", query="Settings") == 'Finding "Settings"'
    assert label_capture_action("ocr") == "Reading screen text"
    assert label_capture_action("uia", query="Save") == 'Finding UI "Save"'
    assert label_capture_action("uia") == "Inspecting UI"
    assert label_capture_action("wait_for_change") == "Waiting for screen update"

    assert label_highlight("Submit button") == 'Highlighting "Submit button"'
    assert label_highlight("") == "Highlighting target"


def test_label_sequence_step_readable_and_private() -> None:
    assert label_sequence_step(0, 4, ActionStep(op="focus", process="firefox.exe")) == "1/4 Focusing Firefox"
    assert label_sequence_step(1, 4, ActionStep(op="click_ui", query="Settings")) == '2/4 Clicking "Settings"'
    assert label_sequence_step(1, 4, ActionStep(op="click_text", query="Save")) == '2/4 Clicking "Save"'
    assert label_sequence_step(2, 4, ActionStep(op="type", text="super-secret-password")) == "3/4 Typing text"
    assert label_sequence_step(3, 4, ActionStep(op="wait_for_text", query="Saved")) == '4/4 Waiting for "Saved"'
    assert label_sequence_step(0, 1, ActionStep(op="paste", text="private-token")) == "1/1 Pasting text"
    assert label_sequence_step(0, 1, ActionStep(op="hotkey", keys="ctrl+t")) == "1/1 Hotkey Ctrl+T"
    assert (
        label_sequence_step(0, 1, ActionStep(op="drag_path", curve="arc", x=500, y=500, radius=100))
        == "1/1 Drawing arc"
    )
    assert (
        label_sequence_step(0, 1, ActionStep(op="drag_path", curve="polyline", points=[[0, 0], [10, 10]]))
        == "1/1 Drawing path"
    )
    assert label_sequence_step(0, 3, ActionStep(op="open", target="notepad.exe")) == "1/3 Opening Notepad"
    assert label_sequence_step(1, 3, ActionStep(op="maximize", process="notepad.exe")) == "2/3 Maximizing Notepad"
    assert label_sequence_step(1, 3, ActionStep(op="minimize")) == "2/3 Minimizing window"
    assert label_sequence_step(1, 3, ActionStep(op="restore", title="Notes")) == "2/3 Restoring Notes"
    assert label_sequence_step(2, 3, ActionStep(op="clipboard_get")) == "3/3 Reading clipboard"
