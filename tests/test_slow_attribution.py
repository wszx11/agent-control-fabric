# -*- coding: utf-8 -*-
"""Slow-action attribution in retrospect (r563).

The backlog used to emit a blanket guess ("check char_pacing or CLI
subprocess startup") whenever any action crossed the slow threshold. A
trajectory audit disproved it: the 1088ms click sat on a freshly restarted
target whose message pump was busy inside the WM_NULL liveness heartbeat.
These tests pin the replacement behaviour: attribute from the per-action
`target_check_ms` the backend records, and never fall back to the disproved
guess.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_control_fabric import retrospect
from agent_control_fabric.retrospect import run_retrospect, trajectory_path

try:
    from ._isolation import IsolatedLockDirMixin
except ImportError:  # direct script execution
    from _isolation import IsolatedLockDirMixin

SLOW_GUESS = "char_pacing"


def _rec(**kw) -> dict:
    base = {
        "ts": 0.0,
        "action_id": "a1",
        "agent_id": "hm-desk-02",
        "source": "mcp",
        "kind": "click",
        "status": "executed",
        "backend": "win32",
        "elapsed_ms": 10.0,
        "dispatch": "PostMessageW",
    }
    base.update(kw)
    return base


class SlowAttributionTest(IsolatedLockDirMixin, unittest.TestCase):
    def _write(self, records) -> None:
        p = Path(trajectory_path())
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            for r in records:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def test_heartbeat_dominant_is_attributed_and_guess_dropped(self):
        self._write([
            _rec(elapsed_ms=1088.45, target_check_ms=1075.2),
            _rec(action_id="a2", elapsed_ms=12.0, target_check_ms=1.4),
        ])
        rep = run_retrospect(limit=200)
        joined = " ".join(rep.findings)
        self.assertEqual(rep.slow_actions_count, 1)
        self.assertIn("target_check_ms", joined)
        self.assertIn("心跳", joined)
        self.assertIn("非字符输入间距", joined)
        self.assertFalse(any(SLOW_GUESS in x for x in rep.next_iterations),
                         rep.next_iterations)
        self.assertTrue(any("IsHungAppWindow" in x for x in rep.next_iterations))

    def test_low_heartbeat_share_does_not_blame_char_pacing(self):
        self._write([_rec(elapsed_ms=900.0, target_check_ms=5.0)])
        rep = run_retrospect(limit=200)
        joined = " ".join(rep.findings)
        self.assertIn("占这些动作总耗时", joined)
        self.assertNotIn("判定：慢动作主因是目标窗口消息泵繁忙", joined)
        self.assertFalse(any(SLOW_GUESS in x for x in rep.next_iterations))
        self.assertTrue(any("拆分剩余耗时" in x for x in rep.next_iterations))

    def test_legacy_record_no_timing_probe_true_reports_stale_rows(self):
        # r664: with the forwarding line verified live (real hwnd wrote
        # target_check_ms=0.39 to disk), records lacking the field are stale
        # pre-r537 rows -- say so WITHOUT implying manual work is needed, and
        # stop promising "newer records will carry it automatically" forever.
        self._write([_rec(elapsed_ms=800.0)])  # no target_check_ms key at all
        orig = retrospect._target_check_ms_persisted
        retrospect._target_check_ms_persisted = lambda: True
        try:
            rep = run_retrospect(limit=200)
        finally:
            retrospect._target_check_ms_persisted = orig
        blob = " ".join(rep.next_iterations)
        self.assertIn("属 r537 升级前的旧轨迹", blob)
        self.assertIn("无需人工处理", blob)
        self.assertNotIn("无法归因", blob)
        self.assertFalse(any(SLOW_GUESS in x for x in rep.next_iterations))

    def test_legacy_record_probe_false_says_forwarding_broken(self):
        self._write([_rec(elapsed_ms=800.0)])
        orig = retrospect._target_check_ms_persisted
        retrospect._target_check_ms_persisted = lambda: False
        try:
            rep = run_retrospect(limit=200)
        finally:
            retrospect._target_check_ms_persisted = orig
        blob = " ".join(rep.next_iterations)
        self.assertIn("需修复落盘转发后再归因", blob)
        self.assertFalse(any("属 r537 升级前的旧轨迹" in x for x in rep.next_iterations))
        self.assertFalse(any(SLOW_GUESS in x for x in rep.next_iterations))

    def test_null_timing_probe_false_says_forwarding_broken(self):
        # record_trajectory writes null for backends that never set the
        # field; attribution-wise null behaves exactly like missing.
        self._write([_rec(elapsed_ms=800.0, target_check_ms=None)])
        orig = retrospect._target_check_ms_persisted
        retrospect._target_check_ms_persisted = lambda: False
        try:
            rep = run_retrospect(limit=200)
        finally:
            retrospect._target_check_ms_persisted = orig
        self.assertIn("需修复落盘转发后再归因", " ".join(rep.next_iterations))
        self.assertFalse(any(SLOW_GUESS in x for x in rep.next_iterations))

    def test_slow_probe_pins_forwarding_expression(self):
        # Guard on the probe's own coverage (r613-style leg pinning): the
        # probe must verify that record_trajectory actually forwards
        # details["target_check_ms"] to disk, not merely mention the field
        # name. If a check leg is dropped, this pin goes RED even though the
        # probe would still return True today.
        import inspect
        src = inspect.getsource(retrospect._target_check_ms_persisted)
        self.assertIn("'target_check_ms' in src", src)
        self.assertIn("'details.get(\"target_check_ms\")' in src", src)

    def test_fast_actions_emit_no_slow_section(self):
        self._write([_rec(elapsed_ms=12.0, target_check_ms=1.1)])
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.slow_actions_count, 0)
        self.assertNotIn("慢动作", " ".join(rep.findings))
        self.assertFalse(any(SLOW_GUESS in x for x in rep.next_iterations))


READY_HINT = "自愈重试已在 ActionRouter 就绪"
STALE_ADVICE = "在 ActionRouter 中增加按进程名+标题自动重解析 HWND 的自愈重试"


def _write_unavail(self) -> None:
    p = Path(trajectory_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(_rec(status="failed", code="target_unavailable",
                                elapsed_ms=30.0), ensure_ascii=False) + "\n")


class SelfHealAdviceTest(IsolatedLockDirMixin, unittest.TestCase):
    """r570: the stale-target advice must reflect whether self-heal exists."""

    def test_probe_true_reports_ready_not_stale_advice(self):
        # r613: READY_HINT (the "confirm callers pass title_hint" ask) only
        # applies while some entry point is still unwired. Patch the wiring
        # probe to False to exercise that branch; the fully-wired branch is
        # covered by WiringAdviceTest below.
        _write_unavail(self)
        orig = retrospect._title_hint_wired_at_call_sites
        retrospect._title_hint_wired_at_call_sites = lambda: False
        try:
            rep = run_retrospect(limit=200)
        finally:
            retrospect._title_hint_wired_at_call_sites = orig
        self.assertTrue(any(READY_HINT in x for x in rep.next_iterations),
                        rep.next_iterations)
        self.assertFalse(any(STALE_ADVICE in x for x in rep.next_iterations))

    def test_probe_false_falls_back_to_stale_advice(self):
        _write_unavail(self)
        orig = retrospect._router_self_heal_present
        retrospect._router_self_heal_present = lambda: False
        try:
            rep = run_retrospect(limit=200)
        finally:
            retrospect._router_self_heal_present = orig
        self.assertTrue(any(STALE_ADVICE in x for x in rep.next_iterations),
                        rep.next_iterations)
        self.assertFalse(any(READY_HINT in x for x in rep.next_iterations))


CLOSED_HINT = "无需人工接线确认"


class WiringAdviceTest(IsolatedLockDirMixin, unittest.TestCase):
    """r613: the "confirm title_hint wiring" ask must stop once wiring landed."""

    def test_wired_sites_emit_closed_message_not_verification_ask(self):
        _write_unavail(self)
        rep = run_retrospect(limit=200)
        self.assertTrue(any(CLOSED_HINT in x for x in rep.next_iterations),
                        rep.next_iterations)
        self.assertFalse(any("后续需确认调用方" in x for x in rep.next_iterations),
                         rep.next_iterations)

    def test_unwired_site_falls_back_to_verification_ask(self):
        _write_unavail(self)
        orig = retrospect._title_hint_wired_at_call_sites
        retrospect._title_hint_wired_at_call_sites = lambda: False
        try:
            rep = run_retrospect(limit=200)
        finally:
            retrospect._title_hint_wired_at_call_sites = orig
        self.assertTrue(any("后续需确认调用方" in x for x in rep.next_iterations),
                        rep.next_iterations)
        self.assertFalse(any(CLOSED_HINT in x for x in rep.next_iterations))

    def test_probe_covers_all_three_entry_points(self):
        # Guard on the probe's own coverage: if a probe leg is dropped (e.g.
        # someone deletes the cli line), the probe still returns True today
        # (the site is wired) and no advice changes — so advice-level tests
        # stay green while the probe silently loses coverage. Pin all three
        # legs by name.
        import inspect
        src = inspect.getsource(retrospect._title_hint_wired_at_call_sites)
        for leg in ('("cli", "main")',
                    '("mcp_server", "acf_execute_background_action")',
                    '("cloudpc", "route_cloudpc_window_action")'):
            self.assertIn(leg, src)


if __name__ == "__main__":
    unittest.main()
