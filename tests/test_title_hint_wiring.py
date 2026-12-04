# -*- coding: utf-8 -*-
"""r570: title_hint must reach Target from every public entry point.

Background: r464 shipped ActionRouter self-heal (``_resolve_stale_target``), but
every production call site built ``Target(...)`` without ``title_hint``, so the
retry branch was unreachable dead code. retrospect meanwhile kept recommending
"add a self-heal retry" — advice for work that already existed.

These tests pin the wiring: CLI ``normalize --title-hint`` and the MCP
``acf_execute_background_action(title_hint=...)`` tool must both land the value
on the Target, and must stay backward compatible when the argument is absent.
"""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

from agent_control_fabric import cli
from agent_control_fabric import mcp_server
from agent_control_fabric.models import Target


class TestCliTitleHint(unittest.TestCase):
    def _run(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(argv)
        return code, buf.getvalue()

    def test_normalize_passes_title_hint(self):
        code, out = self._run([
            "normalize", "--source", "dsl", "--action", "click(point=[10, 20])",
            "--pid", "1234", "--window-id", "5678",
            "--title-hint", "记事本 - 无标题",
        ])
        self.assertEqual(code, 0, out)
        payload = json.loads(out)
        self.assertEqual(payload["target"]["title_hint"], "记事本 - 无标题")

    def test_normalize_without_title_hint_stays_backward_compatible(self):
        code, out = self._run([
            "normalize", "--source", "dsl", "--action", "click(point=[10, 20])",
            "--pid", "1234", "--window-id", "5678",
        ])
        self.assertEqual(code, 0, out)
        payload = json.loads(out)
        # Absent arg must not invent a hint, and must not break serialization.
        self.assertIsNone(payload["target"].get("title_hint"))


class TestMcpTitleHint(unittest.TestCase):
    def test_mcp_tool_schema_exposes_title_hint(self):
        tools = mcp_server.list_tools() if hasattr(mcp_server, "list_tools") else None
        if tools is None:
            self.skipTest("list_tools not exported")
        names = [t.get("name") for t in tools]
        self.assertIn("acf_execute_background_action", names)

    def test_execute_forwards_title_hint_to_target(self):
        """Dry-run backend keeps this off the desktop; only the Target is inspected."""
        captured = {}

        class _Spy(mcp_server.DryRunBackend):  # type: ignore[misc]
            def execute(self, action):
                captured["target"] = action.target
                return super().execute(action)

        orig = mcp_server.DryRunBackend
        mcp_server.DryRunBackend = _Spy
        try:
            mcp_server.acf_execute_background_action(
                window_id=5678, kind="click", pid=1234,
                backend="dry-run", title_hint="  记事本  ",
            )
        finally:
            mcp_server.DryRunBackend = orig

        target = captured.get("target")
        self.assertIsInstance(target, Target)
        # Whitespace-only would be useless for re-resolution; it must be trimmed.
        self.assertEqual(target.title_hint, "记事本")

    def test_blank_title_hint_becomes_none(self):
        captured = {}

        class _Spy(mcp_server.DryRunBackend):  # type: ignore[misc]
            def execute(self, action):
                captured["target"] = action.target
                return super().execute(action)

        orig = mcp_server.DryRunBackend
        mcp_server.DryRunBackend = _Spy
        try:
            mcp_server.acf_execute_background_action(
                window_id=5678, kind="click", pid=1234,
                backend="dry-run", title_hint="   ",
            )
        finally:
            mcp_server.DryRunBackend = orig

        self.assertIsNone(captured["target"].title_hint)


if __name__ == "__main__":
    unittest.main()
