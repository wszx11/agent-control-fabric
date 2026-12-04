#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Built-in stdio MCP server for agent-control-fabric (ACF).

Exposes focus-safe Windows background desktop automation primitives over
JSON-RPC 2.0 stdio so AI agents (Antigravity, Claude Desktop, Cursor, Codex, etc.)
can inspect and control local Windows applications without stealing the human's
mouse cursor or foreground focus.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .backends import CompositeBackend, DryRunBackend
from .capture import capture_window_offscreen
from .layout import PARKING_SLOTS, park_window_noactivate
from .locks import active_keys, peek
from .models import Action, Target
from .retrospect import run_retrospect
from .router import ActionRouter
from .todesk import get_todesk_telemetry
from .uia_backend import UIABackend, observe_window_uia
from .win32_backend import IS_WINDOWS, Win32Backend, user32

SERVER_NAME = "agent-control-fabric"
SERVER_VERSION = __version__


def _default_capture_dir() -> Path:
    custom = os.environ.get("ACF_CAPTURE_DIR", "").strip()
    if custom:
        return Path(custom)
    return Path.home() / ".acf" / "captures"


def _resolve_window_pid(window_id: int, pid: Optional[int]) -> int:
    if isinstance(pid, int) and pid > 0:
        return pid
    if IS_WINDOWS and user32 is not None and window_id > 0:
        try:
            import ctypes.wintypes as wt

            dw_pid = wt.DWORD(0)
            user32.GetWindowThreadProcessId(int(window_id), ctypes.byref(dw_pid))
            if int(dw_pid.value) > 0:
                return int(dw_pid.value)
        except Exception:
            pass
    return 1


def acf_list_windows(
    title_filter: str = "",
    include_empty: bool = False,
) -> Dict[str, Any]:
    """List visible top-level windows without stealing focus."""
    wins = Win32Backend.list_windows(title_substr=title_filter or "", include_empty=bool(include_empty))
    items = [asdict(w) for w in wins]
    return {
        "ok": True,
        "count": len(items),
        "title_filter": title_filter or "",
        "windows": items,
    }


def acf_uia_observe(
    window_id: int,
    pid: int = 0,
    max_depth: int = 8,
    max_elements: int = 300,
) -> Dict[str, Any]:
    """Inspect structured UIA control tree for a specific HWND (read-only)."""
    hwnd = int(window_id)
    if hwnd <= 0:
        return {"ok": False, "error": "window_id must be a positive integer", "elements": []}
    resolved_pid = _resolve_window_pid(hwnd, pid)
    depth = max(1, min(int(max_depth), 20))
    obs = observe_window_uia(Target(kind="window", pid=resolved_pid, window_id=hwnd), max_depth=depth)
    elements = list(obs.get("elements") or [])
    total = len(elements)
    limit = int(max_elements)
    truncated = False
    if limit > 0 and total > limit:
        elements = elements[:limit]
        truncated = True
    return {
        "ok": bool(obs.get("window_exists")),
        "hwnd": hwnd,
        "pid": resolved_pid,
        "window_exists": bool(obs.get("window_exists")),
        "uia_available": obs.get("uia_available"),
        "total_elements": total,
        "returned_elements": len(elements),
        "truncated": truncated,
        "error": obs.get("error"),
        "elements": elements,
    }


def acf_capture_window_offscreen(
    window_id: int,
    out_path: str = "",
) -> Dict[str, Any]:
    """Capture window surface offscreen via PrintWindow(PW_RENDERFULLCONTENT) without raising focus."""
    hwnd = int(window_id)
    if hwnd <= 0:
        return {"ok": False, "hwnd": hwnd, "error": "window_id must be a positive integer"}
    if out_path and str(out_path).strip():
        target_path = Path(str(out_path).strip())
    else:
        cap_dir = _default_capture_dir()
        cap_dir.mkdir(parents=True, exist_ok=True)
        target_path = cap_dir / f"acf_cap_{hwnd}_{int(time.time() * 1000)}.png"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    cap = capture_window_offscreen(hwnd, target_path)
    res = asdict(cap)
    res["ok"] = bool(cap.ok)
    return res


