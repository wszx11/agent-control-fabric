"""Execution backends and the Cua Driver / Win32 process boundaries."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from typing import Any, Protocol

from .models import Action, BackendResult
from .policy import check_foreground_allowed
from .win32_backend import Win32Backend


class Backend(Protocol):
    name: str

    def execute(self, action: Action) -> BackendResult:
        ...


class DryRunBackend:
    name = "dry-run"

    def execute(self, action: Action) -> BackendResult:
        return BackendResult(
            status="executed",
            action_id=action.action_id,
            backend=self.name,
            details={"dry_run": True, "action": action.to_dict()},
        )


class FunctionBackend:
    """Small adapter for CDP or another external service."""

    def __init__(self, name: str, function: Callable[[Action], Any]):
        self.name = name
        self._function = function

    def execute(self, action: Action) -> BackendResult:
        try:
            value = self._function(action)
        except Exception as exc:  # backend exceptions become auditable results
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend=self.name,
                details={"error": str(exc), "error_type": type(exc).__name__},
            )
        if isinstance(value, BackendResult):
            return value
        return BackendResult(
            status="executed",
            action_id=action.action_id,
            backend=self.name,
            details={"result": value},
        )


class CuaDriverBackend:
    """Call the installed Cua Driver without allowing implicit foreground input."""

    name = "cua-driver"
    _TOOLS = {
        "click": "click",
        "double_click": "double_click",
        "right_click": "right_click",
        "middle_click": "middle_click",
        "type": "type_text",
        "press": "press_key",
        "hotkey": "hotkey",
        "scroll": "scroll",
        "drag": "drag",
    }

    def __init__(
        self,
        executable: str = "cua-driver",
        *,
        timeout: float = 30.0,
        allow_foreground: bool = False,
    ) -> None:
        self.executable = executable
        self.timeout = timeout
        self.allow_foreground = allow_foreground

    def _payload(self, action: Action) -> dict[str, Any]:
        if action.target.kind != "window":
            raise ValueError("Cua Driver backend requires a window target")
        payload: dict[str, Any] = {
            "pid": action.target.pid,
            "window_id": action.target.window_id,
            "session": action.target.session_id or action.agent_id,
            "delivery_mode": action.delivery_mode,
        }
        payload.update(dict(action.parameters))
        return payload

    def _invoke(self, tool: str, payload: dict[str, Any]) -> tuple[int, str, str]:
        completed = subprocess.run(
            [self.executable, "call", tool, json.dumps(payload, ensure_ascii=True)],
            capture_output=True,
            text=True,
            timeout=self.timeout,
            check=False,
        )
        return completed.returncode, completed.stdout, completed.stderr

    @staticmethod
    def _decode(stdout: str) -> Any:
        text = stdout.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def execute(self, action: Action) -> BackendResult:
        if action.target.kind != "window":
            return BackendResult(
                status="blocked",
                action_id=action.action_id,
                backend=self.name,
                details={"code": "target_not_supported", "message": "Cua requires a window target"},
            )
        fg_allowed, fg_reason = check_foreground_allowed(action, allow_foreground=self.allow_foreground)
        if not fg_allowed:
            return BackendResult(
                status="blocked",
                action_id=action.action_id,
                backend=self.name,
                details={
                    "code": "foreground_not_allowed",
                    "message": fg_reason,
                },
            )
        if action.kind == "wait":
            time.sleep(max(0.0, float(action.parameters.get("time", 0))))
            return BackendResult(
                status="executed",
                action_id=action.action_id,
                backend=self.name,
                details={"tool": "local_wait"},
            )
        tool = self._TOOLS.get(action.kind)
        if not tool:
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend=self.name,
                details={"code": "unsupported_tool", "kind": action.kind},
            )
        payload = self._payload(action)
        try:
            returncode, stdout, stderr = self._invoke(tool, payload)
        except FileNotFoundError as exc:
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend=self.name,
                details={"code": "driver_not_found", "message": str(exc)},
            )
        except subprocess.TimeoutExpired:
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend=self.name,
                details={"code": "driver_timeout", "timeout_seconds": self.timeout},
            )
        decoded = self._decode(stdout)
        text = f"{stdout}\n{stderr}".lower()
        if "background_unavailable" in text:
            return BackendResult(
                status="blocked",
                action_id=action.action_id,
                backend=self.name,
                details={
                    "code": "background_unavailable",
                    "message": "driver refused background delivery; no foreground retry was attempted",
                    "driver": decoded,
                },
                raw=decoded,
            )
        if returncode != 0:
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend=self.name,
                details={"code": "driver_error", "returncode": returncode, "driver": decoded},
                raw=decoded,
            )
        return BackendResult(
            status="executed",
            action_id=action.action_id,
            backend=self.name,
            details={"tool": tool, "driver": decoded},
            raw=decoded,
        )


class CompositeBackend:
    """Tries backends in priority order (e.g. Win32 native -> Cua Driver fallback)."""

    name = "composite"

    def __init__(self, backends: list[Backend]):
        if not backends:
            raise ValueError("CompositeBackend requires at least one backend")
        self.backends = list(backends)

    def execute(self, action: Action) -> BackendResult:
        first_result: BackendResult | None = None
        attempts: list[dict] = []
        for i, b in enumerate(self.backends):
            res = b.execute(action)
            if i == 0:
                first_result = res
            attempts.append({
                "backend": res.backend,
                "status": res.status,
                "code": (res.details or {}).get("code"),
            })
            if res.status in ("executed", "verified"):
                if i > 0 and first_result is not None:
                    res.details["fallback_from"] = first_result.backend
                return res
        # Every backend failed. The first backend's result stays the reported
        # outcome (existing contract), but the reasons from the later backends
        # are attached too: without them a more specific diagnosis from a
        # fallback backend (e.g. win32's invalid_text_input) is silently
        # replaced by an earlier, vaguer one (e.g. uia's selector_required).
        if first_result is not None:
            first_result.details.setdefault("attempts", attempts)
        return first_result or BackendResult(
            status="failed",
            action_id=action.action_id,
            backend=self.name,
            details={"code": "all_backends_failed", "attempts": attempts},
        )
