"""Schema, constants, and up-front validation for `action_sequence` steps."""

from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ._mouse_exec import PathSpec, validate_path_params

MAX_SEQUENCE_STEPS = 15
DEFAULT_SEQUENCE_TIMEOUT_SEC = 30.0
MIN_SEQUENCE_TIMEOUT_SEC = 0.1
MAX_SEQUENCE_TIMEOUT_SEC = 120.0
MAX_WAIT_STEP_SEC = 30.0
NON_MUTATING_OPS = frozenset(
    {"focus", "clipboard_get", "wait", "wait_for_change", "wait_for_ui", "wait_for_text"}
)
WAIT_OPS = frozenset({"wait", "wait_for_change", "wait_for_ui", "wait_for_text"})
REQUIRE_CHANGE_DEFAULT_OPS = frozenset({"wait_for_change", "wait_for_ui", "wait_for_text"})
MOUSE_OPS = frozenset(
    {"move", "click", "double_click", "right_click", "middle_click", "drag", "drag_path", "move_path", "scroll"}
)

StepOp = Literal[
    "click",
    "double_click",
    "right_click",
    "middle_click",
    "move",
    "drag",
    "drag_path",
    "move_path",
    "scroll",
    "click_ui",
    "click_text",
    "type",
    "press",
    "hotkey",
    "paste",
    "clipboard_set",
    "clipboard_get",
    "open",
    "focus",
    "maximize",
    "minimize",
    "restore",
    "wait",
    "wait_for_change",
    "wait_for_ui",
    "wait_for_text",
]


class ActionStep(BaseModel):
    """Single step in an `action_sequence` batch (flat `op` schema)."""

    model_config = ConfigDict(extra="forbid")

    op: StepOp = Field(description="Operation to execute for this step.")
    # Mouse fields (0..1000 normalized coords)
    x: float | None = Field(default=None, description="Start/target X in 0..1000 monitor-normalized coords (arc center X for curve='arc').")
    y: float | None = Field(default=None, description="Start/target Y in 0..1000 monitor-normalized coords (arc center Y for curve='arc').")
    x2: float | None = Field(default=None, description="End X for straight drag (0..1000 normalized).")
    y2: float | None = Field(default=None, description="End Y for straight drag (0..1000 normalized).")
    points: list[list[float]] | None = Field(
        default=None,
        description="List of [x, y] waypoints/control points (0..1000) for drag_path/move_path with spline, polyline, or bezier.",
    )
    curve: Literal["spline", "polyline", "bezier", "arc"] = Field(
        default="spline",
        description="Path curve mode: 'spline' (Catmull-Rom through points), 'polyline', 'bezier', or 'arc' (circle/ellipse).",
    )
    closed: bool = Field(default=False, description="Close spline, polyline, or bezier path back to the first point.")
    radius: float | None = Field(
        default=None,
        description="Arc horizontal/circle radius in 0..1000 units; when radius_y is omitted, scales by min(width, height) for a round circle.",
    )
    radius_y: float | None = Field(default=None, description="Optional vertical radius (0..1000) to draw an ellipse instead of a circle.")
    start_angle: float = Field(default=0.0, description="Arc start angle in degrees (0=right, 90=down).")
    end_angle: float = Field(default=360.0, description="Arc end angle in degrees (positive sweep is clockwise).")
    steps: int | None = Field(default=None, description="Optional sample count (>=2) along the curve; auto-scaled when omitted.")
    scroll_delta: int = Field(default=0, description="Vertical scroll ticks (negative=down, positive=up) for op='scroll'.")
    scroll_x: int = Field(default=0, description="Horizontal scroll ticks (negative=left, positive=right) for op='scroll'.")
    modifiers: list[str] | None = Field(default=None, description="Optional modifier keys held during mouse ops (e.g. ['ctrl'], ['shift']).")
    duration_ms: int | None = Field(default=None, description="Stroke duration in ms (defaults: 180 drag, 400 drag_path/move_path).")
    # UIA / OCR target fields
    query: str = Field(default="", description="Text or control name query for click_ui, click_text, wait_for_ui, or wait_for_text.")
    control_type: str = Field(default="", description="Optional UIA control type filter (e.g. 'Button', 'Edit') for click_ui/wait_for_ui.")
    exact: bool | None = Field(default=None, description="Exact match override (defaults true for click_ui/click_text, false for wait_for_ui/wait_for_text).")
    button: Literal["left", "right", "middle"] = Field(default="left", description="Mouse button for drag, drag_path, click_ui, or click_text.")
    clicks: int = Field(default=1, description="Click count (1 or 2) for click_ui or click_text.")
    # Keyboard / clipboard / launcher fields
    text: str = Field(default="", description="Text for op='type', 'paste' (omit to send Ctrl+V), or 'clipboard_set'.")
    keys: str = Field(default="", description="Key name for op='press' or chord (e.g. 'ctrl+l', 'ctrl+c') for op='hotkey'.")
    repeat: int = Field(default=1, description="Repeat count (1..50) for op='press'.")
    max_chars: int = Field(default=20000, description="Max characters to read for op='clipboard_get' (default 20000).")
    target: str = Field(default="", description="App, file, folder, or URL to launch for op='open'.")
    args: str = Field(default="", description="Optional arguments string for op='open'.")
    # Window focus / manage fields
    title: str = Field(default="", description="Window title substring for focus/maximize/minimize/restore.")
    process: str = Field(default="", description="Process name (e.g. 'chrome.exe') for focus/maximize/minimize/restore.")
    hwnd: int | None = Field(default=None, description="Explicit window handle for focus/maximize/minimize/restore or scoped capture/UIA/OCR.")
    # Timing & visual assertion fields
    seconds: float = Field(default=0.5, description="Fixed delay duration in seconds for op='wait' (0..30s).")
    timeout_sec: float | None = Field(
        default=None,
        description="Per-step timeout for wait_for_change/wait_for_ui/wait_for_text, or optional polling timeout for op='focus' (e.g. right after op='open').",
    )
    threshold: float = 0.005
    settle_ms: int = 250
    region: list[float] | None = None
    window_only: bool | None = Field(default=None, description="Scope OCR/change checks to the active/target window when true.")
    monitor: str | None = Field(default=None, description="Monitor selector ('active', 'primary', 'all', or '1'/'2'/...).")
    end_monitor: str | None = Field(default=None, description="Optional target monitor selector for cross-monitor drag.")
    require_change: bool | None = Field(
        default=None,
        description="Abort sequence if screen does not change (defaults true on wait_for_change/wait_for_ui/wait_for_text).",
    )
    delay_after_ms: int | None = Field(default=None, description="Optional pause in ms after this step (overrides op-aware default).")

    def to_path_spec(self) -> PathSpec:
        """Build a grouped `PathSpec` for `_mouse_exec` helpers."""
        return PathSpec(
            points=self.points,
            curve=self.curve,
            closed=self.closed,
            radius=self.radius,
            radius_y=self.radius_y,
            start_angle=self.start_angle,
            end_angle=self.end_angle,
            steps=self.steps,
        )


