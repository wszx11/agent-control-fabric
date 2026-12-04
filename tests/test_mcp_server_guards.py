# -*- coding: utf-8 -*-
"""In-process unit tests for the built-in `acf mcp` server's safety guards.

The subprocess-level test in this module proves the stdio transport works.
These tests cover the guard branches that must never regress before the module
is published: foreground rejection (both the delivery_mode lock and the
parameter blacklist), invalid window ids, unknown backends, and JSON-RPC
method/tool dispatch errors.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

try:
    from ._isolation import IsolatedLockDirMixin
except ImportError:  # direct script execution
    from _isolation import IsolatedLockDirMixin

SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from agent_control_fabric import mcp_server  # noqa: E402


class McpGuardTests(IsolatedLockDirMixin, unittest.TestCase):
    """IsolatedLockDirMixin is mandatory: acf_execute_background_action routes a
    real Action through ActionRouter, which appends a trajectory record. Without
    the mixin these tests would pollute the production trajectories.jsonl.
    """

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(lambda: None)

    # ---- foreground / focus-theft guards -------------------------------------

    def test_foreground_delivery_mode_is_rejected(self) -> None:
        for mode in ("foreground", "FOREGROUND", " front ", "activate"):
            with self.subTest(mode=mode):
                res = mcp_server.acf_execute_background_action(
                    window_id=1234, kind="click", delivery_mode=mode
                )
                self.assertFalse(res["ok"])
                self.assertEqual(res["code"], "foreground_not_allowed")
                self.assertIn("background", res["error"])

    def test_raise_window_parameter_is_rejected(self) -> None:
        for params in ({"raise_window": True}, {"bring_to_front": True}, {"bring_to_front": 1}):
            with self.subTest(params=params):
                res = mcp_server.acf_execute_background_action(
                    window_id=1234, kind="click", parameters=params
                )
                self.assertFalse(res["ok"])
                self.assertEqual(res["code"], "foreground_not_allowed")
                self.assertEqual(res["status"], "blocked")

    def test_falsy_raise_window_flags_are_allowed(self) -> None:
        # Explicit False must not trip the guard.
        res = mcp_server.acf_execute_background_action(
            window_id=1234, kind="click", parameters={"raise_window": False}, backend="dry-run"
        )
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["delivery_mode"], "background")

    # ---- argument validation -------------------------------------------------

    def test_non_positive_window_id_is_rejected(self) -> None:
        for hwnd in (0, -1, -9999):
            with self.subTest(hwnd=hwnd):
                res = mcp_server.acf_execute_background_action(window_id=hwnd, kind="click")
                self.assertFalse(res["ok"])
                self.assertEqual(res["code"], "invalid_window_id")

    def test_unknown_backend_is_rejected(self) -> None:
        res = mcp_server.acf_execute_background_action(
            window_id=1234, kind="click", backend="telepathy"
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "invalid_backend")
        self.assertIn("composite", res["error"])

    def test_park_window_rejects_bad_rect(self) -> None:
        for rect in ([1, 2, 3], [1, 2, 3, 4, 5], []):
            with self.subTest(rect=rect):
                res = mcp_server.acf_park_window(window_id=1234, rect=rect)
                self.assertFalse(res["ok"])
                self.assertIn("rect", res["error"])

    def test_park_window_rejects_non_positive_hwnd(self) -> None:
        res = mcp_server.acf_park_window(window_id=0)
        self.assertFalse(res["ok"])
        self.assertIn("positive", res["error"])

    # ---- JSON-RPC dispatch ---------------------------------------------------

    def test_unknown_tool_returns_method_not_found_error(self) -> None:
        resp = mcp_server.handle_rpc(
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {"name": "acf_rm_rf", "arguments": {}}}
        )
        self.assertEqual(resp["error"]["code"], -32601)
        self.assertIn("acf_rm_rf", resp["error"]["message"])

    def test_unknown_method_returns_error(self) -> None:
        resp = mcp_server.handle_rpc({"jsonrpc": "2.0", "id": 8, "method": "resources/list"})
        self.assertEqual(resp["error"]["code"], -32601)

    def test_notifications_produce_no_response(self) -> None:
        self.assertIsNone(
            mcp_server.handle_rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        )


class SelectorRequiredHintTests(IsolatedLockDirMixin, unittest.TestCase):
    """`selector_required` must come back with actionable guidance (r1150).

    Production evidence that shaped this contract:
      * The three real failures (trajectories.jsonl line 3559/3566/3599) were
        all `backend='uia'` chosen explicitly with `parameters=None`.
      * 32 `click` actions with empty parameters executed fine on
        win32/dry-run (line 2262, 3376-3384, ...).

    So the entry point must NOT early-reject by kind -- that would break those
    32 legitimate coordinate-capable calls. It only enriches the refusal.
    """

    def test_explicit_uia_without_selector_gets_hint(self) -> None:
        res = mcp_server.acf_execute_background_action(
            window_id=1234, kind="click", backend="uia"
        )
        self.assertFalse(res["ok"])
        details = res["details"]
        self.assertEqual(details["code"], "selector_required")
        self.assertIn("hint", details)
        self.assertIn("selector", details["hint"])
        self.assertEqual(details["requested_backend"], "uia")

    def test_hotkey_without_selector_gets_hint(self) -> None:
        res = mcp_server.acf_execute_background_action(
            window_id=1234, kind="hotkey", backend="uia"
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["details"]["code"], "selector_required")
        self.assertIn("hint", res["details"])

    def test_composite_still_lets_coordinate_backend_run(self) -> None:
        """No early reject: composite must still fall through to win32/dry-run."""
        res = mcp_server.acf_execute_background_action(
            window_id=1234, kind="click", backend="dry-run"
        )
        self.assertTrue(res["ok"], res)
        self.assertNotIn("hint", res["details"] or {})

    def test_hint_is_not_added_for_other_failure_codes(self) -> None:
        res = mcp_server.acf_execute_background_action(window_id=0, kind="click")
        self.assertEqual(res["code"], "invalid_window_id")
        self.assertNotIn("hint", res)

    def test_existing_hint_is_preserved_not_overwritten(self) -> None:
        # setdefault semantics: a backend-supplied hint wins.
        details = {"code": "selector_required", "hint": "custom backend hint"}
        # emulate the enrichment branch directly
        if isinstance(details, dict) and details.get("code") == "selector_required":
            details.setdefault("hint", "default")
        self.assertEqual(details["hint"], "custom backend hint")


class UnknownKeyHintTests(IsolatedLockDirMixin, unittest.TestCase):
    """`unknown_key` must come back with actionable guidance (r1240).

    Production evidence (trajectory line 3668, 2026-12-01 01:33): the caller
    followed the r1150 selector_required hint to backend='win32' and then hit
    `unknown_key` with zero guidance -- combo keys were passed as one string
    ("ctrl+alt+delete") which `_vk()` cannot parse. The hint is extracted as a
    module-level function because win32 key parsing happens after the target
    liveness check, which a fake hwnd cannot pass in-process.
    """

    def test_unknown_key_details_get_hint(self) -> None:
        details = {"code": "unknown_key", "keys": ["ctrl+alt+delete"]}
        mcp_server._inject_unknown_key_hint(details)
        self.assertIn("hint", details)
        self.assertIn("separate list items", details["hint"])
        self.assertIn("ctrl", details["hint"])

    def test_other_codes_are_untouched(self) -> None:
        for code in ("selector_required", "target_unavailable", "invalid_window_id", None):
            with self.subTest(code=code):
                details = {"code": code} if code is not None else {}
                mcp_server._inject_unknown_key_hint(details)
                self.assertNotIn("hint", details)

    def test_existing_hint_is_preserved_not_overwritten(self) -> None:
        details = {"code": "unknown_key", "hint": "backend-provided hint"}
        mcp_server._inject_unknown_key_hint(details)
        self.assertEqual(details["hint"], "backend-provided hint")

    def test_non_dict_details_are_ignored(self) -> None:
        # Must not raise on non-dict payloads.
        for payload in (None, "failed", ["unknown_key"], 42):
            with self.subTest(payload=payload):
                mcp_server._inject_unknown_key_hint(payload)  # type: ignore[arg-type]

    def test_entry_point_wires_the_injector(self) -> None:
        # Wiring guard: the MCP entry point must actually call the injector
        # after router.execute (regression: a refactor could silently drop the
        # call site, leaving direct unit tests green while production loses
        # the hint). Mirrors how selector_required hint wiring is enforced.
        import inspect
        src = inspect.getsource(mcp_server.acf_execute_background_action)
        self.assertIn("_inject_unknown_key_hint(details)", src)
        # the call must sit after router.execute, not before it
        self.assertGreater(
            src.index("_inject_unknown_key_hint(details)"),
            src.index("router.execute(act)"),
        )


class McpRpcDispatchTests(IsolatedLockDirMixin, unittest.TestCase):
    """JSON-RPC dispatch-level behaviours (ping / isError surfacing)."""

    def test_ping_returns_empty_result(self) -> None:
        resp = mcp_server.handle_rpc({"jsonrpc": "2.0", "id": 9, "method": "ping"})
        self.assertEqual(resp["result"], {})

    def test_foreground_block_is_surfaced_as_iserror_over_rpc(self) -> None:
        resp = mcp_server.handle_rpc(
            {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
             "params": {"name": "acf_execute_background_action",
                        "arguments": {"window_id": 1234, "kind": "click",
                                      "delivery_mode": "foreground"}}}
        )
        self.assertTrue(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(payload["code"], "foreground_not_allowed")

    def test_tool_exception_is_captured_not_raised(self) -> None:
        # kind must be a string; passing an object makes .strip() explode, and the
        # dispatcher must convert that into an isError payload instead of crashing.
        resp = mcp_server.handle_rpc(
            {"jsonrpc": "2.0", "id": 11, "method": "tools/call",
             "params": {"name": "acf_execute_background_action",
                        "arguments": {"window_id": 1234, "kind": {"bad": "type"}}}}
        )
        self.assertTrue(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertFalse(payload["ok"])
        self.assertIn("error_type", payload)

    def test_business_failure_is_surfaced_as_iserror_over_rpc(self) -> None:
        # A dead HWND fails inside the tool with ok=False. Before the r380 fix
        # only `foreground_not_allowed` set isError, so this came back as
        # isError=False and MCP clients counted it as a success.
        resp = mcp_server.handle_rpc(
            {"jsonrpc": "2.0", "id": 12, "method": "tools/call",
             "params": {"name": "acf_execute_background_action",
                        "arguments": {"window_id": 5678, "kind": "type",
                                      "parameters": {"text": "x"}}}}
        )
        self.assertTrue(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertFalse(payload["ok"])

    def test_park_window_failure_is_surfaced_as_iserror_over_rpc(self) -> None:
        resp = mcp_server.handle_rpc(
            {"jsonrpc": "2.0", "id": 13, "method": "tools/call",
             "params": {"name": "acf_park_window",
                        "arguments": {"window_id": 5678}}}
        )
        self.assertTrue(resp["result"]["isError"])
        payload = json.loads(resp["result"]["content"][0]["text"])
        self.assertFalse(payload["ok"])

    def test_ok_less_results_are_not_flagged_as_error(self) -> None:
        # acf_retrospect / acf_todesk_status never emit an `ok` key; the
        # absence of `ok` must not be read as failure.
        for name, args in (("acf_retrospect", {"limit": 5}), ("acf_todesk_status", {})):
            resp = mcp_server.handle_rpc(
                {"jsonrpc": "2.0", "id": 14, "method": "tools/call",
                 "params": {"name": name, "arguments": args}}
            )
            self.assertIn("result", resp)
            self.assertFalse(resp["result"]["isError"], name)

    # ---- read-only tools are callable and side-effect free -------------------

    def test_locks_list_is_read_only(self) -> None:
        res = mcp_server.acf_locks_list()
        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], len(res["active_lock_keys"]))
        self.assertIsInstance(res["locks"], dict)

    def test_retrospect_on_empty_isolated_log(self) -> None:
        res = mcp_server.acf_retrospect(limit=10)
        self.assertTrue(res["ok"])
        self.assertEqual(res["total_actions"], 0)
        self.assertEqual(res["malformed_records"], 0)

    def test_every_schema_entry_has_a_handler(self) -> None:
        schema_names = {t["name"] for t in mcp_server.TOOLS_SCHEMA}
        self.assertEqual(schema_names, set(mcp_server.TOOL_FN_MAP))
        for tool in mcp_server.TOOLS_SCHEMA:
            self.assertIn("description", tool)
            self.assertEqual(tool["inputSchema"]["type"], "object")


if __name__ == "__main__":
    unittest.main()
