# Changelog

All notable changes to Agent Control Fabric are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.6.0] - 2026-12-07

The "no window ever jumps to the front" release, plus the fusion of the legacy
`computer-control-fabric` (ccfabric v0.1.0) planner stack.

### Added

- **No-raise contract (`focus.py`)**. The delivery path never called
  `SetForegroundWindow`, yet three things still moved the controlled window:
  restoring a minimized window to deliver input (it stayed visible afterwards),
  targets that raise themselves from their own click/key handlers or
  `WM_MOUSEACTIVATE`, and UIA providers that activate before dispatching a
  pattern. Every backend now snapshots the window (foreground, minimized,
  visible) before the action and restores it afterwards: minimized windows are
  re-minimized, hidden windows are hidden again, and a window that grabbed the
  foreground is handed back via minimize → `SW_SHOWNOACTIVATE` → `HWND_BOTTOM`.
  The result of that restore is reported as `details["no_raise"]` on every
  non-`blocked` result. `ACF_NO_RAISE=0` disables it.
- **Plan layer (`planner_plan.py`)** fused from ccfabric: `Plan`/`Step` IR with
  parsers for UI-TARS `Action:` lines, Agent-S prose, and UFO2 orchestrator JSON,
  plus `plan_to_actions()` which converts a whole plan into canonical `Action`s.
  Coordinate scaling is delegated to `normalize_action`, so there is still only
  one scaling rule; UI-TARS `auto` space treats "all coords <= 1000" as
  normalized-1000. New CLI: `acf plan-parse --format … --pid … --window-id …`.
- **`VirtualBackend`** fused from ccfabric: deterministic in-memory backend with
  client-rectangle checks (an off-rect click is refused instead of silently
  logged), usable as an offline regression target.
- **`RecorderVerifier`** fused from ccfabric: log-based verification (did the
  text/keys/scrolls/clicks actually arrive) complementing the observation-based
  verifier.
- `docs/action-protocol.md` absorbed from the retired duplicate copy of the repo
  and extended with the no-raise, plan-layer and failure contracts.

### Changed

- `Win32Backend` / `UIABackend` / `CuaDriverBackend` take `no_raise=True` and
  wrap their dispatch in the contract (blocked actions are untouched: the policy
  refused before any window was poked).
- UIA selector fallback no longer forces `sync=True` for every window class; the
  `WM_MOUSEACTIVATE` handshake is limited to `H-SMILE-FRAME` (Sciter/ToDesk), and
  `WM_MOUSEACTIVATE` is now sent with `wParam=0` ("no window is being activated").
  A caller-supplied `sync=true` on an ordinary window is ignored under the
  contract unless `allow_sync_handshake=true` is also set.
- `UserInputGuard` accepts `target_hwnd` / `target_pid`; the router passes them,
  so a drift to an unrelated process (the human switching windows) is recorded
  but never minimized. Guards without target identity keep the legacy recovery.
- `capture.py` re-minimizes a window it had to restore for a screenshot.
- `CuaDriverBackend` and `cloudpc.call_cua_driver_tool` start the driver with
  `CREATE_NO_WINDOW` so no console flashes over the desktop.
- `peek_cloudpc_screen` validates `mode` before touching the driver, and refuses
  `bring_to_front=True` under the no-foreground policy instead of raising the
  remote desktop.

### Fixed

- `test_cloudpc.test_peek_cloudpc_screen_unsupported_mode` hung for minutes: an
  unsupported mode fell through to live window discovery and started a real
  `cua-driver` that never answered. Mode validation now happens first; the
  module runs in 1.9 s instead of timing out.
- `test_self_heal` routed actions without the lock-dir isolation fixture, so a
  direct run appended to the production trajectory log.

## [0.5.2] - 2026-11-14

### Added