def _inject_unknown_key_hint(details: Any) -> None:
    """r1240: same philosophy as r1150 -- the refusal must say what to do next.

    Production evidence (trajectory line 3668, 2026-12-01 01:33): a caller
    that followed the selector_required hint to backend='win32' then failed
    with `unknown_key` (0.74ms, no guidance). The key names themselves were
    unparseable: `_vk()` only accepts VK_MAP names (ctrl/alt/shift/enter/f1
    .../arrows...) or single characters, and combo strings like
    "ctrl+alt+delete" must be passed as separate list items, not one string.

    Extracted as a module-level function so the enrichment contract can be
    unit-tested directly without a live window (win32 key parsing happens
    after the target liveness check, which a fake hwnd cannot pass).
    """
    if not (isinstance(details, dict) and details.get("code") == "unknown_key"):
        return
    details.setdefault(
        "hint",
        "Key name(s) could not be mapped to Windows virtual-key codes. "
        "Pass keys as separate list items, e.g. parameters={'keys': "
        "['ctrl', 'alt', 'delete']} -- NOT 'ctrl+alt+delete' as a single "
        "string. Supported names: modifier keys (ctrl/alt/shift/win), "
        "enter/esc/tab/space/backspace/delete/home/end/pageup/pagedown, "
        "arrows (left/up/right/down), f1-f12, and any single character.",
    )


def acf_execute_background_action(
    window_id: int,
    kind: str,
    parameters: Optional[Dict[str, Any]] = None,
    pid: int = 0,
    agent_id: str = "mcp-agent",
    action_id: str = "",
    source: str = "semantic",
    backend: str = "composite",
    delivery_mode: str = "background",
    use_cross_process_locks: bool = True,
    title_hint: str = "",
) -> Dict[str, Any]:
    """Execute a background-only window action; hard-rejects foreground delivery or focus theft.

    ``title_hint`` lets ActionRouter re-resolve the window when the cached HWND
    went stale (target process restarted). It never changes the lock key, so it
    stays backward compatible with existing callers.
    """
    mode = str(delivery_mode or "background").strip().lower()
    if mode != "background":
        return {
            "ok": False,
            "status": "blocked",
            "code": "foreground_not_allowed",
            "error": f"acf_execute_background_action strictly locks delivery_mode='background'; got {delivery_mode!r}",
        }

    params = dict(parameters or {})
    if bool(params.get("bring_to_front")) or bool(params.get("raise_window")):
        return {
            "ok": False,
            "status": "blocked",
            "code": "foreground_not_allowed",
            "error": "parameters 'bring_to_front' and 'raise_window' are forbidden in background-only mode",
        }

    hwnd = int(window_id)
    if hwnd <= 0:
        return {"ok": False, "status": "failed", "code": "invalid_window_id", "error": "window_id must be > 0"}

    resolved_pid = _resolve_window_pid(hwnd, pid)
    aid = str(action_id or "").strip() or f"mcp-{uuid.uuid4().hex[:12]}"
    act = Action(
        action_id=aid,
        agent_id=str(agent_id or "mcp-agent").strip() or "mcp-agent",
        source=str(source or "semantic").strip() or "semantic",
        kind=str(kind).strip().lower(),
        target=Target(
            kind="window",
            pid=resolved_pid,
            window_id=hwnd,
            title_hint=(str(title_hint).strip() or None),
        ),
        parameters=params,
        delivery_mode="background",
    )

    backend_choice = str(backend or "composite").strip().lower()
    if backend_choice == "dry-run":
        exec_backend: Any = DryRunBackend()
    elif backend_choice == "win32":
        exec_backend = Win32Backend(allow_foreground=False)
    elif backend_choice == "uia":
        exec_backend = UIABackend(allow_foreground=False)
    elif backend_choice == "composite":
        win32_b = Win32Backend(allow_foreground=False)
        uia_b = UIABackend(win32_fallback=win32_b, allow_foreground=False)
        exec_backend = CompositeBackend([uia_b, win32_b])
    else:
        return {
            "ok": False,
            "status": "failed",
            "code": "invalid_backend",
            "error": f"unsupported backend {backend!r}; choose composite|win32|uia|dry-run",
        }

    router = ActionRouter(
        exec_backend,
        max_workers=1,
        use_cross_process_locks=bool(use_cross_process_locks),
        no_foreground=True,
        focus_guard=True,
    )
    res = router.execute(act)
    details = res.details
    # r1150: make `selector_required` self-explanatory at the entry point.
    #
    # Backlog suggested early-rejecting semantic click/hotkey without a
    # selector. Production data says NO: 32 `click` actions with empty
    # parameters executed successfully on win32/dry-run (line 2262, 3376-3384
    # ...). Early-rejecting by kind would have broken all of them. The three
    # real `selector_required` failures (line 3559/3566/3599) were all
    # `backend='uia'` explicitly chosen -- i.e. the caller asked for a backend
    # that structurally requires a selector and got exactly the right refusal.
    #
    # So the defect is not "the call should have been blocked", it is "the
    # refusal did not say what to do next". Attach actionable guidance instead
    # of changing any control flow.
    if isinstance(details, dict) and details.get("code") == "selector_required":
        details.setdefault(
            "hint",
            "This backend needs a semantic selector. Either pass "
            "parameters={'selector': {...}} (e.g. {'name': ..., 'automation_id': ..., "
            "'control_type': ...}) or omit backend/use backend='composite' so a "
            "coordinate-capable backend (win32) can handle the action.",
        )
        details.setdefault("requested_backend", backend_choice)
    _inject_unknown_key_hint(details)
    return {
        "ok": bool(res.ok),
        "status": res.status,
        "action_id": res.action_id,
        "backend": res.backend,
        "delivery_mode": "background",
        "details": details,
    }


