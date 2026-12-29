"""Guarded semantic target and focus ops (`click_ui`, `click_text`, `focus`, `wait_for_ui`, `wait_for_text`) for `action_sequence`."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from ..app import AppContext
from ..media import thumbnail_diff
from ..win32 import SendInputError
from ._common import MouseOps
from ._mouse_exec import move_and_settle


def _candidate_summary(elements: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    return [
        {
            "type": el.get("type", ""),
            "name": el.get("name", ""),
            "center": el.get("center"),
            "rect_normalized": el.get("rect_normalized"),
        }
        for el in elements[:limit]
    ]


def _ocr_candidate_summary(matches: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
    return [
        {
            "text": m.get("text", ""),
            "line": m.get("line", ""),
            "center": m.get("center"),
            "rect_normalized": m.get("rect_normalized"),
        }
        for m in matches[:limit]
    ]


def _same_or_owned(
    hwnd: int,
    expected_hwnd: int,
    is_same_or_owned_fn: Callable[[int, int], bool] | None,
) -> bool:
    if hwnd == expected_hwnd:
        return True
    return is_same_or_owned_fn is not None and bool(is_same_or_owned_fn(hwnd, expected_hwnd))


def run_click_ui(
    app: AppContext,
    step: Any,
    idx: int,
    *,
    eff_mon: str,
    eff_hwnd: int | None,
    expected_hwnd: int,
    ops: MouseOps,
    get_fg_hwnd: Callable[[], int],
    get_root_at_point: Callable[[int, int], int],
    is_uipi_blocked_fn: Callable[[int], bool] | None = None,
    is_same_or_owned_fn: Callable[[int, int], bool] | None = None,
) -> tuple[dict[str, Any], str | None, dict[str, Any] | None]:
    """Locate a unique, enabled, unoccluded interactive UIA control and click it via SendInput."""
    step_res: dict[str, Any] = {"index": idx, "op": "click_ui", "ok": True, "query": step.query}

    # 1) Foreground drift guard
    if expected_hwnd > 0:
        cur_fg = int(get_fg_hwnd() or 0)
        if cur_fg > 0 and not _same_or_owned(cur_fg, expected_hwnd, is_same_or_owned_fn):
            step_res["ok"] = False
            step_res["error"] = "Foreground window changed before click_ui"
            step_res["expected_hwnd"] = expected_hwnd
            step_res["actual_hwnd"] = cur_fg
            return step_res, "focus_changed", None

    target_hwnd = int(eff_hwnd or 0) or (expected_hwnd if expected_hwnd > 0 else 0)
    exact = True if step.exact is None else bool(step.exact)

    # 2) Scoped UIA query (enabled interactive controls only)
    res = app.uia.inspect(
        monitor=eff_mon,
        hwnd=target_hwnd or None,
        max_depth=10,
        max_elements=25,
        interactive_only=True,
        query=step.query,
        exact=exact,
        control_type=step.control_type,
        enabled_only=True,
        include_screen_center=True,
    )
    if not res.get("ok"):
        step_res["ok"] = False
        step_res["error"] = res.get("error", "UIA inspect failed")
        return step_res, "step_error", None

    elements = list(res.get("elements") or [])
    if len(elements) == 0:
        step_res["ok"] = False
        step_res["error"] = f"No enabled interactive UIA control matched {step.query!r}"
        return step_res, "target_not_found", None
    if len(elements) > 1:
        step_res["ok"] = False
        step_res["error"] = f"Ambiguous UIA target {step.query!r} ({len(elements)} matches)"
        step_res["candidates"] = _candidate_summary(elements)
        return step_res, "ambiguous_target", None

    el = elements[0]
    cx, cy = (float(el["center"][0]), float(el["center"][1]))
    sc = el.get("screen_center")
    if isinstance(sc, (list, tuple)) and len(sc) == 2:
        px, py = int(sc[0]), int(sc[1])
    else:
        mon = ops.resolve_monitor(eff_mon)
        px, py = ops.normalized_to_screen(cx, cy, mon)

    # 3) WindowFromPoint occlusion check
    resolved_hwnd = target_hwnd or int(res.get("hwnd") or 0)
    top_hwnd = int(get_root_at_point(px, py) or 0)
    if resolved_hwnd > 0 and top_hwnd > 0 and not _same_or_owned(top_hwnd, resolved_hwnd, is_same_or_owned_fn):
        step_res["ok"] = False
        step_res["error"] = "Target UIA control is occluded by another window"
        step_res["target_hwnd"] = resolved_hwnd
        step_res["occluding_hwnd"] = top_hwnd
        return step_res, "target_occluded", None

    # 4) UIPI elevation guard for target window under pointer
    check_hwnd = top_hwnd or resolved_hwnd
    if is_uipi_blocked_fn is not None and check_hwnd > 0 and is_uipi_blocked_fn(check_hwnd):
        step_res["ok"] = False
        step_res["uipi_blocked"] = True
        step_res["hwnd"] = check_hwnd
        step_res["error"] = (
            "Target UIA control belongs to an elevated window (blocked by Windows UIPI)"
        )
        return step_res, "elevated_window_uipi", None

    # 5) Post-scan interrupt / guide-only re-check right before clicking
    blocked = app.state.guard_action(mutating=True)
    if blocked is not None:
        return step_res, None, blocked

    try:
        move_and_settle(ops, px, py)
        if app.config.click_feedback:
            ops.show_click_pulse(px, py, button=step.button)
        ops.mouse_click(step.button, clicks=step.clicks, modifiers=step.modifiers)
    except SendInputError as exc:
        step_res["ok"] = False
        step_res["error"] = str(exc)
        step_res["uipi_blocked"] = exc.uipi_blocked
        step_res["winerror"] = exc.winerror
        return step_res, ("elevated_window_uipi" if exc.uipi_blocked else "send_input_failed"), None

    step_res["matched_name"] = el.get("name", "")
    step_res["matched_type"] = el.get("type", "")
    step_res["normalized_pos"] = {"x": cx, "y": cy}
    step_res["screen_pos"] = {"x": px, "y": py}
    return step_res, None, None


def run_click_text(
    app: AppContext,
    step: Any,
    idx: int,
    *,
    eff_mon: str,
    eff_hwnd: int | None,
    eff_win_only: bool,
    expected_hwnd: int,
    ops: MouseOps,
    get_fg_hwnd: Callable[[], int],
    get_root_at_point: Callable[[int, int], int],
    is_uipi_blocked_fn: Callable[[int], bool] | None = None,
    is_same_or_owned_fn: Callable[[int, int], bool] | None = None,
) -> tuple[dict[str, Any], str | None, dict[str, Any] | None]:
    """Locate a unique, unoccluded visible text match via fresh WinRT OCR and click it."""
    step_res: dict[str, Any] = {"index": idx, "op": "click_text", "ok": True, "query": step.query}

    # 1) Foreground drift guard
    if expected_hwnd > 0:
        cur_fg = int(get_fg_hwnd() or 0)
        if cur_fg > 0 and not _same_or_owned(cur_fg, expected_hwnd, is_same_or_owned_fn):
            step_res["ok"] = False
            step_res["error"] = "Foreground window changed before click_text"
            step_res["expected_hwnd"] = expected_hwnd
            step_res["actual_hwnd"] = cur_fg
            return step_res, "focus_changed", None

    target_hwnd = int(eff_hwnd or 0) or (expected_hwnd if expected_hwnd > 0 else 0)
    win_only = True if (step.window_only is None and step.region is None) else eff_win_only
    exact = True if step.exact is None else bool(step.exact)

    # 2) Fresh OCR scan right before clicking
    res = app.ocr.ocr_capture(
        monitor=eff_mon,
        hwnd=target_hwnd or None,
        window_only=win_only,
        region=step.region,
        query=step.query,
        exact=exact,
        max_results=20,
        include_screen_center=True,
    )
    if not res.get("ok"):
        step_res["ok"] = False
        step_res["error"] = res.get("error", "OCR failed")
        return step_res, "step_error", None

    matches = list(res.get("matches") or [])
    if len(matches) == 0:
        step_res["ok"] = False
        step_res["error"] = f"No visible text matched {step.query!r}"
        return step_res, "target_not_found", None
    if len(matches) > 1:
        step_res["ok"] = False
        step_res["error"] = f"Ambiguous text target {step.query!r} ({len(matches)} matches)"
        step_res["candidates"] = _ocr_candidate_summary(matches)
        return step_res, "ambiguous_target", None

    match = matches[0]
    cx, cy = (float(match["center"][0]), float(match["center"][1]))
    sc = match.get("screen_center")
    if isinstance(sc, (list, tuple)) and len(sc) == 2:
        px, py = int(sc[0]), int(sc[1])
    else:
        mon = ops.resolve_monitor(eff_mon)
        px, py = ops.normalized_to_screen(cx, cy, mon)

    # 3) WindowFromPoint occlusion check
    resolved_hwnd = target_hwnd or int(res.get("hwnd") or 0)
    top_hwnd = int(get_root_at_point(px, py) or 0)
    if resolved_hwnd > 0 and top_hwnd > 0 and not _same_or_owned(top_hwnd, resolved_hwnd, is_same_or_owned_fn):
        step_res["ok"] = False
        step_res["error"] = "Target text is occluded by another window"
        step_res["target_hwnd"] = resolved_hwnd
        step_res["occluding_hwnd"] = top_hwnd
        return step_res, "target_occluded", None

    # 4) UIPI elevation guard for target window under pointer
    check_hwnd = top_hwnd or resolved_hwnd
    if is_uipi_blocked_fn is not None and check_hwnd > 0 and is_uipi_blocked_fn(check_hwnd):
        step_res["ok"] = False
        step_res["uipi_blocked"] = True
        step_res["hwnd"] = check_hwnd
        step_res["error"] = (
            "Target text belongs to an elevated window (blocked by Windows UIPI)"
        )
        return step_res, "elevated_window_uipi", None

    # 5) Post-scan interrupt / guide-only re-check right before clicking
    blocked = app.state.guard_action(mutating=True)
    if blocked is not None:
        return step_res, None, blocked

    try:
        move_and_settle(ops, px, py)
        if app.config.click_feedback:
            ops.show_click_pulse(px, py, button=step.button)
        ops.mouse_click(step.button, clicks=step.clicks, modifiers=step.modifiers)
    except SendInputError as exc:
        step_res["ok"] = False
        step_res["error"] = str(exc)
        step_res["uipi_blocked"] = exc.uipi_blocked
        step_res["winerror"] = exc.winerror
        return step_res, ("elevated_window_uipi" if exc.uipi_blocked else "send_input_failed"), None

    step_res["matched_text"] = match.get("text", "")
    step_res["matched_line"] = match.get("line", "")
    step_res["normalized_pos"] = {"x": cx, "y": cy}
    step_res["screen_pos"] = {"x": px, "y": py}
    return step_res, None, None


def run_wait_for_ui(
    app: AppContext,
    step: Any,
    idx: int,
    *,
    eff_mon: str,
    eff_hwnd: int | None,
    eff_require_change: bool,
    max_deadline: float | None = None,
) -> tuple[dict[str, Any], str | None, dict[str, Any] | None]:
    """Poll UIA until a matching control appears or timeout expires (read-only)."""
    start = time.monotonic()
    timeout = max(0.2, min(30.0, float(step.timeout_sec if step.timeout_sec is not None else 5.0)))
    step_deadline = start + timeout
    eff_deadline = min(step_deadline, max_deadline) if max_deadline is not None else step_deadline
    exact = False if step.exact is None else bool(step.exact)
    attempts = 0
    step_res: dict[str, Any] = {"index": idx, "op": "wait_for_ui", "ok": True, "query": step.query}

    while True:
        attempts += 1
        res = app.uia.inspect(
            monitor=eff_mon,
            hwnd=eff_hwnd,
            max_depth=10,
            max_elements=25,
            interactive_only=False,
            query=step.query,
            exact=exact,
            control_type=step.control_type,
            enabled_only=False,
        )
        if not res.get("ok"):
            step_res["ok"] = False
            step_res["error"] = res.get("error", "UIA inspect failed")
            step_res["attempts"] = attempts
            return step_res, "step_error", None

        elements = list(res.get("elements") or [])
        if elements:
            step_res["found"] = True
            step_res["count"] = len(elements)
            step_res["element"] = elements[0]
            step_res["attempts"] = attempts
            step_res["elapsed_sec"] = round(time.monotonic() - start, 3)
            return step_res, None, None

        remaining = eff_deadline - time.monotonic()
        if remaining <= 0:
            break

        wait_res = app.state.interruptible_wait(min(0.2, remaining))
        if wait_res.get("status") != "completed":
            return step_res, None, wait_res

    step_res["found"] = False
    step_res["count"] = 0
    step_res["attempts"] = attempts
    step_res["elapsed_sec"] = round(time.monotonic() - start, 3)
    if max_deadline is not None and max_deadline < step_deadline and time.monotonic() >= max_deadline:
        step_res["ok"] = False
        step_res["error"] = "Sequence overall timeout reached"
        return step_res, "sequence_timeout", None
    if eff_require_change:
        step_res["ok"] = False
        return step_res, "target_not_found", None
    return step_res, None, None


def _try_thumb(
    resolve_rect_fn: Callable[..., Any],
    grab_thumb_fn: Callable[..., Any],
    *,
    monitor: str,
    hwnd: int | None,
    window_only: bool,
    region: list[float] | None,
) -> Any:
    try:
        _, rect, _ = resolve_rect_fn(
            monitor=monitor, hwnd=hwnd, window_only=window_only, region=region
        )
        return grab_thumb_fn(rect)
    except Exception:
        return None


def run_wait_for_text(
    app: AppContext,
    step: Any,
    idx: int,
    *,
    eff_mon: str,
    eff_hwnd: int | None,
    eff_win_only: bool,
    eff_require_change: bool,
    resolve_rect_fn: Callable[..., Any],
    grab_thumb_fn: Callable[..., Any],
    max_deadline: float | None = None,
) -> tuple[dict[str, Any], str | None, dict[str, Any] | None]:
    """Wait until OCR detects `query` text using change-gated re-scans (read-only)."""
    start = time.monotonic()
    timeout = max(0.2, min(30.0, float(step.timeout_sec if step.timeout_sec is not None else 5.0)))
    step_deadline = start + timeout
    eff_deadline = min(step_deadline, max_deadline) if max_deadline is not None else step_deadline
    exact = False if step.exact is None else bool(step.exact)
    win_only = True if (step.window_only is None and step.region is None) else eff_win_only
    step_res: dict[str, Any] = {"index": idx, "op": "wait_for_text", "ok": True, "query": step.query}

    ocr_runs = 0

    def _scan() -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        nonlocal ocr_runs
        ocr_runs += 1
        res = app.ocr.ocr_capture(
            monitor=eff_mon,
            hwnd=eff_hwnd,
            window_only=win_only,
            region=step.region,
            query=step.query,
            exact=exact,
            max_results=20,
        )
        if not res.get("ok"):
            return None, res
        return res, None

    res, err = _scan()
    last_ocr_at = time.monotonic()
    if err is not None:
        step_res["ok"] = False
        step_res["error"] = err.get("error", "OCR failed")
        step_res["ocr_runs"] = ocr_runs
        return step_res, "step_error", None

    matches = list((res or {}).get("matches") or [])
    if matches:
        step_res["found"] = True
        step_res["count"] = len(matches)
        step_res["match"] = matches[0]
        step_res["ocr_runs"] = ocr_runs
        step_res["elapsed_sec"] = round(time.monotonic() - start, 3)
        return step_res, None, None

    last_thumb = _try_thumb(
        resolve_rect_fn,
        grab_thumb_fn,
        monitor=eff_mon,
        hwnd=eff_hwnd,
        window_only=win_only,
        region=step.region,
    )

    while True:
        remaining = eff_deadline - time.monotonic()
        if remaining <= 0:
            break
        wait_res = app.state.interruptible_wait(min(0.15, remaining))
        if wait_res.get("status") != "completed":
            return step_res, None, wait_res

        now = time.monotonic()
        should_ocr = (now - last_ocr_at) >= 1.0
        if last_thumb is not None:
            cur_thumb = _try_thumb(
                resolve_rect_fn,
                grab_thumb_fn,
                monitor=eff_mon,
                hwnd=eff_hwnd,
                window_only=win_only,
                region=step.region,
            )
            if cur_thumb is not None and thumbnail_diff(last_thumb, cur_thumb) >= 0.002:
                should_ocr = True
                last_thumb = cur_thumb
        else:
            should_ocr = True

        if not should_ocr:
            continue

        res, err = _scan()
        last_ocr_at = time.monotonic()
        if err is not None:
            step_res["ok"] = False
            step_res["error"] = err.get("error", "OCR failed")
            step_res["ocr_runs"] = ocr_runs
            return step_res, "step_error", None

        matches = list((res or {}).get("matches") or [])
        if matches:
            step_res["found"] = True
            step_res["count"] = len(matches)
            step_res["match"] = matches[0]
            step_res["ocr_runs"] = ocr_runs
            step_res["elapsed_sec"] = round(time.monotonic() - start, 3)
            return step_res, None, None

    step_res["found"] = False
    step_res["count"] = 0
    step_res["ocr_runs"] = ocr_runs
    step_res["elapsed_sec"] = round(time.monotonic() - start, 3)
    if max_deadline is not None and max_deadline < step_deadline and time.monotonic() >= max_deadline:
        step_res["ok"] = False
        step_res["error"] = "Sequence overall timeout reached"
        return step_res, "sequence_timeout", None
    if eff_require_change:
        step_res["ok"] = False
        return step_res, "target_not_found", None
    return step_res, None, None


def run_focus_step(
    app: AppContext,
    step: Any,
    idx: int,
    *,
    window_op_fn: Callable[..., dict[str, Any]],
    max_deadline: float | None = None,
) -> tuple[dict[str, Any], int | None, str | None, dict[str, Any] | None]:
    """Focus a window once, or poll up to `step.timeout_sec` when positive (read-only)."""
    step_res: dict[str, Any] = {"index": idx, "op": "focus", "ok": True}
    use_polling = step.timeout_sec is not None and float(step.timeout_sec) > 0.0

    if not use_polling:
        res = window_op_fn(
            action="focus",
            hwnd=step.hwnd,
            title=step.title,
            process=step.process,
        )
        step_res.update(res)
        if not res.get("ok"):
            step_res["ok"] = False
            if res.get("uipi_blocked"):
                return step_res, None, "elevated_window_uipi", None
            return step_res, None, "step_error", None
        win_info = res.get("window")
        new_hwnd = int(win_info["hwnd"]) if isinstance(win_info, dict) and win_info.get("hwnd") else None
        return step_res, new_hwnd, None, None

    start = time.monotonic()
    step_timeout = max(0.2, min(30.0, float(step.timeout_sec)))
    step_deadline = start + step_timeout
    eff_deadline = min(step_deadline, max_deadline) if max_deadline is not None else step_deadline
    attempts = 0
    last_res: dict[str, Any] = {}

    while True:
        attempts += 1
        res = window_op_fn(
            action="focus",
            hwnd=step.hwnd,
            title=step.title,
            process=step.process,
        )
        last_res = res
        if res.get("ok"):
            step_res.update(res)
            step_res["attempts"] = attempts
            step_res["elapsed_sec"] = round(time.monotonic() - start, 3)
            win_info = res.get("window")
            new_hwnd = int(win_info["hwnd"]) if isinstance(win_info, dict) and win_info.get("hwnd") else None
            return step_res, new_hwnd, None, None

        if res.get("uipi_blocked"):
            step_res.update(res)
            step_res["ok"] = False
            step_res["attempts"] = attempts
            step_res["elapsed_sec"] = round(time.monotonic() - start, 3)
            return step_res, None, "elevated_window_uipi", None

        remaining = eff_deadline - time.monotonic()
        if remaining <= 0:
            break

        wait_res = app.state.interruptible_wait(min(0.2, remaining))
        if wait_res.get("status") != "completed":
            return step_res, None, None, wait_res

    step_res.update(last_res)
    step_res["ok"] = False
    step_res["attempts"] = attempts
    step_res["elapsed_sec"] = round(time.monotonic() - start, 3)
    if max_deadline is not None and max_deadline < step_deadline and time.monotonic() >= max_deadline:
        step_res["error"] = "Sequence overall timeout reached"
        return step_res, None, "sequence_timeout", None
    return step_res, None, "step_error", None
