"""Allow `python -m agent_control_fabric` to reach the CLI.

The `if __name__ == "__main__"` guard is load-bearing, not cosmetic: without it,
any `import agent_control_fabric.__main__` (tooling, introspection, a test
collector walking the package) executes `main()`, hits argparse's required
`command` argument, and kills the interpreter with `SystemExit(2)`.
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
