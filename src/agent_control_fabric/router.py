"""Concurrent, target-aware action routing."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from dataclasses import replace
from typing import Any, Optional

from .backends import Backend
from .layout import UserInputGuard
from .locks import ResourceLock
from .models import Action, BackendResult, Target
from .policy import check_foreground_allowed, is_no_foreground_enforced
from .retrospect import record_trajectory


class ActionRouter:
    """Serialize each physical target while allowing independent targets to fan out."""

    def __init__(
        self,
        backend: Backend,
        verifier: Any | None = None,
        *,
        max_workers: int = 4,
        use_cross_process_locks: bool = False,
        lock_ttl: float = 120.0,
        no_foreground: bool = True,
        focus_guard: bool = True,
    ):
        self.backend = backend
        self.verifier = verifier
        self.max_workers = max(1, int(max_workers))
        self.use_cross_process_locks = use_cross_process_locks
        self.lock_ttl = lock_ttl
        self.no_foreground = bool(no_foreground)
        self.focus_guard = bool(focus_guard)
        self._locks: dict[tuple[Any, ...], Lock] = {}
        self._locks_guard = Lock()

    def _lock_for(self, key: tuple[Any, ...]) -> Lock:
        with self._locks_guard:
            return self._locks.setdefault(key, Lock())

    def execute(self, action: Action) -> BackendResult:
        lock = self._lock_for(action.target.lock_key())
        with lock:
            if self.use_cross_process_locks:
                target_str = f"target_{'_'.join(str(p) for p in action.target.lock_key())}"
                with ResourceLock(target_str, agent=action.agent_id, ttl=self.lock_ttl):
                    return self._dispatch_with_retry(action)
            return self._dispatch_with_retry(action)

    def _resolve_stale_target(self, action: Action) -> Optional[Action]:
        """Re-resolve a stale window target via ``title_hint`` (best effort).

        Uses duck-typed ``resolve_window(title_hint)`` on the backend so POSIX
        test doubles and non-Win32 backends stay untouched. Returns a retargeted
        copy of the action, or None when the hint is absent/unresolvable —
        fail closed, never guess a different window.
        """
        retargeted, _reason = self._resolve_stale_target_ex(action)
        return retargeted

    def _resolve_stale_target_ex(self, action: Action) -> tuple[Optional[Action], str]:
        """Same as ``_resolve_stale_target`` but also reports why it gave up.

        The reason string is audit-only: it lands in ``details["self_heal"]``
        when a retry is abandoned, so a failed run on a real desktop can tell
        "caller never passed title_hint" apart from "hint passed but no window
        matched" without re-reading source.
        """
        hint = getattr(action.target, "title_hint", None)
        if not hint:
            return None, "no_title_hint"
        resolver = getattr(self.backend, "resolve_window", None)
        if not callable(resolver):
            return None, "backend_has_no_resolver"
        try:
            resolved = resolver(hint)
        except Exception:
            return None, "resolver_error"
        if resolved is None:
            return None, "unresolved"
        new_pid = getattr(resolved, "pid", None)
        new_hwnd = getattr(resolved, "hwnd", None)
        if not isinstance(new_pid, int) or new_pid <= 0 or not isinstance(new_hwnd, int) or new_hwnd <= 0:
            return None, "resolver_returned_invalid_window"
        if (new_pid, new_hwnd) == (action.target.pid, action.target.window_id):
            return None, "same_window"  # a retry would hit the same failure
        retargeted = Target(
            kind=action.target.kind,
            pid=new_pid,
            window_id=new_hwnd,
            session_id=action.target.session_id,
            tab_id=action.target.tab_id,
            title_hint=hint,
        )
        return replace(action, target=retargeted), "retargeted"

    def _dispatch_with_retry(self, action: Action) -> BackendResult:
        result = self._dispatch(action)
        if (
            result.status == "failed"
            and result.details.get("code") == "target_unavailable"
        ):
            retry_action, reason = self._resolve_stale_target_ex(action)
            if retry_action is not None:
                retry = self._dispatch(retry_action)
                retry.details["self_heal"] = {
                    "retried": True,
                    "reason": reason,
                    "stale_pid": action.target.pid,
                    "stale_window_id": action.target.window_id,
                    "new_pid": retry_action.target.pid,
                    "new_window_id": retry_action.target.window_id,
                }
                return retry
            # Retry abandoned: record why on the original failure so a real-desktop
            # postmortem can distinguish "no hint wired" from "hint found nothing".
            result.details["self_heal"] = {
                "retried": False,
                "reason": reason,
                "title_hint": getattr(action.target, "title_hint", None),
                "stale_pid": action.target.pid,
                "stale_window_id": action.target.window_id,
            }
        return result

    def _dispatch(self, action: Action) -> BackendResult:
        t0 = time.perf_counter()
        effective_no_fg = self.no_foreground or (is_no_foreground_enforced() is True)
        allowed, reason = check_foreground_allowed(
            action,
            allow_foreground=not effective_no_fg,
            no_foreground=effective_no_fg,
        )
        if not allowed:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            result = BackendResult(
                status="blocked",
                action_id=action.action_id,
                backend="router-no-foreground",
                details={
                    "code": "foreground_not_allowed",
                    "message": reason,
                    "no_foreground": True,
                    "elapsed_ms": round(elapsed_ms, 2),
                },
            )
            record_trajectory(action, result, elapsed_ms)
            return result

        use_guard = self.focus_guard and action.kind != "wait" and action.target.kind == "window"
        guard = (
            UserInputGuard(
                restore_foreground_on_drift=True,
                target_hwnd=int(action.target.window_id or 0),
                target_pid=int(action.target.pid or 0),
            )
            if use_guard
            else None
        )
        if guard is not None:
            with guard:
                result = self.backend.execute(action)
        else:
            result = self.backend.execute(action)
        if guard is not None:
            result.details["focus_guard"] = guard.summary()
        if result.status == "executed" and action.expected:
            if self.verifier is None:
                result.details["verification"] = {
                    "status": "unknown",
                    "reason": "no verifier configured",
                }
            else:
                verification = self.verifier.verify(action)
                result.details["verification"] = {
                    "status": verification.status,
                    **verification.details,
                }
                if verification.status == "satisfied":
                    result.status = "verified"
                elif verification.status == "unsatisfied":
                    result.status = "failed"
                else:
                    result.status = "unknown"
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        result.details["elapsed_ms"] = round(elapsed_ms, 2)
        record_trajectory(action, result, elapsed_ms)
        return result

    def execute_many(self, actions: list[Action]) -> list[BackendResult]:
        if not actions:
            return []
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futures = [pool.submit(self.execute, action) for action in actions]
            return [future.result() for future in futures]
