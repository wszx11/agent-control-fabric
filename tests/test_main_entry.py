# -*- coding: utf-8 -*-
"""Entry-point contract tests for the package.

`__main__.py` used to call `raise SystemExit(main())` at module scope. That made
`import agent_control_fabric.__main__` run argparse, which then exited the
interpreter with `SystemExit(2)` because the `command` subparser is required.
Anything that walks the package (test collectors, introspection tooling, docs
builders) would have killed the process. These tests pin the guard in place.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")

try:
    from ._isolation import IsolatedLockDirMixin
except ImportError:  # direct script execution
    from _isolation import IsolatedLockDirMixin


class MainModuleGuardTests(IsolatedLockDirMixin, unittest.TestCase):
    """Importing the package's __main__ must not run the CLI."""

    def _run(self, code: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PYTHONPATH"] = SRC_DIR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        return subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=120,
        )

    def test_importing_main_module_does_not_exit(self) -> None:
        proc = self._run(
            "import agent_control_fabric.__main__\n"
            "print('IMPORT_SURVIVED')\n"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("IMPORT_SURVIVED", proc.stdout)
        self.assertNotIn("SystemExit", proc.stdout)

    def test_python_dash_m_still_reaches_the_cli(self) -> None:
        """The guard must not break the actual `python -m` entry point."""
        env = dict(os.environ)
        env["PYTHONPATH"] = SRC_DIR
        proc = subprocess.run(
            [sys.executable, "-m", "agent_control_fabric", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("mcp", proc.stdout)


class VersionFlagTests(IsolatedLockDirMixin, unittest.TestCase):
    """`acf --version` must work and must not be a second source of truth."""

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["PYTHONPATH"] = SRC_DIR
        return subprocess.run(
            [sys.executable, "-m", "agent_control_fabric", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=120,
        )

    def _package_version(self) -> str:
        env = dict(os.environ)
        env["PYTHONPATH"] = SRC_DIR
        proc = subprocess.run(
            [sys.executable, "-c", "import agent_control_fabric as m; print(m.__version__)"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=120,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def test_version_flag_exits_zero_and_prints_version(self) -> None:
        proc = self._run("--version")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(self._package_version(), proc.stdout)

    def test_version_flag_does_not_require_a_subcommand(self) -> None:
        """`--version` alone must not trip argparse's required `command`."""
        proc = self._run("--version")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("the following arguments are required", proc.stderr)

    def test_help_description_uses_the_same_version(self) -> None:
        proc = self._run("--help")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"v{self._package_version()}", proc.stdout)
        self.assertIn("--version", proc.stdout)

    def test_version_is_not_hardcoded_in_cli_source(self) -> None:
        """Guard against reintroducing a literal version string in cli.py.

        Scans for the bare version string, not just the quoted forms: the
        original guard only matched `"0.5.2"` / `'0.5.2'` and was therefore
        bypassed by the module docstring's `(v0.5.2)`.
        """
        source = (Path(SRC_DIR) / "agent_control_fabric" / "cli.py").read_text(encoding="utf-8")
        self.assertNotIn(self._package_version(), source)

    def test_no_module_hardcodes_the_version_outside_init(self) -> None:
        """`__init__.py` is the only place a version literal may appear.

        Any other module carrying a copy will drift on the next release, and
        docstrings are the easiest place to miss.
        """
        version = self._package_version()
        pkg_dir = Path(SRC_DIR) / "agent_control_fabric"
        offenders = []
        for path in sorted(pkg_dir.rglob("*.py")):
            if path.name == "__init__.py":
                continue
            if version in path.read_text(encoding="utf-8"):
                offenders.append(path.name)
        self.assertEqual(offenders, [], f"version {version} hardcoded in: {offenders}")

    def test_package_version_matches_pyproject(self) -> None:
        """Packaged metadata and runtime `__version__` must agree.

        Without this, a wheel can declare 0.5.3 in its metadata while
        `acf --version` still prints 0.5.2.
        """
        pyproject = Path(SRC_DIR).parent / "pyproject.toml"
        text = pyproject.read_text(encoding="utf-8")
        match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
        self.assertIsNotNone(match, "pyproject.toml has no version = \"...\" line")
        self.assertEqual(match.group(1), self._package_version())


if __name__ == "__main__":
    unittest.main()