- Stale-window self-heal retry. Retrospect flagged `target_unavailable` twice in
  the production window: a cached HWND/pid dies when the target process restarts
  and every follow-up action fails until the caller re-lists windows. `Target`
  now accepts an optional `title_hint`; when the router sees a
  `target_unavailable` failure and the backend exposes `resolve_window(title)`
  (duck-typed, so test doubles and non-Win32 backends are untouched), it
  re-resolves once — exact title match wins, then the first visible
  case-insensitive substring match — and retries on the fresh hwnd/pid. The
  retry is fail-closed: no hint, no resolver, unresolvable, resolver error, or
  same-window resolution all leave the original failure untouched, and the
  outcome carries a `self_heal` detail block for auditability. The hint never
  participates in `lock_key`, so locking semantics are unchanged.
  Abandon audit (r604): the block is now written on *every* outcome, not just
  successful retries — `{"retried": false, "reason": ...}` with one of
  `no_title_hint` / `backend_has_no_resolver` / `resolver_error` / `unresolved`
  / `resolver_returned_invalid_window` / `same_window` (successful retries carry
  `"reason": "retargeted"`). Previously an abandoned retry returned a bare
  failure, so postmortems could not tell "caller never wired the hint" apart
  from "wired but nothing matched" without reading source — the exact ambiguity
  that made the r570 dead-code bug expensive to find.
  Wiring note (r570/r596): the retry only fires when a caller actually populates
  `title_hint`. Every production entry point now does — `acf normalize
  --title-hint`, the MCP `acf_execute_background_action` tool, and
  `route_cloudpc_window_action` (which forwards the discovered ToDesk window
  title). Before this, all of them built a bare `Target(kind, pid, window_id)`,
  so the self-heal path was unreachable dead code in the real pipeline.
  Wiring closed (r613): the retrospect backlog no longer re-asks readers to
  "confirm callers pass title_hint" every 20 minutes once that wiring landed.
  `_title_hint_wired_at_call_sites()` probes all three entry points (cli
  `main`, `acf_execute_background_action`, `route_cloudpc_window_action`) and
  only emits the verification ask while any leg is missing or fails to probe;
  with all legs wired it emits a closed-status message instead. Guarded by
  `test_probe_covers_all_three_entry_points` so a silently dropped probe leg
  cannot fake closure.
- Target-liveness heartbeat observability (slow-action attribution). The
  confirmed root cause of the 1088ms slow click (trajectory line 3380,
  w14-zone-tg-login, 2026-11-16) was the WM_NULL liveness heartbeat inside
  `Win32Backend._check_target`: `SendMessageTimeoutW` blocks synchronously with
  a 1500ms budget when the target message pump is busy. `execute()` now times
  the check and injects `target_check_ms` into every result that reaches the
  check stage (target_unavailable / click / type / key / scroll / drag), and
  `record_trajectory` forwards it so trajectory lines attribute slow actions
  precisely instead of by guesswork. Pure observability — no dispatch behavior
  changed; backends that never set the field record `null`.
  Backlog closed (r664/r770): records lacking `target_check_ms` are pre-r537
  rows, but the backlog told the reader every 20 minutes that "newer records
  will carry the field automatically" — a claim never verified end to end.
  A live probe wrote `target_check_ms=0.39` to disk from a real window, and
  `_target_check_ms_persisted()` now verifies the forwarding expression in
  `record_trajectory` source. With the probe green the backlog emits a
  one-shot "stale pre-r537 rows, nothing to do" message; with it red, an
  explicit "forwarding broken, fix before attributing" message. Guarded by
  `test_slow_probe_pins_forwarding_expression` (probe-leg pinning) plus
  probe-true/probe-false tier tests; mutation-verified (M1 invert branch,
  M2 drop forwarding leg, M3 revert wording — all RED, restore byte-identical).
- `acf --version` prints the installed version and exits. The string comes from
  `agent_control_fabric.__version__`, so the CLI description and the flag can no
  longer drift apart or disagree with the packaged version; a guard test fails if
  a literal version string is reintroduced in `cli.py`.
- Retrospect lock-takeover counting now obeys the same test-fixture exclusion as
  every other metric. `lock_takeovers` used to count every `"takeover"` line in
  the lock-audit `events.jsonl` while the same report excluded 2,509 fixture
  trajectories — one payload, two contradictory rules. Fixtures (well-known test
  agent ids / `test-key*` lock names) are now excluded and counted separately as
  `excluded_test_takeovers`; `include_test_records=True` restores the raw count.
  On the production audit log this changes the advertised figure from 3 to 1 real
  business takeover; the README Status section was corrected accordingly and now
  also states that the takeover count comes from `events.jsonl`, not from the
  3,551-record trajectory log.
