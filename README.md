# Agent Control Fabric (ACF) (v0.5.2)

**Agents drive the computer. Humans keep the mouse.**

**中文**: 智能体负责开电脑干活，人类独享鼠标。ACF 不是又一套 GUI 自动化脚本库，
而是一个零依赖、焦点安全的**多智能体电脑控制底座**（execution fabric）：
每次点击/按键/滚动都路由到具体窗口句柄后台投递——人类的前台、光标、键盘永远不被打扰。

A lightweight, dependency-free, focus-safe **control base for multi-agent computer
use** on Windows. Agents plan (any visual or semantic planner — plug in yours),
ACF executes: every click, keystroke, and scroll is routed to a specific window
handle and delivered **in the background** — the human's foreground, cursor, and
keyboard are never touched.

> PyAutoGUI moves *your* mouse. ACF moves *nobody's* mouse.

## Why ACF exists

Every computer-use agent framework today fights the human for the physical
desktop: the agent clicks, your cursor jumps; the agent types, your typing
collides; the agent restores a window, it lands on top of your work.

ACF was built on a different axiom: **the desktop is shared territory, and the
human owns it.** Agents work through message-level channels (PostMessage/SendMessage,
UIA patterns) straight into target windows — windows don't need focus, don't need
to be visible, don't even need to be un-minimized. Multiple agents work
simultaneously on different windows; two agents targeting the same window are
serialized by cross-process file leases.

## Feature Matrix — what was fused from where

| Capability | Origin | What ACF kept / added |
|---|---|---|
| Coordinate-based action dialect (normalized-1000 boxes) | common in visual GUI agents | Full parser for `click(start_box='[..]')` serializations, scaled to any window's client pixels |
| String-call action DSL + alias dictionary | common in agent DSLs | AST-based parser, `left_click→click`, `input→type`, `sleep→wait`, … |
| Semantic selectors `{"name","role"}` | accessibility-tree agents | Routed straight into Windows UI Automation: `InvokePattern`, `ValuePattern`, `SelectionItemPattern`, `TogglePattern` |
| *(none of the above had this)* | **ACF** | Focus-safe Win32 backend: `PostMessageW`/`SendMessageW` with Sciter `H-SMILE-FRAME` hover handshake, per-monitor DPI aware |
| *(none of the above had this)* | **ACF** | Cross-process `ResourceLock` (TOCTOU-hardened, dead-owner takeover) |
| *(none of the above had this)* | **ACF** | Offscreen `PrintWindow(PW_RENDERFULLCONTENT)` capture + pure-stdlib PNG encoder |
| *(none of the above had this)* | **ACF** | `CreateDesktop` virtual-desktop isolation: agent windows live on a separate desktop object, invisible to the human |
| *(none of the above had this)* | **ACF** | Automated trajectory retrospect: action logs → bottleneck findings → next-iteration backlog |

## What you get

**中文（功能一览）**:
- **三方言统一**: 坐标框 / 调用串别名 / 语义选择器 → 一套动作协议，接哪个规划器都行
- **多智能体·多"鼠标"**: 每个智能体的输入走自己的消息通道直达窗口，物理鼠键始终在人类手里
- **窗口永不跳前台**: SW_SHOWNOACTIVATE 恢复 / SWP_NOACTIVATE 边条停靠 / 遮挡窗口离屏抓图
- **真·虚拟桌面隔离**: agent 窗口建在独立 Windows 桌面对象上，人类桌面看不见它们
- **自我改进**: 全量动作轨迹落盘，`acf retrospect` 自动产出瓶颈发现与下一轮迭代清单


- **Multi-agent, multi-"mouse"**: every agent's click/keystone travels through its
  own message channel directly to the target window — N agents work as if each
  had a private mouse & keyboard, while the physical ones stay with the human.
- **Windows that never jump**: restore via `SW_SHOWNOACTIVATE`, park to screen
  strips via `SWP_NOACTIVATE`, capture occluded/background windows offscreen.
- **True isolation (optional)**: `virtual_desktop.py` creates a Windows desktop
  object where agent windows are created, enumerated, and captured — the human's
  `Default` desktop never shows them.
- **Self-improving**: every action is logged atomically; `acf retrospect` turns
  the log into concrete findings and a next-iteration backlog.

## Requirements

- **Windows 10/11** for live control — the Win32/UIA backends, offscreen capture
  and virtual-desktop isolation are Windows-only by design.
- **Python >= 3.11**, zero runtime dependencies (pure stdlib).
- Off-Windows you can still use the dry-run backend, action normalization,
  cross-process locks, and trajectory retrospect — window-touching backends
  refuse to load on non-Windows hosts.

## Install

```bash
git clone https://github.com/wszx11/agent-control-fabric.git
cd agent-control-fabric
pip install -e .          # zero runtime dependencies
```