def validate_steps(steps: list[ActionStep]) -> str | None:
    """Validate all sequence steps up front before executing any action."""
    if not steps:
        return "steps must contain at least 1 step"
    if len(steps) > MAX_SEQUENCE_STEPS:
        return f"steps must contain at most {MAX_SEQUENCE_STEPS} steps (got {len(steps)})"

    for idx, step in enumerate(steps):
        if step.op == "move":
            if step.x is None or step.y is None:
                return f"step {idx} (move): x and y are required"
        elif step.op == "drag":
            if step.x is None or step.y is None or step.x2 is None or step.y2 is None:
                return f"step {idx} (drag): x, y, x2, and y2 are required"
        elif step.op in ("drag_path", "move_path"):
            path_err = validate_path_params(
                path=step.to_path_spec(),
                x=step.x,
                y=step.y,
                button=step.button,
                duration_ms=step.duration_ms,
            )
            if path_err is not None:
                return f"step {idx} ({step.op}): {path_err}"
        elif step.op in ("click", "double_click", "right_click", "middle_click"):
            if (step.x is None) != (step.y is None):
                return f"step {idx} ({step.op}): both x and y must be provided together"
        elif step.op in ("click_ui", "click_text"):
            if not step.query.strip():
                return f"step {idx} ({step.op}): query is required"
            if step.clicks not in (1, 2):
                return f"step {idx} ({step.op}): clicks must be 1 or 2"
        elif step.op in ("wait_for_ui", "wait_for_text"):
            if not step.query.strip():
                return f"step {idx} ({step.op}): query is required"
        elif step.op in ("press", "hotkey"):
            if not step.keys:
                return f"step {idx} ({step.op}): keys is required"
        elif step.op == "type":
            if not step.text:
                return f"step {idx} (type): text is required"
        elif step.op == "open":
            if not step.target.strip():
                return f"step {idx} (open): target is required"
        elif step.op == "clipboard_get":
            if int(step.max_chars) < 1:
                return f"step {idx} (clipboard_get): max_chars must be >= 1"
        elif step.op == "wait":
            if not math.isfinite(float(step.seconds)) or float(step.seconds) < 0:
                return f"step {idx} (wait): seconds must be a finite non-negative number"
        elif step.op == "focus" and not step.title and not step.process and step.hwnd is None:
            return f"step {idx} (focus): one of title, process, or hwnd is required"
    return None