def acf_park_window(
    window_id: int,
    slot: str = "right-strip",
    rect: Optional[List[int]] = None,
    send_to_bottom: bool = True,
) -> Dict[str, Any]:
    """Park a window into a non-intrusive edge strip using SWP_NOACTIVATE."""
    hwnd = int(window_id)
    if hwnd <= 0:
        return {"ok": False, "hwnd": hwnd, "error": "window_id must be a positive integer"}
    parsed_rect = None
    if rect is not None:
        if len(rect) != 4:
            return {"ok": False, "hwnd": hwnd, "error": "rect must be [x, y, width, height]"}
        parsed_rect = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    return park_window_noactivate(
        hwnd,
        slot=str(slot or "right-strip"),
        rect=parsed_rect,
        send_to_bottom=bool(send_to_bottom),
    )


def acf_locks_list(key: str = "") -> Dict[str, Any]:
    """List active cross-process ResourceLock keys (and optionally peek a specific key)."""
    keys = active_keys()
    details: Dict[str, Any] = {}
    for k in keys:
        details[k] = peek(k)
    result: Dict[str, Any] = {
        "ok": True,
        "count": len(keys),
        "active_lock_keys": keys,
        "locks": details,
    }
    if key and str(key).strip():
        k_str = str(key).strip()
        result["peek"] = peek(k_str) or {"status": "unlocked", "key": k_str}
    return result


def acf_todesk_status() -> Dict[str, Any]:
    """Inspect local ToDesk processes, windows, and remote connection telemetry (optional integration)."""
    telem = get_todesk_telemetry()
    data = asdict(telem)
    data["ok"] = True
    return data


def acf_retrospect(
    limit: int = 200,
    slow_threshold_ms: float = 500.0,
    include_test_records: bool = False,
) -> Dict[str, Any]:
    """Analyze recent ACF action trajectories and lock events into findings & next iterations."""
    rep = run_retrospect(
        limit=max(1, int(limit)),
        slow_threshold_ms=float(slow_threshold_ms),
        include_test_records=bool(include_test_records),
    )
    data = rep.to_dict()
    data["ok"] = True
    return data


