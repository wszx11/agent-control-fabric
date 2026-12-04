# -*- coding: utf-8 -*-
"""Observability of the target liveness heartbeat (r537 slow-action fix).

Backlog second improvement point: attribute slow actions. Root cause
confirmed against trajectory line 3380 (w14-zone-tg-login, 1088ms click,
2026-11-16): the WM_NULL liveness heartbeat in Win32Backend._check_target
uses SendMessageTimeoutW with a 1500ms budget and blocks synchronously when
the target message pump is busy.

Fix = observability only, zero behavior change:
  * Win32Backend.execute() times the _check_target call and injects
    ``target_check_ms`` into every result that reaches the check stage.
  * record_trajectory forwards ``target_check_ms`` so future slow actions
    can be attributed precisely from the trajectory log itself.

Windows-only: a real fixture window (thread-owned, pumped) plus a stubbed
SendMessageTimeoutW that simulates a busy pump without touching any real
third-party window. Off-Windows the module is skipped entirely.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_control_fabric import Action, Target, Win32Backend  # noqa: E402
from agent_control_fabric.retrospect import (  # noqa: E402
    record_trajectory,
    trajectory_path,
)
from agent_control_fabric.router import ActionRouter  # noqa: E402
from agent_control_fabric.win32_backend import user32  # noqa: E402

try:
    from ._isolation import IsolatedLockDirMixin  # noqa: E402
except ImportError:  # direct script execution
    from _isolation import IsolatedLockDirMixin  # noqa: E402

IS_WINDOWS = sys.platform == "win32" and user32 is not None

# Reuse the pumped-window fixture from test_win32_kinds (thread-owned real
# window with a live message pump). tests/ is not a package, so import via
# the tests directory on sys.path.
if IS_WINDOWS:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_win32_kinds import _PumpedWindow  # noqa: E402


def _action(hwnd: int, pid: int = 1) -> Action:
    return Action(
        action_id="r537-observability",
        agent_id="router-test",
        source="unit",
        kind="click",
        target=Target(kind="window", pid=pid, window_id=hwnd),
        parameters={"x": 5, "y": 5},
        delivery_mode="background",
    )


@unittest.skipUnless(IS_WINDOWS, "requires Windows user32 + real window fixture")
class TargetCheckObservabilityTests(IsolatedLockDirMixin, unittest.TestCase):
    """All cases stub SendMessageTimeoutW — the fixture window is only used
    to obtain a valid hwnd shape; no real third-party window is touched."""

    def setUp(self):
        super().setUp()
        self.win = _PumpedWindow("AcfR537Obs")
        self.win.start()
        self.assertTrue(self.win.ready.wait(timeout=5), "fixture window not ready")

    def tearDown(self):
        self.win.stop()
        super().tearDown()

    def _backend(self) -> Win32Backend:
        return Win32Backend()

    def test_click_details_carry_target_check_ms(self):
        """Fast heartbeat: result details carry a non-negative target_check_ms."""
        with patch.object(
            user32, "SendMessageTimeoutW",
            create=True,
            return_value=1,
        ):
            res = self._backend().execute(_action(self.win.hwnd))
        self.assertEqual(res.status, "executed")
        self.assertIn("target_check_ms", res.details)
        self.assertGreaterEqual(res.details["target_check_ms"], 0.0)
        self.assertLess(res.details["target_check_ms"], 1500.0,
                        "stubbed heartbeat must not take the full 1500ms budget")

    def test_click_details_report_slow_heartbeat(self):
        """Busy pump simulation: heartbeat wall time lands in details."""
        import ctypes
        from agent_control_fabric import win32_backend as wb

        def slow_heartbeat(hwnd, msg, wparam, lparam, flags, timeout, out):
            # Simulate a busy pump: burn ~80ms of wall time inside the
            # stub instead of inside a real SendMessageTimeoutW call.
            end = __import__("time").perf_counter() + 0.08
            while __import__("time").perf_counter() < end:
                pass
            out = ctypes.cast(out, ctypes.POINTER(ctypes.c_size_t))
            if out:
                out[0] = 0
            return 1

        with patch.object(user32, "SendMessageTimeoutW",
                          create=True, side_effect=slow_heartbeat):
            res = self._backend().execute(_action(self.win.hwnd))
        self.assertEqual(res.status, "executed")
        self.assertGreaterEqual(res.details["target_check_ms"], 80.0,
                                "slow heartbeat must be visible in target_check_ms")
        self.assertLess(res.details["target_check_ms"], 1000.0)

    def test_target_unavailable_details_carry_target_check_ms(self):
        """Stale hwnd: the failure details still carry the check timing."""
        with patch.object(user32, "SendMessageTimeoutW",
                          create=True, return_value=1):
            res = self._backend().execute(_action(0xDEADBEEF))
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.details["code"], "target_unavailable")
        self.assertIn("target_check_ms", res.details)

    def test_router_full_chain_records_target_check_ms_in_trajectory(self):
        """ActionRouter -> Win32Backend -> record_trajectory: the trajectory
        line itself carries target_check_ms (the observability goal)."""
        router = ActionRouter(self._backend(), no_foreground=True, focus_guard=False)
        with patch.object(user32, "SendMessageTimeoutW",
                          create=True, return_value=1):
            res = router.execute(_action(self.win.hwnd))
        self.assertEqual(res.status, "executed")
        self.assertIn("target_check_ms", res.details)

        lines = Path(trajectory_path()).read_text(encoding="utf-8").strip().splitlines()
        self.assertTrue(lines, "trajectory must have at least one record")
        rec = json.loads(lines[-1])
        self.assertEqual(rec["action_id"], "r537-observability")
        self.assertIn("target_check_ms", rec)
        self.assertIsInstance(rec["target_check_ms"], float)

    def test_record_trajectory_without_check_ms_stays_null(self):
        """Backends that never set target_check_ms record null — the field is
        optional and record_trajectory stays backend-agnostic."""
        act = Action(
            action_id="r537-nofield", agent_id="t", source="unit", kind="wait",
            target=Target(kind="window", pid=1, window_id=1),
            parameters={"time": 0.001}, delivery_mode="background",
        )
        from agent_control_fabric.models import BackendResult

        res = BackendResult(status="executed", action_id="r537-nofield",
                            backend="dry-run", details={})
        before = len(Path(trajectory_path()).read_text(encoding="utf-8").strip().splitlines()) \
            if Path(trajectory_path()).exists() else 0
        record_trajectory(act, res, elapsed_ms=1.0)
        lines = Path(trajectory_path()).read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), before + 1)
        rec = json.loads(lines[-1])
        self.assertIn("target_check_ms", rec)
        self.assertIsNone(rec["target_check_ms"])


if __name__ == "__main__":
    unittest.main()
