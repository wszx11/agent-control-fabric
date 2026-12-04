# -*- coding: utf-8 -*-
"""Tests for cross-process atomic JSONL append.

The regression this guards: ``os.open(O_APPEND)`` + ``os.write`` is not atomic on
Windows (the CRT seeks then writes), so concurrent audit writers overwrote each
other's tails and left fragment lines such as ``}}`` in the live
``_locks/events.jsonl``. ``append_line`` serialises writers on a byte lock and
places the write offset itself.

The multi-process test is the point of this file: a single-process test would
pass against the old broken implementation.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_control_fabric.jsonl_append import append_json_line, append_line  # noqa: E402

_CHILD = r'''
import json, os, sys
sys.path.insert(0, sys.argv[3])
from agent_control_fabric.jsonl_append import append_line
path, tag, n = sys.argv[1], sys.argv[2], int(sys.argv[4])
for i in range(n):
    rec = {"ts": 1.0, "event": "acquired", "key": "target_window_%d_%d" % (os.getpid(), i),
           "agent": tag, "owner": {"key": "k%d" % i, "agent": tag, "pid": os.getpid(),
           "boot": "HOST:%08x" % i, "token": "%032x" % i, "acquired_at": 1.0,
           "ttl": 30.0, "note": "padding padding padding padding padding"}}
    append_line(path, (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
'''


class SingleProcessTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="acf_jsonl_")
        self.path = os.path.join(self.dir, "events.jsonl")

    def test_appends_parseable_lines(self):
        for i in range(5):
            append_json_line(self.path, json.dumps({"i": i}))
        lines = Path(self.path).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 5)
        self.assertEqual([json.loads(l)["i"] for l in lines], list(range(5)))

    def test_adds_missing_newline(self):
        append_line(self.path, b'{"i": 1}')
        append_line(self.path, b'{"i": 2}')
        lines = Path(self.path).read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(l)["i"] for l in lines], [1, 2])

    def test_creates_missing_parent_dir_is_caller_job(self):
        """append_line does not mkdir - callers own directory creation."""
        missing = os.path.join(self.dir, "nope", "events.jsonl")
        with self.assertRaises(OSError):
            append_line(missing, b'{"i": 1}\n')


class MultiProcessAtomicityTests(unittest.TestCase):
    """6 writers x 150 records: every record must survive and parse."""

    PROCS = 6
    PER_PROC = 150

    def test_concurrent_appends_lose_nothing(self):
        d = tempfile.mkdtemp(prefix="acf_jsonl_mp_")
        child = os.path.join(d, "child.py")
        Path(child).write_text(_CHILD, encoding="utf-8")
        target = os.path.join(d, "events.jsonl")
        src = str(Path(__file__).resolve().parents[1] / "src")

        procs = [
            subprocess.Popen(
                [sys.executable, child, target, "agent-%d" % k, src, str(self.PER_PROC)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            for k in range(self.PROCS)
        ]
        for p in procs:
            _, err = p.communicate()
            self.assertEqual(p.returncode, 0, err.decode("utf-8", "replace")[:400])

        expected = self.PROCS * self.PER_PROC
        lines = [l for l in Path(target).read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual(len(lines), expected, "records were lost or interleaved")

        bad = []
        keys = set()
        for i, line in enumerate(lines, 1):
            try:
                rec = json.loads(line)
            except ValueError:
                bad.append((i, line[:60]))
                continue
            keys.add(rec["key"])
        self.assertEqual(bad, [], "unparseable fragment lines written")
        self.assertEqual(len(keys), expected, "duplicate/overwritten keys")


if __name__ == "__main__":
    unittest.main()