### 1-Minute MCP Setup (Claude Desktop / Cursor / Antigravity / Windsurf)

Add ACF to your `mcp_config.json` / `claude_desktop_config.json` — no extra dependencies required:

```json
{
  "mcpServers": {
    "agent-control-fabric": {
      "command": "python",
      "args": ["-m", "agent_control_fabric", "mcp"]
    }
  }
}
```

Or run `acf mcp` directly. This exposes `acf_list_windows`, `acf_uia_observe`, `acf_capture_window_offscreen`, `acf_execute_background_action`, `acf_park_window`, `acf_locks_list`, `acf_todesk_status`, and `acf_retrospect` over stdio JSON-RPC 2.0.

All tools are strictly local and background-only: `acf_todesk_status` is read-only local telemetry (processes/windows/config), and `acf_execute_background_action` hard-locks background delivery and rejects NUL-character text input. The NUL check lives in the Win32 backend (`invalid_text_input`) and runs before any text is injected. With the default `composite` backend the UIA layer is tried first, so text actions that carry no semantic selector fail earlier with `selector_required`; every backend's reason is returned together in `details.attempts`, so the underlying `invalid_text_input` is never hidden. Refusals that depend on how the caller shaped the request carry an actionable `details.hint` telling the caller exactly what to change: `selector_required` points at the selector dict or the composite/win32 escape hatch (plus `requested_backend`), and `unknown_key` explains the key format (combo keys like ctrl+alt+delete must be separate list items) and the supported key names.

## 30-second demo

**中文（30 秒上手）**: `router.execute(act)` 后台执行点击——你的光标纹丝不动；
`VirtualDesktop` 里跑的是 agent 自己的桌面世界。两个 agent 操作两个窗口并发执行，
同窗口则经跨进程锁排队。

```python
from agent_control_fabric import Action, Target, ActionRouter, Win32Backend
from agent_control_fabric.virtual_desktop import VirtualDesktop, run_on_virtual_desktop

router = ActionRouter(Win32Backend())
act = Action(
    action_id="demo-1", agent_id="agent-a", source="semantic", kind="click",
    target=Target(kind="window", pid=1234, window_id=5678),  # a real HWND
    parameters={"x": 40, "y": 12},
    delivery_mode="background",      # foreground is rejected by default
)
print(router.execute(act).status)    # 'executed' when 5678 is a live window;
                                     # 'failed' with 5678 as a placeholder —
                                     # swap in a handle from `acf pc list-windows`

# Or fully isolate agent windows on a separate desktop:
with VirtualDesktop("acf-agents") as vd:
    run_on_virtual_desktop(vd, lambda: print("agent world runs here"))
```

Two agents on two windows run concurrently; two agents on one window queue up
through `ResourceLock` — see `examples/two-agents.json`, run with
`acf run examples/two-agents.json --dry-run`.

```bash
PYTHONPATH=src python -m unittest discover -s tests -v     # unit tests, zero deps
PYTHONPATH=src python -m agent_control_fabric pc list-windows
PYTHONPATH=src python -m agent_control_fabric cloudpc status
PYTHONPATH=src python -m agent_control_fabric retrospect
```

## CLI overview

`pip install -e .` exposes everything as the `acf` command (or run via
`python -m agent_control_fabric`):

| Command | What it does |
|---|---|
| `acf --version` | Print the installed version and exit (read from the package, not a literal in the CLI) |
| `acf normalize` | Normalize third-party actions (coordinate / DSL-string / semantic) into the canonical format |
| `acf run FILE` | Execute a canonical action file against `uia` / `win32` / `cua-driver` / `composite` / `dry-run` backends |
| `acf run FILE --no-foreground` | Hard-block every foreground / window-raising action (overrides `--allow-foreground`); setting `ACF_NO_FOREGROUND=1` enforces the same at environment level |
| `acf locks list` / `acf locks peek KEY` | Inspect cross-process resource locks |
| `acf pc list-windows` / `capture` / `park` / `uia-observe` | Focus-safe local window management: enumerate, offscreen-capture, park to screen strips, UIA tree inspect |
| `acf cloudpc status` / `capture` / `enqueue` | Cloud PC dual-track: A2A command inbox + offscreen ToDesk screen capture |
| `acf todesk status` / `stage-bundle` / `clipboard` | ToDesk telemetry, sanitized bundle staging (secrets stripped), CF_HDROP clipboard staging |
| `acf retrospect` | Analyze action trajectories + lock audit events into findings and a next-iteration backlog |

## Repo layout

