# -*- coding: utf-8 -*-
"""Tests for VirtualBackend + RecorderVerifier (offline, deterministic).

Pure-stdlib unittest; no real windows are touched and no third-party dependency is used.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_control_fabric import Action, Target  # noqa: E402

from agent_control_fabric.recorder_verifier import RecorderVerifier  # noqa: E402
from agent_control_fabric.virtual_backend import VirtualBackend  # noqa: E402


def _target(pid: int = 4000, window_id: int = 1001) -> Target:
    return Target(kind="window", pid=pid, window_id=window_id)


def _action(kind: str, target: Target, action_id: str, **params) -> Action:
    return Action(
        action_id=action_id,
        agent_id="vt-test",
        source="test",
        kind=kind,
        target=target,
        parameters=params,
    )


class TestVirtualBackend(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = VirtualBackend()
        self.win = self.backend.add_window("demo-notepad", (0, 0, 800, 600))
        self.target = _target(self.win.pid, self.win.window_id)

    def test_click_inside_rect_is_recorded(self):
        res = self.backend.execute(_action("click", self.target, "c1", x=120, y=300))
        self.assertEqual(res.status, "executed")
        clicks = self.backend.clicks(self.target)
        self.assertEqual(clicks, [{"x": 120, "y": 300, "kind": "click"}])

    def test_click_outside_rect_is_blocked_and_not_logged(self):
        res = self.backend.execute(_action("click", self.target, "c1", x=900, y=100))
        self.assertEqual(res.status, "blocked")
        self.assertEqual(res.details["code"], "outside_client_rect")
        self.assertEqual(self.backend.clicks(self.target), [])

    def test_type_accumulates_text(self):
        r1 = self.backend.execute(_action("type", self.target, "t1", content="hello "))
        r2 = self.backend.execute(_action("type", self.target, "t2", content="world"))
        self.assertEqual(r1.status, "executed")
        self.assertEqual(r2.status, "executed")
        self.assertEqual(self.backend.typed_text(self.target), "hello world")

    def test_press_and_hotkey_recorded(self):
        self.backend.execute(_action("press", self.target, "p1", key="Enter"))
        self.backend.execute(_action("hotkey", self.target, "h1", keys=["Ctrl", "S"]))
        self.assertEqual(self.backend.presses(self.target), ["enter", "ctrl", "s"])

    def test_scroll_recorded(self):
        res = self.backend.execute(_action("scroll", self.target, "s1", direction="down", amount=3))
        self.assertEqual(res.status, "executed")
        self.assertEqual(
            self.backend.scrolls(self.target),
            [{"direction": "down", "amount": 3, "x": None, "y": None}],
        )

    def test_missing_window_fails_target_unavailable(self):
        ghost = _target(pid=9999, window_id=9999)
        res = self.backend.execute(_action("click", ghost, "c1", x=1, y=1))
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.details["code"], "target_unavailable")

    def test_disabled_window_blocked(self):
        self.win.enabled = False
        res = self.backend.execute(_action("type", self.target, "t1", content="x"))
        self.assertEqual(res.status, "blocked")
        self.assertEqual(res.details["code"], "window_disabled")

    def test_killed_window_becomes_unavailable(self):
        self.backend.kill_window(self.win.window_id)
        res = self.backend.execute(_action("click", self.target, "c1", x=10, y=10))
        self.assertEqual(res.details["code"], "target_unavailable")

    def test_resolve_window_title_hint(self):
        hit = self.backend.resolve_window("notepad")
        self.assertIsNotNone(hit)
        self.assertEqual((hit.pid, hit.window_id), (self.win.pid, self.win.window_id))
        self.assertIsNone(self.backend.resolve_window("calculator"))

    def test_browser_target_blocked(self):
        browser = Target(kind="browser", session_id="s1")
        res = self.backend.execute(_action("click", browser, "c1"))
        self.assertEqual(res.status, "blocked")
        self.assertEqual(res.details["code"], "target_not_supported")


class TestRecorderVerifier(unittest.TestCase):
    def setUp(self) -> None:
        self.backend = VirtualBackend()
        self.win = self.backend.add_window("demo-notepad", (0, 0, 800, 600))
        self.target = _target(self.win.pid, self.win.window_id)
        self.verifier = RecorderVerifier(self.backend)

    def test_type_satisfied_then_unsatisfied(self):
        self.backend.execute(_action("type", self.target, "t1", content="hello"))
        ok = self.verifier.verify(_action("type", self.target, "v1", content="hello"))
        self.assertEqual(ok.status, "satisfied")
        bad = self.verifier.verify(_action("type", self.target, "v2", content="world"))
        self.assertEqual(bad.status, "unsatisfied")
        self.assertEqual(bad.details["actual"], "hello")

    def test_press_satisfied_and_unsatisfied(self):
        self.backend.execute(_action("press", self.target, "p1", key="enter"))
        ok = self.verifier.verify(_action("press", self.target, "v1", key="Enter"))
        self.assertEqual(ok.status, "satisfied")
        bad = self.verifier.verify(_action("press", self.target, "v2", key="escape"))
        self.assertEqual(bad.status, "unsatisfied")

    def test_hotkey_subset_match(self):
        self.backend.execute(_action("hotkey", self.target, "h1", keys=["ctrl", "s"]))
        ok = self.verifier.verify(_action("hotkey", self.target, "v1", keys=["ctrl", "s"]))
        self.assertEqual(ok.status, "satisfied")
        bad = self.verifier.verify(_action("hotkey", self.target, "v2", keys=["ctrl", "x"]))
        self.assertEqual(bad.status, "unsatisfied")

    def test_click_log_match(self):
        self.backend.execute(_action("click", self.target, "c1", x=120, y=300))
        ok = self.verifier.verify(_action("click", self.target, "v1", x=120, y=300))
        self.assertEqual(ok.status, "satisfied")
        bad = self.verifier.verify(_action("click", self.target, "v2", x=1, y=1))
        self.assertEqual(bad.status, "unsatisfied")

    def test_scroll_match(self):
        self.backend.execute(_action("scroll", self.target, "s1", direction="down", amount=3))
        ok = self.verifier.verify(_action("scroll", self.target, "v1", direction="down", amount=3))
        self.assertEqual(ok.status, "satisfied")

    def test_wait_is_unknown(self):
        res = self.verifier.verify(_action("wait", self.target, "w1", time=1.0))
        self.assertEqual(res.status, "unknown")

    def test_backend_without_log_is_unknown(self):
        class PlainBackend:
            pass

        verifier = RecorderVerifier(PlainBackend())
        res = verifier.verify(_action("type", self.target, "t1", content="x"))
        self.assertEqual(res.status, "unknown")


if __name__ == "__main__":
    unittest.main(verbosity=2)
