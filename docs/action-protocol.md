# Canonical action protocol

The wire shape is JSON-compatible:

```json
{
  "action_id": "a-001",
  "agent_id": "agent-word-01",
  "source": "ufo2",
  "kind": "type",
  "target": {
    "kind": "window",
    "pid": 1234,
    "window_id": 5678,
    "session_id": "agent-word-01"
  },
  "parameters": {"content": "hello"},
  "delivery_mode": "background",
  "expected": [
    {"kind": "element", "selector": {"label_contains": "Saved"}, "exists": true}
  ]
}
```

Supported kinds are `click`, `double_click`, `right_click`, `middle_click`,
`type`, `press`, `hotkey`, `scroll`, `drag`, and `wait`.

`target.kind=browser` is an integration point for a CDP/Playwright backend and
is not sent to the Cua Driver.

## Executable kinds vs planner IR

`normalize.py` normalizes **one** action. Whole planner transcripts
(UI-TARS `Action:` lines, Agent-S natural-language steps, UFO2 orchestrator
JSON) go through `planner_plan.py` first:

```
planner output --parse_plan--> Plan / Step (IR) --plan_to_actions--> list[Action]
```

`plan_to_actions` delegates every per-step coordinate/DSL conversion to
`normalize_action`, so there is exactly one coordinate-scaling rule in the
project. UI-TARS `auto` coordinate space treats "every parsed coordinate pair
<= 1000 on both axes" as `normalized_1000`, anything larger as `screen_px`; pass
`coord_space="pixel"` explicitly on small screens where pixel coordinates could
be misread.

## Concurrency contract

The lock key is `(target.kind, pid, window_id)` for native windows. Two actions
with different keys may execute concurrently. Actions with the same key execute
in submission order. A browser tab should use a stable session and target key.

## No-raise contract (v0.6.0)

Background delivery never calls `SetForegroundWindow`, but an action can still
disturb what the human sees. After every action that reached a window, the
backend restores the state it recorded beforehand (`focus.enforce`):

| Situation | What happens |
|---|---|
| Target was minimized | Restored with `SW_SHOWNOACTIVATE` to deliver input, then **re-minimized** |
| Target was hidden | Acted on, then **hidden again** |
| Target raised itself (own message handler, UIA provider, external driver) | Foreground handed back: minimize → `SW_SHOWNOACTIVATE` → `HWND_BOTTOM` (never `SetForegroundWindow`) |
| Some other window took the foreground | **Never touched** — recorded as `foreign_foreground_hwnd` / `foreign_foreground_kind` |

The outcome is recorded under `details["no_raise"]` on every result whose status
is not `blocked`. Switch the contract off with `ACF_NO_RAISE=0` (not recommended).

`synchronous` delivery (`SendMessageW` + `WM_MOUSEACTIVATE`/`WM_SETCURSOR`
handshake) enters the target's own message procedure, so it is limited to window
classes that need it (`H-SMILE-FRAME`, i.e. Sciter/ToDesk). A caller-supplied
`parameters.sync=true` on any other class is ignored under the no-raise
contract unless it also passes `allow_sync_handshake=true`.

## Failure contract

- `executed`: backend accepted the action.
- `verified`: the action and all expected predicates were satisfied.
- `blocked`: a safety or capability boundary prevented execution (no window was
  touched, no `no_raise` report).
- `failed`: the backend returned an operational failure (window state is still
  restored, `no_raise` present).
- `unknown`: verification could not prove the expected state.

`background_unavailable` always maps to `blocked`; it is never treated as a
successful click and never triggers an implicit foreground retry.
