# -*- coding: utf-8 -*-
"""Tests for agent_control_fabric.retrospect — trajectory recording & analysis.

All classes isolate ACF_LOCK_DIR into a private temp dir so no fixture record
can ever reach the production `_locks/trajectories.jsonl`.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_control_fabric import Action, BackendResult, Target
from agent_control_fabric.locks import lock_dir
from agent_control_fabric.retrospect import (
    is_test_record,
    record_trajectory,
    run_retrospect,
    trajectory_path,
)

try:
    from ._isolation import IsolatedLockDirMixin
except ImportError:  # direct script execution
    from _isolation import IsolatedLockDirMixin


def _write_raw(record: dict) -> None:
    p = Path(trajectory_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _fixture_record(agent_id: str = "router-test", source: str = "semantic",
                    status: str = "executed", elapsed_ms: float = 1.0) -> dict:
    return {"ts": 0.0, "action_id": "fx", "agent_id": agent_id, "source": source,
            "kind": "wait", "status": status, "elapsed_ms": elapsed_ms, "code": None}


def _real_record(agent_id: str = "acf-daemon-cron", source: str = "acf-duty",
                 status: str = "executed", elapsed_ms: float = 10.0,
                 code: str | None = None) -> dict:
    return {"ts": 0.0, "action_id": "real", "agent_id": agent_id, "source": source,
            "kind": "click", "status": status, "elapsed_ms": elapsed_ms, "code": code}


class RetrospectRecordTests(IsolatedLockDirMixin, unittest.TestCase):
    def test_record_trajectory_appends_atomic(self):
        act = Action(
            action_id="retro-test-1", agent_id="t", source="semantic", kind="wait",
            target=Target(kind="window", pid=1, window_id=1),
            parameters={"time": 0.001}, delivery_mode="background",
        )
        res = BackendResult(status="executed", action_id="retro-test-1",
                            backend="dry-run", details={})
        before = len(Path(trajectory_path()).read_text(encoding="utf-8").strip().splitlines()) \
            if Path(trajectory_path()).exists() else 0
        record_trajectory(act, res, elapsed_ms=1.5)
        after = len(Path(trajectory_path()).read_text(encoding="utf-8").strip().splitlines())
        self.assertEqual(after, before + 1)


class RetrospectRunTests(IsolatedLockDirMixin, unittest.TestCase):
    def test_run_retrospect_returns_report(self):
        rep = run_retrospect(limit=50)
        self.assertIsNotNone(rep)
        self.assertGreaterEqual(rep.total_actions, 0)
        self.assertIsInstance(rep.findings, list)
        self.assertIsInstance(rep.next_iterations, list)
        self.assertTrue(0.0 <= rep.success_rate <= 1.0)


class IsTestRecordTests(unittest.TestCase):
    def test_known_fixture_ids_are_test_records(self):
        for agent_id in ("router-test", "agent-A", "agent-B", "agent-baseline",
                         "agent-unknown", "test-agent", "a", "b", "t"):
            self.assertTrue(is_test_record({"agent_id": agent_id, "source": "semantic"}),
                            f"{agent_id} should classify as a test fixture")

    def test_real_business_ids_are_not_test_records(self):
        for agent_id, source in (("acf-daemon-cron", "acf-duty"),
                                 ("hm-desk-02", "acf-v04"),
                                 ("acf-cloudpc", "acf-cloudpc"),
                                 ("HM-DESK-02-A", "desktop_audit")):
            self.assertFalse(is_test_record({"agent_id": agent_id, "source": source}),
                             f"{agent_id}/{source} should classify as real business")

    def test_unit_source_is_test_record(self):
        self.assertTrue(is_test_record({"agent_id": "whatever", "source": "unit"}))


class TestFixtureTaxonomyLockTests(unittest.TestCase):
    """Pin the 2026-11-24 taxonomy decision so a future edit cannot silently undo it.

    smoke-test  : provable smoke traffic (fake HWND 0x12345678) — must be excluded.
    mcp-agent   : the *default* agent_id of the real MCP client — must NOT be
                  excluded, otherwise genuine MCP business failures get hidden.
    """

    def test_smoke_test_is_excluded(self):
        self.assertTrue(is_test_record({"agent_id": "smoke-test", "source": "semantic"}))

    def test_smoke_test_excluded_even_when_failed(self):
        rec = _fixture_record(agent_id="smoke-test", status="failed")
        rec["code"] = "invalid_text_input"
        rec["window_id"] = 305419896  # 0x12345678, the fake HWND
        self.assertTrue(is_test_record(rec))

    def test_mcp_agent_is_not_excluded(self):
        # Real MCP business runs carry the schema default id; excluding it would
        # make a broken MCP client look healthy in retrospect.
        self.assertFalse(is_test_record({"agent_id": "mcp-agent", "source": "semantic"}))

    def test_mcp_agent_failure_still_counts_as_real(self):
        rec = _real_record(agent_id="mcp-agent", source="semantic",
                           status="failed", code="target_unavailable")
        self.assertFalse(is_test_record(rec))


class FixtureFilteringTests(IsolatedLockDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # 5 fixtures + 3 real business records (1 failed)
        for i in range(5):
            _write_raw(_fixture_record(agent_id="router-test", elapsed_ms=1.0))
        _write_raw(_real_record(status="executed", elapsed_ms=10.0))
        _write_raw(_real_record(status="executed", elapsed_ms=20.0))
        _write_raw(_real_record(status="failed", elapsed_ms=5.0,
                                code="target_unavailable"))

    def test_fixtures_excluded_and_real_stats_recomputed(self):
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.total_actions, 3)
        self.assertEqual(rep.real_records_analyzed, 3)
        self.assertEqual(rep.excluded_test_records, 5)
        self.assertEqual(rep.succeeded, 2)
        self.assertEqual(rep.failed, 1)
        self.assertEqual(rep.success_rate, round(2 / 3, 4))
        self.assertEqual(rep.avg_latency_ms, round((10.0 + 20.0 + 5.0) / 3, 2))
        self.assertEqual(rep.max_latency_ms, 20.0)
        self.assertEqual(rep.failure_codes.get("target_unavailable"), 1)
        self.assertTrue(any("已排除 5 条测试夹具" in f for f in rep.findings))

    def test_include_test_records_restores_raw_window(self):
        rep = run_retrospect(limit=200, include_test_records=True)
        self.assertEqual(rep.total_actions, 8)
        self.assertEqual(rep.excluded_test_records, 0)
        self.assertEqual(rep.succeeded, 7)

    def test_to_dict_carries_audit_fields(self):
        d = run_retrospect(limit=200).to_dict()
        self.assertIn("excluded_test_records", d)
        self.assertIn("real_records_analyzed", d)
        self.assertEqual(d["excluded_test_records"], 5)


class TakeoverFixtureFilteringTests(IsolatedLockDirMixin, unittest.TestCase):
    """lock_takeovers must obey the same fixture exclusion as every other metric.

    Regression: it used to count every `"takeover"` line in events.jsonl, so a
    report that excludes 2,509 fixture trajectories could still advertise a
    takeover count inflated by unit-test locks — two numbers in one payload
    built on contradictory rules.
    """

    def _write_events(self, events: list[dict]) -> None:
        p = Path(lock_dir()) / "events.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            for ev in events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    def test_fixture_takeovers_excluded_and_counted_separately(self):
        self._write_events([
            {"ts": 1.0, "event": "takeover", "key": "test-key-1", "agent": "t"},
            {"ts": 2.0, "event": "takeover", "key": "test-key-2", "agent": "a"},
            {"ts": 3.0, "event": "takeover", "key": "target_window_1_2",
             "agent": "acf-daemon-cron"},
        ])
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.lock_takeovers, 1)
        self.assertEqual(rep.excluded_test_takeovers, 2)

    def test_include_test_records_restores_raw_takeover_count(self):
        self._write_events([
            {"ts": 1.0, "event": "takeover", "key": "test-key-1", "agent": "t"},
            {"ts": 2.0, "event": "takeover", "key": "target_window_1_2",
             "agent": "acf-daemon-cron"},
        ])
        rep = run_retrospect(limit=200, include_test_records=True)
        self.assertEqual(rep.lock_takeovers, 2)
        self.assertEqual(rep.excluded_test_takeovers, 0)

    def test_non_takeover_events_are_not_counted(self):
        self._write_events([
            {"ts": 1.0, "event": "acquired", "key": "k", "agent": "acf-daemon-cron"},
            {"ts": 2.0, "event": "released", "key": "k", "agent": "acf-daemon-cron"},
        ])
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.lock_takeovers, 0)
        self.assertEqual(rep.excluded_test_takeovers, 0)

    def test_to_dict_exposes_excluded_takeovers(self):
        self._write_events([
            {"ts": 1.0, "event": "takeover", "key": "test-key-1", "agent": "t"},
        ])
        d = run_retrospect(limit=200).to_dict()
        self.assertIn("excluded_test_takeovers", d)
        self.assertEqual(d["excluded_test_takeovers"], 1)


class AllFixtureWindowTests(IsolatedLockDirMixin, unittest.TestCase):
    def test_no_healthy_false_positive_when_window_is_all_fixtures(self):
        for _ in range(4):
            _write_raw(_fixture_record(agent_id="agent-A", source="dogfood-d"))
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.total_actions, 0)
        self.assertEqual(rep.real_records_analyzed, 0)
        self.assertEqual(rep.excluded_test_records, 4)
        self.assertEqual(rep.success_rate, 0.0)
        joined = "\n".join(rep.findings)
        self.assertNotIn("全部健康", joined)
        self.assertIn("无真实业务轨迹", joined)
        self.assertIn("已排除 4 条测试夹具记录", joined)

    def test_empty_log_reports_no_records(self):
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.total_actions, 0)
        self.assertEqual(rep.excluded_test_records, 0)
        self.assertIn("尚无轨迹记录", "\n".join(rep.findings))


class SelectorRequiredAttributionTests(IsolatedLockDirMixin, unittest.TestCase):
    """`selector_required` must be attributed, not just counted.

    Regression (r1123): the code reached `failure_codes` and stopped there --
    no finding, no next_iteration -- so a caller-contract error stayed
    invisible in every 20-minute digest while still dragging the success rate.
    It must also never be mis-attributed as a dead HWND (target_unavailable).
    """

    def test_selector_required_produces_finding_and_next_iteration(self):
        _write_raw(_real_record(status="executed", elapsed_ms=10.0))
        _write_raw(_real_record(status="failed", elapsed_ms=0.11,
                                code="selector_required"))
        _write_raw(_real_record(status="failed", elapsed_ms=2.67,
                                code="selector_required"))

        rep = run_retrospect(limit=200)
        self.assertEqual(rep.failure_codes.get("selector_required"), 2)
        self.assertEqual(rep.total_actions, 3)

        joined_f = "\n".join(rep.findings)
        self.assertIn("selector_required", joined_f)
        self.assertIn("2 次", joined_f)
        # must not be blamed on a dead window
        self.assertNotIn("句柄失效/不可用", joined_f)

        joined_n = "\n".join(rep.next_iterations)
        self.assertIn("selector", joined_n)
        # r1150 closed this: the entry point now injects a hint instead of
        # early-rejecting. The digest must reflect the closed state and must
        # never re-suggest the rejected early-reject approach.
        self.assertIn("已闭环", joined_n)
        self.assertIn("hint", joined_n)
        self.assertNotIn("早拒并回传可操作提示", joined_n)
        self.assertNotIn("需在入口侧", joined_n)

    def test_selector_required_absent_emits_nothing(self):
        _write_raw(_real_record(status="executed", elapsed_ms=10.0))
        rep = run_retrospect(limit=200)
        joined = "\n".join(rep.findings) + "\n".join(rep.next_iterations)
        self.assertNotIn("selector_required", joined)

    def test_selector_required_alongside_dead_hwnd_keeps_both(self):
        _write_raw(_real_record(status="failed", elapsed_ms=0.14,
                                code="target_unavailable"))
        _write_raw(_real_record(status="failed", elapsed_ms=0.11,
                                code="selector_required"))
        rep = run_retrospect(limit=200)
        joined_f = "\n".join(rep.findings)
        self.assertIn("target_unavailable", joined_f)
        self.assertIn("selector_required", joined_f)


class UnknownKeyAttributionTests(IsolatedLockDirMixin, unittest.TestCase):
    """`unknown_key` must be attributed, not just counted (r1240).

    Regression mirror of r1123 (selector_required): the code reached
    failure_codes but produced no finding/next_iteration. Production evidence:
    trajectory line 3668 (2026-12-01 01:33) -- the caller followed the r1150
    hint to backend='win32' and failed here with zero guidance.
    """

    def test_unknown_key_produces_finding_and_next_iteration(self):
        _write_raw(_real_record(status="executed", elapsed_ms=10.0))
        _write_raw(_real_record(status="failed", elapsed_ms=0.74,
                                code="unknown_key"))

        rep = run_retrospect(limit=200)
        self.assertEqual(rep.failure_codes.get("unknown_key"), 1)
        self.assertEqual(rep.total_actions, 2)

        joined_f = "\n".join(rep.findings)
        self.assertIn("unknown_key", joined_f)
        self.assertIn("1 次", joined_f)
        # guidance must name the actual fix: separate list items
        self.assertIn("分项传入", joined_f)

        joined_n = "\n".join(rep.next_iterations)
        self.assertIn("unknown_key", joined_n)
        self.assertIn("已闭环", joined_n)
        self.assertIn("r1240", joined_n)
        self.assertIn("keys", joined_n)

    def test_unknown_key_absent_emits_nothing(self):
        _write_raw(_real_record(status="executed", elapsed_ms=10.0))
        rep = run_retrospect(limit=200)
        joined = "\n".join(rep.findings) + "\n".join(rep.next_iterations)
        self.assertNotIn("unknown_key", joined)

    def test_unknown_key_alongside_selector_required_keeps_both(self):
        _write_raw(_real_record(status="failed", elapsed_ms=0.11,
                                code="selector_required"))
        _write_raw(_real_record(status="failed", elapsed_ms=0.74,
                                code="unknown_key"))
        rep = run_retrospect(limit=200)
        joined_f = "\n".join(rep.findings)
        self.assertIn("selector_required", joined_f)
        self.assertIn("unknown_key", joined_f)


class KeysForwardingTests(IsolatedLockDirMixin, unittest.TestCase):
    """record_trajectory must forward details['keys'] when present (r1240).

    Line 3668's post-mortem was blind: the rejected key names lived only in
    the MCP response and were dropped from the trajectory record.
    """

    def _action(self):
        return Action(
            action_id="r1240-uk", agent_id="t", source="semantic", kind="hotkey",
            target=Target(kind="window", pid=1, window_id=1),
            parameters={"keys": ["ctrl+alt+delete"]}, delivery_mode="background",
        )

    def test_keys_forwarded_when_present(self):
        res = BackendResult(status="failed", action_id="r1240-uk",
                            backend="win32",
                            details={"code": "unknown_key",
                                     "keys": ["ctrl+alt+delete"]})
        record_trajectory(self._action(), res, elapsed_ms=0.74)
        recs = [json.loads(l) for l in
                Path(trajectory_path()).read_text(encoding="utf-8").splitlines()
                if l.strip()]
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0].get("keys"), ["ctrl+alt+delete"])
        self.assertEqual(recs[0].get("code"), "unknown_key")

    def test_keys_absent_keeps_record_shape(self):
        res = BackendResult(status="executed", action_id="r1240-ok",
                            backend="dry-run", details={"dry_run": True})
        record_trajectory(self._action(), res, elapsed_ms=1.0)
        recs = [json.loads(l) for l in
                Path(trajectory_path()).read_text(encoding="utf-8").splitlines()
                if l.strip()]
        self.assertEqual(len(recs), 1)
        self.assertNotIn("keys", recs[0])
        # core shape unchanged: baseline keys all still present
        for k in ("ts", "action_id", "agent_id", "source", "kind", "status",
                  "elapsed_ms", "code", "dispatch", "target_check_ms"):
            self.assertIn(k, recs[0])


class HealthFallbackConsistencyTests(IsolatedLockDirMixin, unittest.TestCase):
    """The "全部健康" fallback must never contradict its own success rate.

    Regression (r1123): it fired on `not findings`, i.e. whenever no code had
    an attribution branch. A window with 2 failures on an unbranched code
    printed "最近 3 步真实操控全部健康（成功率 33.3%）".
    """

    def test_unknown_failure_code_never_claims_healthy(self):
        _write_raw(_real_record(status="executed", elapsed_ms=10.0))
        _write_raw(_real_record(status="failed", elapsed_ms=1.0,
                                code="some_future_code"))
        _write_raw(_real_record(status="failed", elapsed_ms=1.0,
                                code="some_future_code"))
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.failed, 2)
        self.assertLess(rep.success_rate, 1.0)
        joined_f = "\n".join(rep.findings)
        self.assertNotIn("全部健康", joined_f)
        self.assertIn("some_future_code", joined_f)
        self.assertIn("不给健康结论", joined_f)
        self.assertIn("some_future_code", "\n".join(rep.next_iterations))

    def test_blocked_only_window_never_claims_healthy(self):
        _write_raw(_real_record(status="blocked", elapsed_ms=1.0,
                                code="some_future_code"))
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.blocked, 1)
        self.assertNotIn("全部健康", "\n".join(rep.findings))

    def test_truly_healthy_window_still_says_healthy(self):
        _write_raw(_real_record(status="executed", elapsed_ms=10.0))
        _write_raw(_real_record(status="executed", elapsed_ms=12.0))
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.failed, 0)
        self.assertEqual(rep.blocked, 0)
        joined_f = "\n".join(rep.findings)
        self.assertIn("全部健康", joined_f)
        self.assertIn("成功率 100.0%", joined_f)


class MalformedRecordTests(IsolatedLockDirMixin, unittest.TestCase):
    """A torn append (lone "}" from an interrupted write) must not blank the report."""

    def test_malformed_line_skipped_and_reported(self):
        _write_raw(_real_record(status="executed", elapsed_ms=10.0))
        p = Path(trajectory_path())
        with p.open("a", encoding="utf-8") as f:
            f.write("}\n")
        _write_raw(_real_record(status="executed", elapsed_ms=20.0))

        rep = run_retrospect(limit=200)
        self.assertEqual(rep.total_actions, 2)
        self.assertEqual(rep.malformed_records, 1)
        self.assertEqual(rep.succeeded, 2)
        self.assertEqual(rep.success_rate, 1.0)
        self.assertTrue(any("损坏轨迹行" in f for f in rep.findings))

    def test_malformed_only_window_does_not_crash(self):
        p = Path(trajectory_path())
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("}\nnot json\n", encoding="utf-8")
        rep = run_retrospect(limit=200)
        self.assertEqual(rep.total_actions, 0)
        self.assertEqual(rep.malformed_records, 2)
        self.assertIn("尚无轨迹记录", "\n".join(rep.findings))


if __name__ == "__main__":
    unittest.main()
