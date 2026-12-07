# -*- coding: utf-8 -*-
"""v0.6.0 no-raise contract: a controlled window must end where the human left it.

Covers three regressions that made ACF pull its own target to the front:
1. restoring a minimized window for input left it visible afterwards;
2. a target that raised itself from its own message handler stayed in front;
3. the UIA selector fallback forced ``sync=True`` (WM_MOUSEACTIVATE handshake)
   on every window class, not just the Sciter windows that need it.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes
import os
import unittest
from unittest.mock import patch

from agent_control_fabric import Action, Target, Win32Backend
from agent_control_fabric import focus
from agent_control_fabric.models import BackendResult
from agent_control_fabric.uia_backend import UIABackend

try:
    from ._isolation import IsolatedLockDirMixin
except ImportError:
    from _isolation import IsolatedLockDirMixin


class _FakeWT:
    """wintypes stand-in: focus.enforce only needs a real ``RECT`` for byref()."""

    RECT = ctypes.wintypes.RECT


class FakeUser32:
    """Scriptable user32 that records every call the guard makes."""

    def __init__(self, *, hwnd=200, foreground=100, iconic=False, visible=True):
        self.hwnd = hwnd
        self.foreground = foreground
        self.iconic = iconic
        self.visible = visible
        self.calls: list[tuple[str, tuple]] = []
        self._prev_foreground = foreground

    # -- state ------------------------------------------------------------
    def _rec(self, name, *args):
        self.calls.append((name, args))

    def named(self, name):
        return [args for called, args in self.calls if called == name]

    # -- user32 surface ---------------------------------------------------
    def IsWindow(self, hwnd):
        self._rec("IsWindow", hwnd)
        return hwnd == self.hwnd

    def IsIconic(self, hwnd):
        self._rec("IsIconic", hwnd)
        return self.iconic

    def IsWindowVisible(self, hwnd):
        self._rec("IsWindowVisible", hwnd)
        return self.visible

    def GetForegroundWindow(self):
        self._rec("GetForegroundWindow")
        return self.foreground

    def ShowWindow(self, hwnd, cmd):
        self._rec("ShowWindow", hwnd, cmd)
        if cmd == focus.SW_MINIMIZE:
            self.iconic = True
            if self.foreground == hwnd:
                self.foreground = self._prev_foreground
        elif cmd == focus.SW_SHOWNOACTIVATE:
            self.iconic = False
            self.visible = True
        elif cmd == focus.SW_HIDE:
            self.visible = False
        return True

    def SetWindowPos(self, hwnd, after, x, y, cx, cy, flags):
        self._rec("SetWindowPos", hwnd, after, x, y, cx, cy, flags)
        return True

    def GetWindowRect(self, hwnd, rect_ptr):
        self._rec("GetWindowRect", hwnd)
        rect_ptr._obj.left, rect_ptr._obj.top = 0, 0
        rect_ptr._obj.right, rect_ptr._obj.bottom = 640, 480
        return True

    def SetForegroundWindow(self, *_a):  # must never be called by the guard
        self._rec("SetForegroundWindow", *_a)
        return True


def _win_action(kind: str = "click", params: dict | None = None) -> Action:
    return Action(
        action_id="nr-1",
        agent_id="unit",
        source="semantic",
        kind=kind,
        target=Target(kind="window", pid=100, window_id=200),
        parameters=params if params is not None else {"x": 5, "y": 5},
        delivery_mode="background",
    )


class NoRaiseEnforcementTests(IsolatedLockDirMixin, unittest.TestCase):
    def _patch(self, fake):
        return (
            patch("agent_control_fabric.win32_backend.IS_WINDOWS", True),
            patch("agent_control_fabric.win32_backend.user32", fake),
            patch("agent_control_fabric.win32_backend.wt", _FakeWT),
        )

    def test_iconic_window_is_put_back_to_minimized(self):
        # The action restored the window to deliver input; the guard must re-minimize.
        fake = FakeUser32(iconic=False, foreground=100)
        snap = focus.FocusSnapshot(hwnd=200, foreground_hwnd=100, iconic=True, visible=True)
        p1, p2, p3 = self._patch(fake)
        with p1, p2, p3:
            report = focus.enforce(200, snap)
        self.assertTrue(report["checked"])
        self.assertTrue(report["reminimized"], report)
        self.assertIn((200, focus.SW_MINIMIZE), [(a[0], a[1]) for a in fake.named("ShowWindow")])
        self.assertEqual(fake.named("SetForegroundWindow"), [])

    def test_hidden_window_is_hidden_again(self):
        fake = FakeUser32(iconic=False, visible=True, foreground=100)
        snap = focus.FocusSnapshot(hwnd=200, foreground_hwnd=100, iconic=False, visible=False)
        p1, p2, p3 = self._patch(fake)
        with p1, p2, p3:
            report = focus.enforce(200, snap)
        self.assertTrue(report["rehidden"], report)
        self.assertIn((200, focus.SW_HIDE), [(a[0], a[1]) for a in fake.named("ShowWindow")])

    def test_self_raised_window_is_handed_back_without_setforegroundwindow(self):
        fake = FakeUser32(iconic=False, visible=True, foreground=200)  # target grabbed it
        fake._prev_foreground = 100
        snap = focus.FocusSnapshot(hwnd=200, foreground_hwnd=100, iconic=False, visible=True)
        p1, p2, p3 = self._patch(fake)
        with p1, p2, p3, patch("agent_control_fabric.focus.time.sleep"):
            report = focus.enforce(200, snap)
        self.assertTrue(report["foreground_released"], report)
        self.assertTrue(report["demoted"], report)
        self.assertEqual(report["foreground_after"], 100)
        self.assertTrue(report["foreground_preserved"])
        # hand-back = minimize -> re-show no-activate -> bottom of the z-order
        self.assertIn((200, focus.SW_MINIMIZE), [(a[0], a[1]) for a in fake.named("ShowWindow")])
        swp = fake.named("SetWindowPos")
        self.assertTrue(swp)
        self.assertEqual(swp[0][1], focus.HWND_BOTTOM)
        self.assertTrue(swp[0][6] & focus.SWP_NOACTIVATE)
        # the redline: never SetForegroundWindow
        self.assertEqual(fake.named("SetForegroundWindow"), [])

    def test_untouched_foreground_is_left_alone(self):
        fake = FakeUser32(iconic=False, visible=True, foreground=100)
        snap = focus.FocusSnapshot(hwnd=200, foreground_hwnd=100, iconic=False, visible=True)
        p1, p2, p3 = self._patch(fake)
        with p1, p2, p3:
            report = focus.enforce(200, snap)
        self.assertFalse(report["demoted"])
        self.assertFalse(report["reminimized"])
        self.assertFalse(report["rehidden"])
        self.assertEqual(fake.named("ShowWindow"), [])
        self.assertEqual(fake.named("SetWindowPos"), [])

    def test_env_switch_disables_the_guard(self):
        fake = FakeUser32(iconic=True, foreground=100)
        snap = focus.FocusSnapshot(hwnd=200, foreground_hwnd=100, iconic=True, visible=True)
        p1, p2, p3 = self._patch(fake)
        with p1, p2, p3, patch.dict(os.environ, {focus.NO_RAISE_ENV: "0"}, clear=False):
            report = focus.enforce(200, snap)
        self.assertIn("skipped", report)
        self.assertEqual(fake.named("ShowWindow"), [])

    def test_win32_backend_wires_snapshot_and_enforce(self):
        calls: list[str] = []

        class _Exec(Win32Backend):
            def _execute_inner(self, action):  # noqa: D401 - test double
                calls.append("inner")
                return BackendResult(
                    status="executed", action_id=action.action_id, backend=self.name, details={}
                )

        fake = FakeUser32(iconic=True, foreground=100)
        backend = _Exec()
        with patch("agent_control_fabric.focus.snapshot", side_effect=lambda h: (calls.append("snap"), focus.FocusSnapshot(h, 100, True, True))[1]), patch(
            "agent_control_fabric.focus.enforce",
            side_effect=lambda h, s, pid=0: (calls.append("enforce"), {"checked": True})[1],
        ):
            res = backend.execute(_win_action())
        self.assertEqual(calls, ["snap", "inner", "enforce"])
        self.assertEqual(res.details["no_raise"], {"checked": True})

    def test_win32_backend_skips_guard_for_wait(self):
        class _Exec(Win32Backend):
            def _execute_inner(self, action):
                return BackendResult(status="executed", action_id=action.action_id, backend=self.name, details={})

        with patch("agent_control_fabric.focus.snapshot") as snap, patch(
            "agent_control_fabric.focus.enforce"
        ) as enf:
            res = _Exec().execute(_win_action(kind="wait", params={"time": 0}))
        self.assertNotIn("no_raise", res.details)
        snap.assert_not_called()
        enf.assert_not_called()

    def test_uia_fallback_only_uses_sync_for_sciter_windows(self):
        with patch.object(Win32Backend, "_window_class", staticmethod(lambda hwnd: "H-SMILE-FRAME")):
            self.assertTrue(UIABackend._needs_sync(200))
        with patch.object(Win32Backend, "_window_class", staticmethod(lambda hwnd: "Chrome_WidgetWin_1")):
            self.assertFalse(UIABackend._needs_sync(200))

    def test_sync_handshake_is_gated_for_ordinary_windows(self):
        backend = Win32Backend()  # no_raise defaults to True
        # Sciter windows always need the handshake to see the click at all.
        self.assertTrue(backend._should_use_sync("H-SMILE-FRAME", {}))
        # A plain window: async delivery unless the caller opts into the risk.
        self.assertFalse(backend._should_use_sync("Chrome_WidgetWin_1", {"sync": True}))
        self.assertTrue(
            backend._should_use_sync("Chrome_WidgetWin_1", {"sync": True, "allow_sync_handshake": True})
        )
        self.assertFalse(backend._should_use_sync("Chrome_WidgetWin_1", {}))
        # Legacy behaviour is preserved when the contract is switched off.
        legacy = Win32Backend(no_raise=False)
        self.assertTrue(legacy._should_use_sync("Chrome_WidgetWin_1", {"sync": True}))

    def test_failed_action_still_cleans_up_the_window_state(self):
        class _Failing(Win32Backend):
            def _execute_inner(self, action):
                return BackendResult(
                    status="failed", action_id=action.action_id, backend=self.name,
                    details={"code": "point_outside_client"},
                )

        calls: list[str] = []
        with patch("agent_control_fabric.focus.snapshot", side_effect=lambda h: calls.append("snap") or focus.FocusSnapshot(h, 100, True, True)), patch(
            "agent_control_fabric.focus.enforce",
            side_effect=lambda h, s, pid=0: calls.append("enforce") or {"checked": True},
        ):
            res = _Failing().execute(_win_action())
        self.assertEqual(res.status, "failed")
        self.assertEqual(calls, ["snap", "enforce"])
        self.assertEqual(res.details["no_raise"], {"checked": True})

    def test_cua_driver_backend_is_wrapped_by_the_contract(self):
        from agent_control_fabric.backends import CuaDriverBackend

        class _Cua(CuaDriverBackend):
            def _execute_inner(self, action):
                return BackendResult(status="executed", action_id=action.action_id, backend=self.name, details={})

        calls: list[str] = []
        with patch("agent_control_fabric.focus.snapshot", side_effect=lambda h: calls.append("snap") or focus.FocusSnapshot(h, 100, False, True)), patch(
            "agent_control_fabric.focus.enforce",
            side_effect=lambda h, s, pid=0: calls.append("enforce") or {"checked": True},
        ):
            res = _Cua().execute(_win_action())
        self.assertEqual(calls, ["snap", "enforce"])
        self.assertIn("no_raise", res.details)

    def test_cloudpc_bring_to_front_is_refused_by_policy(self):
        import tempfile
        from pathlib import Path

        from agent_control_fabric.cloudpc import peek_cloudpc_screen

        with tempfile.TemporaryDirectory() as tmp:
            res = peek_cloudpc_screen(Path(tmp) / "shot.png", mode="cua", bring_to_front=True)
        self.assertFalse(res["ok"])
        self.assertEqual(res["method"], "policy")
        self.assertIn("bring_to_front", res["error"])

    def test_foreign_foreground_is_reported_but_never_touched(self):
        # The human switched windows mid-action: record it, do not minimize it.
        fake = FakeUser32(iconic=False, visible=True, foreground=555)
        snap = focus.FocusSnapshot(hwnd=200, foreground_hwnd=100, iconic=False, visible=True)
        p1, p2, p3 = self._patch(fake)
        with p1, p2, p3:
            report = focus.enforce(200, snap, pid=100)
        self.assertEqual(report["foreign_foreground_hwnd"], 555)
        self.assertFalse(report["demoted"])
        self.assertEqual(fake.named("ShowWindow"), [])
        self.assertEqual(fake.named("SetWindowPos"), [])
        self.assertFalse(report["foreground_preserved"])


if __name__ == "__main__":
    unittest.main()