| Path | Contents |
|---|---|
| `src/agent_control_fabric/` | All runtime code: `models` / `normalize` / `router` / `backends` / `win32_backend` / `uia_backend` / `capture` / `layout` / `locks` / `virtual_desktop` / `todesk` / `cloudpc` / `retrospect` / `verification` / `cli` |
| `tests/` | Unit tests, stdlib `unittest`, no fixtures outside the process |
| `examples/two-agents.json` | Minimal two-agent concurrent-run example (`acf run ... --dry-run`) |
| `RETROSPECT_BACKLOG.json` | Local (gitignored) snapshot of bare `acf retrospect` — a trailing `--limit 200` window, not all-time — plus the next-iteration backlog |
| `THIRD_PARTY.md` | Third-party integration boundaries (no vendored upstream code) |

## Safety Model

**中文（安全模型）**: foreground 投递默认全后端拒绝；窗口恢复用 SW_SHOWNOACTIVATE，永不用
SetForegroundWindow；UserInputGuard 校验前台与光标零位移；人类编辑中的文档窗口（Notepad/Word…）
一律禁止注入按键与点击；虚拟桌面只切线程亲和，绝不切走人类的输入桌面。
no-foreground 防抢前台是三层设计：`ACF_NO_FOREGROUND=1` 环境级硬熔断 →
ActionRouter 默认 `no_foreground=True` 拦截 → 三后端 `check_foreground_allowed` 兜底；
焦点漂移仅记录不激活退回（最小化漂移窗后 SW_SHOWNOACTIVATE 沉底还原），
全程从不调用 SetForegroundWindow。

- `delivery_mode="foreground"` is **rejected by default** in every backend
  (`foreground_not_allowed`); enabling it requires explicit backend configuration.
- **No-foreground enforcement is layered**: setting `ACF_NO_FOREGROUND=1` is an
  environment-level hard kill switch; `ActionRouter` defaults to
  `no_foreground=True` and blocks foreground requests before dispatch
  (`backend="router-no-foreground"`, `code="foreground_not_allowed"`); each
  backend additionally re-checks via `check_foreground_allowed`, and
  `acf run --no-foreground` overrides `--allow-foreground`.
- Window restore uses `SW_SHOWNOACTIVATE` — **never** `SetForegroundWindow`.
- `UserInputGuard` snapshots foreground window + cursor position and verifies
  both unchanged after every guarded block. If focus drifted while an action
  ran, the guard only records it (`drifted` / `drifted_restored` /
  `drifted_hwnd` in its summary); with `restore_foreground_on_drift=True` the
  drifted window is minimized and re-shown with `SW_SHOWNOACTIVATE` at
  `HWND_BOTTOM` — activation is yielded back without ever calling
  `SetForegroundWindow`.
- Sanitized bundle staging refuses `*password*`, `*.key*`, `*.pem`, `*.env`.
- A2A mailbox ops are **deny-by-default** (`a2a_boundary.py`): only
  `branch_status_probe` is allowed, so a task asking for `run_script` is refused
  with `unknown_op` instead of being executed.
- Virtual-desktop mode: only thread affinity is switched — the input desktop
  (the human's) is never switched away.

## Status

Battle-tested in daily multi-agent desktop operation — the trajectory log holds
1,042 recorded real business actions all-time (2,509 test-fixture records are
excluded from the analysis: **98.66% success — 1,028 succeeded / 13 failed /
1 blocked — 49.4 ms average latency, 1,088 ms worst case, 5 slow actions,
1 lock takeover** (2 further takeovers in the lock-audit log were unit-test
fixtures and are excluded by the same rule as the trajectory metrics, reported
separately as `excluded_test_takeovers`)). All trajectory figures are all-time
over the full 3,551-record log; the takeover count comes from the separate
lock-audit `events.jsonl` (4,286 records) and is likewise a trailing
`--limit`-window statistic. Reproduce with `acf retrospect --limit 4000`, not
bare `acf retrospect`, whose default `--limit 200` reports a trailing window
(currently 166 real actions, 97.59%) and is *not* comparable to the numbers
above. Unit tests, zero deps.
Windows-first: UIA/Win32 backends need Windows; other modules are pure stdlib
and cross-platform. CI runs the suite on Ubuntu + Windows (see Known limitations).

## Known limitations

- Win32/UIA backends, offscreen capture and virtual-desktop isolation are
  Windows-only; on other OSes the package imports but window-touching calls
  refuse to run.
- A few test files were authored on a Windows host and used absolute paths plus
  module-level `ctypes.windll`, so collection could fail off-Windows. Those are
  now resolved from `__file__` and the Windows ctypes surface is platform-guarded.
  `scripts/check_offwindows_imports.py` statically enforces that invariant
  (`0 violations` at HEAD). **Not yet proven by a real Ubuntu run** — this host
  cannot emulate a genuine posix build, so the CI leg stays unverified until it
  actually executes.

## License

MIT — see [LICENSE](LICENSE). Third-party notes in [THIRD_PARTY.md](THIRD_PARTY.md).
