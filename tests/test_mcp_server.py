# -*- coding: utf-8 -*-
"""Stdio JSON-RPC integration tests for the built-in `acf mcp` server."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")

try:
    from ._isolation import IsolatedLockDirMixin
except ImportError:  # direct script execution
    from _isolation import IsolatedLockDirMixin

EXPECTED_TOOLS = {
    "acf_list_windows",
    "acf_uia_observe",
    "acf_capture_window_offscreen",
    "acf_execute_background_action",
    "acf_park_window",
    "acf_locks_list",
    "acf_todesk_status",
    "acf_retrospect",
}


class BuiltinMcpServerTests(IsolatedLockDirMixin, unittest.TestCase):
    """The MCP server runs in a subprocess that inherits os.environ, so the mixin
    on the parent class is what keeps that child's ACF_LOCK_DIR inside a temp dir.
    Today every tools/call here is a blocked path (no trajectory is written), but
    adding a success-path case later would silently append to the production
    log without this.
    """

    def setUp(self) -> None:
        super().setUp()
        env = dict(os.environ)
        env["PYTHONPATH"] = SRC_DIR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "agent_control_fabric", "mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
        )

    def tearDown(self) -> None:
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)
        super().tearDown()

    def _rpc(self, method: str, params: dict | None = None, req_id: int | None = 1) -> dict | None:
        msg: dict = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            msg["id"] = req_id
        if params is not None:
            msg["params"] = params
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()
        if req_id is None:
            return None
        line = self.proc.stdout.readline()
        self.assertTrue(line, f"EOF from MCP server on method={method}")
        return json.loads(line)

    def test_initialize_tools_list_and_foreground_guard(self) -> None:
        init = self._rpc(
            "initialize",
            {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
            req_id=1,
        )
        assert init is not None
        self.assertEqual(init["result"]["serverInfo"]["name"], "agent-control-fabric")
        self._rpc("notifications/initialized", {}, req_id=None)

        listed = self._rpc("tools/list", {}, req_id=2)
        assert listed is not None
        names = {t["name"] for t in listed["result"]["tools"]}
        self.assertTrue(EXPECTED_TOOLS.issubset(names))

        # Foreground delivery must be hard-rejected by the MCP server
        blocked = self._rpc(
            "tools/call",
            {
                "name": "acf_execute_background_action",
                "arguments": {"window_id": 1234, "kind": "click", "delivery_mode": "foreground"},
            },
            req_id=3,
        )
        assert blocked is not None
        self.assertTrue(blocked["result"]["isError"])
        payload = json.loads(blocked["result"]["content"][0]["text"])
        self.assertEqual(payload["code"], "foreground_not_allowed")


if __name__ == "__main__":
    unittest.main()
