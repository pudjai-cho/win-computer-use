"""Launch Windows apps, folders, files, or URLs directly via ShellExecute."""

from __future__ import annotations

import ctypes
import os
import sys
from typing import Any


def open_target(target: str, args: str = "") -> dict[str, Any]:
    """Open a file path, folder, URL, or executable via Windows ShellExecute."""
    cleaned = (target or "").strip()
    if not cleaned:
        return {"ok": False, "error": "target cannot be empty"}
    if sys.platform != "win32":
        return {"ok": False, "error": "open_target requires Windows"}
    try:
        if args and args.strip():
            rc = ctypes.windll.shell32.ShellExecuteW(
                None, "open", cleaned, args.strip(), None, 1
            )
            if rc <= 32:
                return {"ok": False, "error": f"ShellExecuteW failed (code {rc})"}
        else:
            os.startfile(cleaned)  # type: ignore[attr-defined]
        return {"ok": True, "target": cleaned, "args": args.strip()}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "target": cleaned}
