"""Deterministic in-memory backend implementing the ACF Backend protocol.

Ported from the legacy ``ccfabric.routing.virtual_backend``, but adapted to the
ACF :class:`~agent_control_fabric.models.Action` / ``BackendResult`` contract
instead of the old window-handle route_* methods. It simulates a tiny window
manager: each window carries a client rect plus ordered logs of every accepted
click / typed character / key press / scroll, so the router, planner and
verifier layers can be exercised end-to-end with zero real desktop interaction
and zero third-party dependencies.

Safety / regression properties this backend must prove
------------------------------------------------------
* A click whose point falls outside the window's client rect is rejected
  (``blocked``, ``outside_client_rect``) and is NOT logged -- a backend that
  silently accepts off-rect clicks cannot replace a live backend in regression
  tests.
* A stale / unknown (pid, window_id) pair fails as ``target_unavailable`` so
  the router's self-heal path can be exercised deterministically.
* Every accepted action lands in an inspectable log exposed through the query
  accessors below; the recorder verifier reads those same logs.

Merge note
----------
Fused from the legacy ``ccfabric.routing.virtual_backend`` in this release and rewritten
against the ACF ``Action`` / ``BackendResult`` contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Protocol, Sequence

from .models import Action, BackendResult, Target


@dataclass
class VirtualWindow:
    """A simulated window with a client rect and action logs."""

    pid: int
    window_id: int
    title: str
    left: int
    top: int
    right: int
    bottom: int
    visible: bool = True
    enabled: bool = True
    foreground: bool = False
    alive: bool = True
    clicks: list[dict[str, Any]] = field(default_factory=list)
    typed_text: str = ""
    presses: list[str] = field(default_factory=list)
    scrolls: list[dict[str, Any]] = field(default_factory=list)

    def contains(self, x: float, y: float) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


class _TargetLike(Protocol):
    pid: Optional[int]
    window_id: Optional[int]


class VirtualBackend:
    """Dry-run backend over simulated windows; fully deterministic and offline."""

    name = "virtual"
    dry_run = True

    def __init__(self) -> None:
        self.windows: list[VirtualWindow] = []
        self._next_pid = 4000
        self._next_hwnd = 1001

    # ------------------------------------------------------------- setup API
    def add_window(
        self,
        title: str,
        rect: tuple[int, int, int, int],
        *,
        pid: Optional[int] = None,
        window_id: Optional[int] = None,
        visible: bool = True,
        enabled: bool = True,
        foreground: bool = False,
    ) -> VirtualWindow:
        left, top, right, bottom = rect
        if right <= left or bottom <= top:
            raise ValueError("rect must satisfy left<right and top<bottom")
        win = VirtualWindow(
            pid=pid or self._next_pid,
            window_id=window_id or self._next_hwnd,
            title=title,
            left=left,
            top=top,
            right=right,
            bottom=bottom,
            visible=visible,
            enabled=enabled,
            foreground=foreground,
        )
        if pid is None:
            self._next_pid += 1
        if window_id is None:
            self._next_hwnd += 1
        self.windows.append(win)
        return win

    def kill_window(self, window_id: int) -> None:
        """Simulate window closing (for stale-handle tests)."""
        for w in self.windows:
            if w.window_id == window_id:
                w.alive = False

    # ------------------------------------------------------------- lookups
    def _resolve(self, target: _TargetLike) -> Optional[VirtualWindow]:
        for w in self.windows:
            if w.alive and w.pid == target.pid and w.window_id == target.window_id:
                return w
        return None

    @staticmethod
    def _pair(target: Target | tuple[int, int]) -> tuple[Optional[int], Optional[int]]:
        if isinstance(target, tuple):
            return target[0], target[1]
        return target.pid, target.window_id

    def resolve_window(self, title_hint: str) -> Optional[VirtualWindow]:
        """Duck-typed resolver for ActionRouter stale-target self-heal.

        Returns the first visible window whose title contains ``title_hint``;
        the returned object exposes ``pid`` and ``hwnd`` (``window_id`` alias)
        so the router's resolver contract is satisfied.
        """
        hint = (title_hint or "").lower()
        for w in self.windows:
            if w.alive and w.visible and hint in w.title.lower():
                return w
        return None

    # ------------------------------------------------------------- queries
    def typed_text(self, target: Target | tuple[int, int]) -> str:
        pid, wid = self._pair(target)
        for w in self.windows:
            if w.pid == pid and w.window_id == wid:
                return w.typed_text
        return ""

    def presses(self, target: Target | tuple[int, int]) -> list[str]:
        pid, wid = self._pair(target)
        for w in self.windows:
            if w.pid == pid and w.window_id == wid:
                return list(w.presses)
        return []

    def clicks(self, target: Target | tuple[int, int]) -> list[dict[str, Any]]:
        pid, wid = self._pair(target)
        for w in self.windows:
            if w.pid == pid and w.window_id == wid:
                return list(w.clicks)
        return []

    def scrolls(self, target: Target | tuple[int, int]) -> list[dict[str, Any]]:
        pid, wid = self._pair(target)
        for w in self.windows:
            if w.pid == pid and w.window_id == wid:
                return list(w.scrolls)
        return []

    # ------------------------------------------------------------- execution
    def execute(self, action: Action) -> BackendResult:
        if action.target.kind != "window":
            return BackendResult(
                status="blocked",
                action_id=action.action_id,
                backend=self.name,
                details={"code": "target_not_supported", "message": "virtual backend requires a window target"},
            )
        win = self._resolve(action.target)
        if win is None:
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend=self.name,
                details={"code": "target_unavailable", "message": "window not found or stale"},
            )
        if not win.enabled:
            return BackendResult(
                status="blocked",
                action_id=action.action_id,
                backend=self.name,
                details={"code": "window_disabled", "message": f"window {win.title!r} is disabled"},
            )

        kind = action.kind
        params = action.parameters

        if kind in {"click", "double_click", "right_click", "middle_click"}:
            x, y = params.get("x"), params.get("y")
            if x is None or y is None:
                return BackendResult(
                    status="failed",
                    action_id=action.action_id,
                    backend=self.name,
                    details={"code": "missing_point", "message": f"{kind} requires x/y"},
                )
            if not win.contains(float(x), float(y)):
                return BackendResult(
                    status="blocked",
                    action_id=action.action_id,
                    backend=self.name,
                    details={
                        "code": "outside_client_rect",
                        "message": f"point ({x},{y}) outside rect "
                                   f"({win.left},{win.top},{win.right},{win.bottom})",
                    },
                )
            win.clicks.append({"x": x, "y": y, "kind": kind})
            return BackendResult(
                status="executed",
                action_id=action.action_id,
                backend=self.name,
                details={"tool": kind, "x": x, "y": y},
            )

        if kind == "type":
            content = str(params.get("content", ""))
            win.typed_text += content
            return BackendResult(
                status="executed",
                action_id=action.action_id,
                backend=self.name,
                details={"tool": "type", "chars": len(content)},
            )

        if kind == "press":
            key = str(params.get("key", "")).lower()
            if not key:
                return BackendResult(
                    status="failed",
                    action_id=action.action_id,
                    backend=self.name,
                    details={"code": "missing_key", "message": "press requires key"},
                )
            win.presses.append(key)
            return BackendResult(
                status="executed",
                action_id=action.action_id,
                backend=self.name,
                details={"tool": "press", "key": key},
            )

        if kind == "hotkey":
            keys = [str(k).lower() for k in params.get("keys", [])]
            if not keys:
                return BackendResult(
                    status="failed",
                    action_id=action.action_id,
                    backend=self.name,
                    details={"code": "missing_keys", "message": "hotkey requires keys"},
                )
            win.presses.extend(keys)
            return BackendResult(
                status="executed",
                action_id=action.action_id,
                backend=self.name,
                details={"tool": "hotkey", "keys": keys},
            )

        if kind == "scroll":
            direction = str(params.get("direction", "down"))
            amount = int(params.get("amount", 1))
            win.scrolls.append({"direction": direction, "amount": amount,
                                "x": params.get("x"), "y": params.get("y")})
            return BackendResult(
                status="executed",
                action_id=action.action_id,
                backend=self.name,
                details={"tool": "scroll", "direction": direction, "amount": amount},
            )

        if kind == "wait":
            return BackendResult(
                status="executed",
                action_id=action.action_id,
                backend=self.name,
                details={"tool": "local_wait"},
            )

        return BackendResult(
            status="failed",
            action_id=action.action_id,
            backend=self.name,
            details={"code": "unsupported_tool", "kind": kind},
        )