- Version numbers are single-sourced. `__version__` in `__init__.py` is the only
  place a version literal may appear in `src/`; `cli.py` and `mcp_server.py` both
  import it, and `tests/test_main_entry.py` now asserts three things that used to
  be unverified: no module other than `__init__.py` hardcodes the version (the
  earlier guard only matched quoted forms and was bypassed by a docstring), and
  `pyproject.toml`'s metadata version equals the runtime `__version__` (so a wheel
  can no longer declare one version while `acf --version` prints another).
- **No-foreground policy layer** (`policy.py`): `NO_FOREGROUND_ENV`
  (`ACF_NO_FOREGROUND`), `is_foreground_request`,
  `check_foreground_allowed`, `is_no_foreground_enforced`.
- `ActionRouter` constructor gains `no_foreground=True` and `focus_guard=True`;
  blocked foreground requests return `backend="router-no-foreground"` with
  `code="foreground_not_allowed"`.
- Win32 / Cua / UIA backends all route foreground checks through
  `check_foreground_allowed`; `UIABackend` gains an `allow_foreground` parameter.
- `UserInputGuard.summary()` now reports focus-drift telemetry:
  `drifted`, `drifted_restored`, `drifted_hwnd`.
- `acf run --no-foreground` (takes precedence over `--allow-foreground`);
  setting `ACF_NO_FOREGROUND=1` hard-blocks all foreground / window-raising
  actions at environment level.
- **Built-in stdio MCP server** (`acf mcp` / `python -m agent_control_fabric mcp`):
  JSON-RPC 2.0 over stdio exposing 8 background-only tools
  (`acf_list_windows`, `acf_uia_observe`, `acf_capture_window_offscreen`,
  `acf_execute_background_action`, `acf_park_window`, `acf_locks_list`,
  `acf_todesk_status`, `acf_retrospect`).
- `acf_execute_background_action` hard-locks `delivery_mode="background"`,
  rejects `bring_to_front`/`raise_window`, and always enables the focus guard.
- Caller-guidance enrichment for refusals that used to say *what* went wrong
  without saying *what to do next* (r1150/r1240; same philosophy, zero
  control-flow changes — the refusal is enriched, never pre-emptively
  rejected):
  - `selector_required` (r1150): production data killed the backlog's
    early-reject suggestion — 3 real failures were all explicit
    `backend='uia'` calls (correctly refused), while 445 selector-less
    `click`s executed fine on win32/dry-run, so early-rejecting by kind
    would have broken all of them. The MCP entry point now attaches a
    `hint` (pass a selector dict, or use composite/win32) plus
    `requested_backend`. Backlog wording aligned (r1231) so the digest
    states the closed status instead of re-suggesting the rejected
    approach.
  - `unknown_key` (r1240): trajectory line 3668 showed the chain breaking
    at the second hop — a caller that followed the selector_required hint
    to backend='win32' then failed key parsing (combo string
    `"ctrl+alt+delete"` instead of separate list items) with zero
    guidance. The entry point now attaches a key-format hint (separate
    list items + supported-name list), `record_trajectory` forwards the
    rejected `keys` for post-mortems, and retrospect attributes
    `unknown_key` (finding + closed-status next_iteration) instead of
    leaving it in `failure_codes` only. Suite 219 → 229 tests; mutants M1
    (unwire injection) / M2 (drop keys forwarding) / M3 (drop attribution)
    all RED, restore byte-identical; production trajectories untouched
    throughout.
- ToDesk telemetry: executable and `config.ini` now resolved via env
  (`ACF_TODESK_PATH` / `ACF_TODESK_CONFIG`), `PATH`, and standard install
  locations instead of a hardcoded path.

### Fixed

