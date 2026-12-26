"""Shared thread-safe persistent PowerShell JSON-line worker."""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import threading
from typing import Any

logger = logging.getLogger(__name__)
_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class PersistentPowerShellWorker:
    """Manages a lazy, thread-safe PowerShell subprocess speaking JSON lines over stdio."""

    def __init__(self, script: str, name: str, *, capture_stdout: bool = True) -> None:
        self._script = script
        self._name = name
        self._capture_stdout = capture_stdout
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

    def _ensure_started_locked(self) -> subprocess.Popen[bytes] | None:
        if sys.platform != "win32":
            return None
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        try:
            self._proc = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", self._script],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE if self._capture_stdout else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
            )
            return self._proc
        except Exception as exc:
            logger.warning("Failed to start %s worker: %s", self._name, exc)
            return None

    def warm(self) -> bool:
        """Eagerly spawn the PowerShell worker subprocess so startup compiles in parallel."""
        if sys.platform != "win32":
            return False
        with self._lock:
            return self._ensure_started_locked() is not None

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Send a JSON-line request and parse one JSON-line response."""
        encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            proc = self._ensure_started_locked()
            if proc is None or proc.stdin is None or proc.stdout is None:
                return {"ok": False, "error": f"{self._name} worker unavailable"}
            try:
                proc.stdin.write(encoded)
                proc.stdin.flush()
                line = proc.stdout.readline().decode("utf-8", errors="replace").strip()
                if not line:
                    self._close_locked()
                    return {"ok": False, "error": f"{self._name} worker exited unexpectedly"}
                return json.loads(line)
            except Exception as exc:
                self._close_locked()
                return {"ok": False, "error": f"{self._name} query failed: {exc}"}

    def send(self, payload: dict[str, Any]) -> bool:
        """Send a fire-and-forget JSON-line message without waiting for stdout."""
        encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            proc = self._ensure_started_locked()
            if proc is None or proc.stdin is None:
                return False
            try:
                proc.stdin.write(encoded)
                proc.stdin.flush()
                return True
            except Exception as exc:
                logger.warning("%s write failed: %s", self._name, exc)
                self._close_locked()
                return False

    def _close_locked(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.write(b'{"cmd":"quit"}\n')
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            self._close_locked()