TOOLS_SCHEMA: List[Dict[str, Any]] = [
    {
        "name": "acf_list_windows",
        "description": "List visible top-level desktop windows (read-only, never steals focus); returns hwnd, pid, title, rect, foreground.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "title_filter": {"type": "string", "default": "", "description": "Case-insensitive window title substring filter"},
                "include_empty": {"type": "boolean", "default": False, "description": "Include untitled windows"},
            },
        },
    },
    {
        "name": "acf_uia_observe",
        "description": "Inspect the Windows UI Automation semantic control tree (name/role/automation_id/value/bounds) for an HWND (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_id": {"type": "integer", "description": "Target window HWND (positive integer)"},
                "pid": {"type": "integer", "default": 0, "description": "Process PID (optional, resolved from HWND if omitted)"},
                "max_depth": {"type": "integer", "default": 8, "minimum": 1, "maximum": 20},
                "max_elements": {"type": "integer", "default": 300, "minimum": 0, "description": "Max elements to return (0 = unlimited)"},
            },
            "required": ["window_id"],
        },
    },
    {
        "name": "acf_capture_window_offscreen",
        "description": "Capture an occluded or background window offscreen to PNG via PrintWindow(PW_RENDERFULLCONTENT) without raising focus or moving the mouse.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_id": {"type": "integer", "description": "Target window HWND (positive integer)"},
                "out_path": {"type": "string", "default": "", "description": "Output PNG path (defaults to ~/.acf/captures/)"},
            },
            "required": ["window_id"],
        },
    },
    {
        "name": "acf_execute_background_action",
        "description": "Execute a strictly background-only action (click/double_click/right_click/type/press/hotkey/scroll/drag/wait) on a window HWND. Hard-locks delivery_mode='background' and guards focus/cursor.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_id": {"type": "integer", "description": "Target window HWND (positive integer)"},
                "kind": {
                    "type": "string",
                    "enum": ["click", "double_click", "right_click", "middle_click", "type", "press", "hotkey", "scroll", "drag", "wait"],
                    "description": "Action kind",
                },
                "parameters": {"type": "object", "default": {}, "description": "Action parameters, e.g. {x,y} or {selector:{name,role}} or {text}"},
                "pid": {"type": "integer", "default": 0, "description": "Process PID (optional, resolved from HWND if omitted)"},
                "agent_id": {"type": "string", "default": "mcp-agent"},
                "action_id": {"type": "string", "default": ""},
                "source": {"type": "string", "default": "semantic"},
                "backend": {"type": "string", "enum": ["composite", "win32", "uia", "dry-run"], "default": "composite"},
                "delivery_mode": {"type": "string", "default": "background", "description": "Hard-locked to 'background'; any other value is rejected"},
                "use_cross_process_locks": {"type": "boolean", "default": True},
                "title_hint": {
                    "type": "string",
                    "default": "",
                    "description": (
                        "Window title for stale-HWND self-heal. Supply it when the target "
                        "process may restart between actions; without it the cached pid/"
                        "window_id failure is final."
                    ),
                },
            },
            "required": ["window_id", "kind"],
        },
    },
    {
        "name": "acf_park_window",
        "description": "Park an agent window into a non-intrusive screen strip (right-strip/left-strip/bottom-right) using SWP_NOACTIVATE without stealing focus.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window_id": {"type": "integer", "description": "Target window HWND (positive integer)"},
                "slot": {"type": "string", "enum": list(PARKING_SLOTS.keys()), "default": "right-strip"},
                "rect": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 4,
                    "maxItems": 4,
                    "description": "Optional custom rectangle [x, y, width, height]",
                },
                "send_to_bottom": {"type": "boolean", "default": True},
            },
            "required": ["window_id"],
        },
    },
    {
        "name": "acf_locks_list",
        "description": "Inspect active cross-process ResourceLock keys and lease metadata (optionally peek a specific key).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "default": "", "description": "Optional specific lock key to peek"},
            },
        },
    },
    {
        "name": "acf_todesk_status",
        "description": "(Optional integration) Inspect local ToDesk processes, windows, and remote connection telemetry (read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "acf_retrospect",
        "description": "Analyze ACF action trajectories and lock events into success rate, latency, failure codes, and next-iteration findings.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "default": 200, "minimum": 1},
                "slow_threshold_ms": {"type": "number", "default": 500.0},
                "include_test_records": {"type": "boolean", "default": False},
            },
        },
    },
]

TOOL_FN_MAP = {
    "acf_list_windows": acf_list_windows,
    "acf_uia_observe": acf_uia_observe,
    "acf_capture_window_offscreen": acf_capture_window_offscreen,
    "acf_execute_background_action": acf_execute_background_action,
    "acf_park_window": acf_park_window,
    "acf_locks_list": acf_locks_list,
    "acf_todesk_status": acf_todesk_status,
    "acf_retrospect": acf_retrospect,
}


def handle_rpc(req: dict) -> dict | None:
    method = req.get("method", "")
    rid = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method.startswith("notifications/"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS_SCHEMA}}
    if method == "tools/call":
        tname = params.get("name")
        targs = params.get("arguments") or {}
        if tname not in TOOL_FN_MAP:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "error": {"code": -32601, "message": f"Unknown tool: {tname}"},
            }
        try:
            res = TOOL_FN_MAP[tname](**targs)
            # A tool result is an MCP error whenever it self-reports failure.
            # Previously only `foreground_not_allowed` set isError, so every
            # other business failure (dead HWND, missing selector, park refusal)
            # came back as isError=False and MCP clients treated it as success.
            # Note: acf_retrospect / acf_todesk_status have no `ok` key at all,
            # so absence must not be read as failure.
            is_err = isinstance(res, dict) and res.get("ok") is False
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                    "isError": bool(is_err),
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(
                                {"ok": False, "error": str(exc), "error_type": type(exc).__name__},
                                ensure_ascii=False,
                            ),
                        }
                    ],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": rid,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    try:
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = handle_rpc(req)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
        except Exception as exc:
            sys.stdout.write(
                json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}) + "\n"
            )
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