- `__main__.py` executed `raise SystemExit(main())` at module scope with no
  `if __name__ == "__main__":` guard. Any `import agent_control_fabric.__main__`
  — test collectors walking the package, introspection tooling, docs builders —
  ran argparse, hit the required `command` subparser, and killed the interpreter
  with `SystemExit(2)`. Guarded; `python -m agent_control_fabric mcp` (the entry
  documented in this changelog) verified working end to end.
- Win32 `type` rejects NUL characters with `invalid_text_input` **before any
  window is touched** (converted from upstream UFO v3.0.10 mobile-MCP input
  validation hardening; +2 regression tests).
- `CompositeBackend` no longer loses the specific failure reason of later
  backends. When every backend fails, the first backend's result is still the
  reported outcome (unchanged contract), but each attempt's `backend`/`status`/
  `code` is now attached as `details["attempts"]`. Previously a vague early
  failure masked a precise later one: with the default `composite` backend,
  `uia` answers `selector_required` before `win32` can inspect the text, so a
  NUL refusal surfaced as `selector_required` and the real
  `invalid_text_input` was invisible to callers (+2 regression tests).
- README MCP section no longer claims NUL text is rejected "before any window
  is touched" unconditionally: it states the check lives in the Win32 backend
  and that `composite` (the default) reaches UIA first, with all backend
  reasons returned in `details.attempts`.
- `uia_backend.py` selector guard comment corrected. It claimed "delegate to
  Win32Backend if coordinates exist", but the code refuses with
  `selector_required` even when `x`/`y` are supplied — as
  `test_v04`'s coordinate-only case asserts. Delegation for coordinate-only
  actions actually happens one layer up in `CompositeBackend` (recorded via
  `fallback_from`); UIA's own Win32 delegation only runs after a selector has
  resolved to a control and its patterns were rejected. Comment only, no
  behaviour change (160 tests unchanged).
- `test_win32_kinds` real-window fixture: declare full ctypes argtypes for
  `DefWindowProcW` / `RegisterClassW` / message-pump calls (fixes x64
  truncation flakiness).
- `run_retrospect` no longer blanks the whole report on one corrupted
  trajectory line (torn appends are skipped and counted in the new
  `malformed_records` field, surfaced in findings; +2 regression tests).
- `Win32TypeNulGuardTests` now mixes in `IsolatedLockDirMixin` so NUL-guard
  regression runs stop appending `mcp-agent` failures into the production
  trajectory log and skewing retrospect metrics.
- `CloudpcA2ATests` now mixes in `IsolatedLockDirMixin` for the same reason:
  `route_cloudpc_window_action()` writes a trajectory record on every run, so
  each test run used to append fake `acf-cloudpc` records (window handles
  1234/5678) into the production log and inflate its success rate.
- README status figures now quote the full all-time retrospect (1,042 real
  actions, 98.66% success, 49.4 ms mean / 1,088 ms max, 5 slow actions,
  3 lock takeovers) instead of a stale 200-record sliding window presented as
  an all-time claim.
- README's status block named bare `acf retrospect` as the way to regenerate
  those figures, but `run_retrospect` defaults to `limit=200` and slices the
  trailing window (`retrospect.py`: `lines[-max(1, limit):]`), so following the
  documented command reproduced 166 actions / 97.59% — not the quoted 1,042 /
  98.66%. The same paragraph also pointed at `RETROSPECT_BACKLOG.json` as
  holding "live numbers", while that file (gitignored, written by redirecting
  bare `acf retrospect`) actually contained the 166-record window. The status
  block now documents `acf retrospect --limit 4000` as the reproducing command
  and states explicitly that the `--limit 200` default is a trailing window,
  not comparable to the all-time figures; the file table now labels
  `RETROSPECT_BACKLOG.json` as a window snapshot rather than "live numbers".
- MCP `tools/call` dispatcher only surfaced `code="foreground_not_allowed"`
  as `isError`; every other business failure returned by a tool (`ok: false`
  from a dead HWND, missing selector, park refusal, capture failure) went out
  with `isError: false`, so MCP clients counted real failures as successes.
  The dispatcher now sets `isError` whenever a tool result self-reports
  `ok: false`; results without an `ok` key at all (`acf_retrospect`,
  `acf_todesk_status`) are still treated as success. +3 regression tests in
  `tests/test_mcp_server_guards.py`; verified over a real stdio subprocess
  (dead-HWND failures across 4 tools -> `isError: true`, success and
  ok-less tools -> `isError: false`, 14 checks).
