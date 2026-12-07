"""Self-heal stale-window retry: title_hint re-resolution in ActionRouter.

All tests run against in-memory fakes — zero real windows touched, POSIX-safe.
Covers the RETROSPECT finding ``target_unavailable`` (2 occurrences): when the
target process restarts, the cached HWND/pid die; a ``title_hint`` on the
Target lets the router re-resolve once via a duck-typed ``resolve_window``.
"""

from __future__ import annotations

import os
import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_control_fabric.models import Action, BackendResult, Target
from agent_control_fabric.router import ActionRouter

try:  # keep the production trajectory log out of direct runs
    from ._isolation import IsolatedLockDirMixin
except ImportError:
    from _isolation import IsolatedLockDirMixin


def _action(hint: Optional[str] = None, pid: int = 111, hwnd: int = 2222) -> Action:
    return Action(
        action_id="a-heal",
        agent_id="t",
        source="test",
        kind="click",
        target=Target(kind="window", pid=pid, window_id=hwnd, title_hint=hint),
        parameters={"x": 10, "y": 20},
    )


@dataclass
class _Win:
    hwnd: int
    pid: int
    title: str


class StaleBackend:
    """First execute on the original target fails; retries hit the new window."""

    def __init__(self, live: Optional[_Win]):
        self.live = live
        self.calls: list[tuple[int, int]] = []
        self.resolve_calls: list[str] = []

    def resolve_window(self, title_hint: str) -> Optional[_Win]:
        self.resolve_calls.append(title_hint)
        return self.live

    def execute(self, action: Action) -> BackendResult:
        self.calls.append((action.target.pid, action.target.window_id))
        if (action.target.pid, action.target.window_id) == (111, 2222):
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend="fake",
                details={"code": "target_unavailable", "hwnd": 2222},
            )
        return BackendResult(
            status="executed", action_id=action.action_id, backend="fake",
            details={"code": "ok"},
        )


class PlainBackend:
    """No resolve_window at all (e.g. dry-run backend): retry must never fire."""

    def __init__(self):
        self.calls = 0

    def execute(self, action: Action) -> BackendResult:
        self.calls += 1
        return BackendResult(
            status="failed",
            action_id=action.action_id,
            backend="fake",
            details={"code": "target_unavailable"},
        )


class OkBackend:
    def execute(self, action: Action) -> BackendResult:
        return BackendResult(
            status="executed", action_id=action.action_id, backend="fake",
        )


class SameWindowBackend(StaleBackend):
    """Resolver returns the SAME (pid, hwnd) — retry must be suppressed."""

    def resolve_window(self, title_hint: str) -> Optional[_Win]:
        self.resolve_calls.append(title_hint)
        return _Win(hwnd=2222, pid=111, title="Anything")


class BrokenResolverBackend(StaleBackend):
    def resolve_window(self, title_hint: str) -> Optional[_Win]:
        self.resolve_calls.append(title_hint)
        raise RuntimeError("resolver exploded")