- README's 30-second demo annotated `print(router.execute(act).status)` with
  `# executed — your cursor never moved`, but the snippet targets
  `window_id=5678`, a placeholder that exists on no machine. Running it verbatim
  returns `failed`, so a reader's very first copy-paste contradicted the comment.
  The snippet now states both outcomes and points at `acf pc list-windows` for a
  real handle; verified in both directions (placeholder -> `failed`, live HWND
  5505608 -> `executed`, cursor unmoved).
- Every remaining command in the README's quickstart (`acf run
  examples/two-agents.json --dry-run`, `acf pc list-windows`, `acf cloudpc
  status`, `acf retrospect`, `acf mcp`) was executed end-to-end against an
  isolated `ACF_LOCK_DIR`; all five exit 0 and leave the production trajectory
  log byte-identical.

### Tests

- New `tests/test_mcp_server_guards.py` (+16 tests): in-process coverage for the
  MCP server's safety branches that the single stdio integration test left
  unguarded — foreground `delivery_mode` rejection (4 spellings),
  `raise_window` / `bring_to_front` parameter blacklist (and the explicit
  `False` allow-path), non-positive HWND rejection, unknown-backend rejection,
  `park_window` rect/hwnd validation, JSON-RPC error codes (-32601 for unknown
  tool and unknown method), notification silence, `ping`, foreground blocks
  surfacing as `isError`, tool exceptions captured instead of raised, and a
  schema↔handler parity check. Mixes in `IsolatedLockDirMixin`; suite total
  137 → 153 tests.

- `tests/test_mcp_server.py` now also mixes in `IsolatedLockDirMixin` and chains
  `tearDown()` to `super()`. Its stdio subprocess inherits `os.environ`, so the
  parent-side mixin is what pins the child's `ACF_LOCK_DIR` to a temp dir. Every
  `tools/call` in that module is currently a blocked path (no trajectory is
  written), which is why it had never polluted the log — but adding a
  success-path case later would have silently appended to production
  `_locks/trajectories.jsonl`. Empirically audited: all 19 test modules run
  standalone with zero writes to the production log.

- New `tests/test_main_entry.py` (+2 tests): pins the `__main__` import guard and
  asserts `python -m agent_control_fabric --help` still reaches the CLI. Verified
  non-vacuous by reverting `__main__.py` to its pre-fix form — the import test
  then fails with `AssertionError: 2 != 0` (argparse `SystemExit`), and passes
  again with the guard. Suite total 153 → 155 tests.

### Packaging

- Release artifact verified end to end before the 0.5.2 tag: `pip wheel .` builds
  `agent_control_fabric-0.5.2-py3-none-any.whl` (26 entries) and
  `src/agent_control_fabric/mcp_server.py` is present byte-identical (18,633 B,
  sha16 `e2898b7fd3492b97`) — the new MCP module is not silently dropped by
  `[tool.setuptools.packages.find]`. Metadata carries the full README
  (13,191 B, `Description-Content-Type: text/markdown`), `LICENSE` (1,090 B),
  and the `acf` console script. Installed into a throwaway venv and driven over
  stdio: `initialize` → `agent-control-fabric v0.5.2`, `tools/list` → 8 tools,
  foreground `delivery_mode` still rejected (`isError`, `foreground_not_allowed`),
  `acf_retrospect` / `acf_locks_list` clean, zero writes to the isolated lock
  dir. Build residue (`build/`) is gitignored; git dirty count unchanged.

## [0.5.1] - 2026-11-02

### Fixed

- Win32 guard hardening: process-name channel, empty-title coverage and
  escape cleanup in the user-document input guard (+5 unit tests).
- Retrospect: exclude test fixtures from business metrics and isolate test
  lock directories (`run_retrospect` filters fixture records; the report
  gains `excluded_test_records` / `real_records_analyzed`).
- Portability: the off-Windows import guard is asserted in-suite so the
  platform invariant cannot rot.