class SelfHealRetryTests(IsolatedLockDirMixin, unittest.TestCase):
    def _router(self, backend: Any) -> ActionRouter:
        return ActionRouter(backend, no_foreground=True, focus_guard=False)

    def test_retry_success_with_hint(self):
        """target_unavailable + hint + resolvable → retried on new window."""
        b = StaleBackend(live=_Win(hwnd=3333, pid=444, title="计算器"))
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.status, "executed")
        self.assertEqual(b.calls, [(111, 2222), (444, 3333)])
        self.assertEqual(res.details["self_heal"]["retried"], True)
        self.assertEqual(res.details["self_heal"]["stale_window_id"], 2222)
        self.assertEqual(res.details["self_heal"]["new_window_id"], 3333)

    def test_no_retry_without_hint(self):
        """No title_hint → exactly one attempt, no resolver call."""
        b = StaleBackend(live=_Win(hwnd=3333, pid=444, title="计算器"))
        r = self._router(b)
        res = r.execute(_action(hint=None))
        self.assertEqual(res.status, "failed")
        self.assertEqual(b.calls, [(111, 2222)])
        self.assertEqual(b.resolve_calls, [])
        # r604: abandoned retries must explain themselves on the original failure.
        heal = res.details["self_heal"]
        self.assertFalse(heal["retried"])
        self.assertEqual(heal["reason"], "no_title_hint")
        self.assertIsNone(heal["title_hint"])
        self.assertEqual(heal["stale_window_id"], 2222)

    def test_abandoned_retry_reports_unresolved(self):
        """Hint given but nothing matched → reason distinguishes it from no hint."""
        b = StaleBackend(live=None)
        r = self._router(b)
        res = r.execute(_action(hint="Ghost Window"))
        heal = res.details["self_heal"]
        self.assertFalse(heal["retried"])
        self.assertEqual(heal["reason"], "unresolved")
        self.assertEqual(heal["title_hint"], "Ghost Window")

    def test_abandoned_retry_reports_missing_resolver(self):
        b = PlainBackend()
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.details["self_heal"]["reason"], "backend_has_no_resolver")

    def test_abandoned_retry_reports_same_window(self):
        """Resolver returns the stale window itself → no point retrying."""
        b = StaleBackend(live=_Win(hwnd=2222, pid=111, title="计算器"))
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(b.calls, [(111, 2222)])
        self.assertEqual(res.details["self_heal"]["reason"], "same_window")

    def test_abandoned_retry_reports_resolver_error(self):
        b = BrokenResolverBackend(live=_Win(hwnd=3333, pid=444, title="计算器"))
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.details["self_heal"]["reason"], "resolver_error")

    def test_successful_retry_records_reason(self):
        b = StaleBackend(live=_Win(hwnd=3333, pid=444, title="计算器"))
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.details["self_heal"]["reason"], "retargeted")

    def test_other_failure_codes_get_no_self_heal_block(self):
        """Only target_unavailable is audited; other codes stay clean."""
        b = StaleBackend(live=_Win(hwnd=3333, pid=444, title="计算器"))

        def _other_fail(action: Action) -> BackendResult:
            b.calls.append((action.target.pid, action.target.window_id))
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend="fake",
                details={"code": "uia_unavailable"},
            )

        b.execute = _other_fail  # type: ignore[method-assign]
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertNotIn("self_heal", res.details)

    def test_no_retry_when_unresolvable(self):
        """Hint present but resolver finds nothing → fail closed, one attempt."""
        b = StaleBackend(live=None)
        r = self._router(b)
        res = r.execute(_action(hint="Ghost Window"))
        self.assertEqual(res.status, "failed")
        self.assertEqual(b.calls, [(111, 2222)])
        self.assertEqual(b.resolve_calls, ["Ghost Window"])

    def test_no_retry_without_resolver(self):
        """Backend without resolve_window (duck typing) → single attempt."""
        b = PlainBackend()
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.status, "failed")
        self.assertEqual(b.calls, 1)

    def test_no_retry_on_other_failed_codes(self):
        """failed + non-target_unavailable code → single attempt, no resolver."""
        b = StaleBackend(live=_Win(hwnd=3333, pid=444, title="计算器"))

        def _other_fail(action: Action) -> BackendResult:
            b.calls.append((action.target.pid, action.target.window_id))
            return BackendResult(
                status="failed",
                action_id=action.action_id,
                backend="fake",
                details={"code": "uia_unavailable"},
            )

        b.execute = _other_fail  # type: ignore[method-assign]
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.status, "failed")
        self.assertEqual(b.calls, [(111, 2222)])
        self.assertEqual(b.resolve_calls, [])

    def test_no_retry_on_other_failure_codes(self):
        """Only target_unavailable triggers retry; user_document_protected etc. don't."""
        b = StaleBackend(live=_Win(hwnd=3333, pid=444, title="计算器"))

        def _protected(action: Action) -> BackendResult:
            return BackendResult(
                status="blocked",
                action_id=action.action_id,
                backend="fake",
                details={"code": "user_document_protected"},
            )

        b.execute = _protected  # type: ignore[method-assign]
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.status, "blocked")
        self.assertEqual(b.resolve_calls, [])

    def test_same_window_not_retried(self):
        """Resolver returning the same (pid, hwnd) → no pointless second call."""
        b = SameWindowBackend(live=None)
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.status, "failed")
        self.assertEqual(b.calls, [(111, 2222)])

    def test_resolver_exception_fail_closed(self):
        """Resolver raising → swallowed, single attempt, original failure kept."""
        b = BrokenResolverBackend(live=None)
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.status, "failed")
        self.assertEqual(b.calls, [(111, 2222)])
        self.assertEqual(b.resolve_calls, ["计算器"])

    def test_successful_action_untouched(self):
        """Normal success path never invokes the retry machinery."""
        b = OkBackend()
        r = self._router(b)
        res = r.execute(_action(hint="计算器"))
        self.assertEqual(res.status, "executed")
        self.assertNotIn("self_heal", res.details)

    def test_title_hint_roundtrip_and_strip(self):
        """title_hint survives from_mapping/to_dict and is whitespace-stripped."""
        t = Target(kind="window", pid=1, window_id=2, title_hint="  记事本  ")
        self.assertEqual(t.title_hint, "记事本")
        d = t.to_dict()
        self.assertEqual(d["title_hint"], "记事本")
        t2 = Target.from_mapping(d)
        self.assertEqual(t2.title_hint, "记事本")
        # blank hint normalizes to None
        t3 = Target(kind="window", pid=1, window_id=2, title_hint="   ")
        self.assertIsNone(t3.title_hint)
        # lock_key unaffected by hint
        self.assertEqual(
            Target(kind="window", pid=1, window_id=2).lock_key(),
            Target(kind="window", pid=1, window_id=2, title_hint="记事本").lock_key(),
        )


if __name__ == "__main__":
    unittest.main()
