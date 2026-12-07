"""No-raise contract: an ACF action must never leave a controlled window activated.

Background input (``PostMessage``/``SendMessage``/UIA patterns) normally leaves the
foreground alone, but three things still pull a window forward:

1. **restoring an iconic window for input** — ``SW_SHOWNOACTIVATE`` does not steal
   focus, yet the window does become visible, so it must go back to minimized
   afterwards (that is where the human left it);
2. **targets that raise themselves** — plenty of apps call ``SetForegroundWindow``
   from their own click/key handlers, or activate on ``WM_MOUSEACTIVATE``;
3. **UIA providers** — ``InvokePattern``/``SelectionItemPattern`` may activate the
   window before dispatching.

This module makes the *visible outcome* idempotent: whatever an action did to a
window's visibility or z-order, the window ends where the human left it —
re-minimized if it was minimized, pushed back in z-order (and handed back if it
took the foreground) if it raised itself.

Redline kept: ``SetForegroundWindow`` is never called. Foreground is handed back
the only way a background process can — by minimizing the offender (which makes
Windows activate the next window, i.e. the human's previous one) and re-showing
it without activation at the bottom of the z-order.

The Win32 handles are read through :mod:`agent_control_fabric.win32_backend` at
call time (not copied at import time) so tests can swap ``user32`` there.
"""

from __future__ import annotations

import ctypes
import os
import time
from dataclasses import dataclass
from typing import Any, Optional

from . import win32_backend as _wb

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SW_MINIMIZE = 6
HWND_BOTTOM = 1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

NO_RAISE_ENV = "ACF_NO_RAISE"

# How long to wait for a minimize/hand-back to settle before reporting failure.
SETTLE_TIMEOUT_S = 0.2
_POLL_S = 0.01

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def _win32() -> tuple[bool, Any, Any]:
    """(is_windows, user32, wintypes) resolved at call time from the backend module."""
    return bool(_wb.IS_WINDOWS), _wb.user32, _wb.wt


def is_no_raise_enabled() -> bool:
    """No-raise enforcement is ON unless ``ACF_NO_RAISE`` says otherwise."""
    raw = os.environ.get(NO_RAISE_ENV)
    if raw is None:
        return True
    norm = raw.strip().lower()
    if norm in _FALSY:
        return False
    if norm in _TRUTHY:
        return True
    return True  # unrecognized -> keep the safe default


@dataclass(frozen=True)
class FocusSnapshot:
    """The parts of a window's visible state that an action may disturb."""

    hwnd: int
    foreground_hwnd: int
    iconic: bool
    visible: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "hwnd": self.hwnd,
            "foreground_hwnd": self.foreground_hwnd,
            "iconic": self.iconic,
            "visible": self.visible,
        }


def snapshot(hwnd: int) -> FocusSnapshot:
    """Record foreground + minimized/visible state for ``hwnd``."""
    hwnd = int(hwnd or 0)
    is_win, u32, _wt = _win32()
    if not is_win or u32 is None or hwnd <= 0:
        return FocusSnapshot(hwnd=hwnd, foreground_hwnd=0, iconic=False, visible=True)
    try:
        fg = int(u32.GetForegroundWindow() or 0)
        return FocusSnapshot(
            hwnd=hwnd,
            foreground_hwnd=fg,
            iconic=bool(u32.IsIconic(hwnd)),
            visible=bool(u32.IsWindowVisible(hwnd)),
        )
    except Exception:
        return FocusSnapshot(hwnd=hwnd, foreground_hwnd=0, iconic=False, visible=True)


def _wait_until(predicate, timeout_s: float = SETTLE_TIMEOUT_S) -> bool:
    deadline = time.perf_counter() + max(0.0, timeout_s)
    while time.perf_counter() < deadline:
        if predicate():
            return True
        time.sleep(_POLL_S)
    return bool(predicate())


def _hand_back_foreground(hwnd: int) -> bool:
    """Return the foreground to whoever had it before, without SetForegroundWindow.

    Minimizing the offending window makes Windows activate the next window in the
    z-order (the one that was in front of it), then we re-show it *without*
    activation at the bottom of the z-order so it keeps running un-minimized.
    """
    is_win, u32, wt = _win32()
    if not is_win or u32 is None or wt is None:
        return False
    rc = wt.RECT()
    if not u32.GetWindowRect(hwnd, ctypes.byref(rc)):
        return False
    w = max(1, int(rc.right - rc.left))
    h = max(1, int(rc.bottom - rc.top))
    u32.ShowWindow(hwnd, SW_MINIMIZE)
    _wait_until(lambda: bool(u32.IsIconic(hwnd)), 0.15)
    u32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    return bool(
        u32.SetWindowPos(
            hwnd,
            HWND_BOTTOM,
            int(rc.left),
            int(rc.top),
            w,
            h,
            SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
    )


def window_pid(hwnd: int) -> int:
    """Owning process id of ``hwnd`` (0 when unknown)."""
    is_win, u32, wt = _win32()
    if not is_win or u32 is None or wt is None or not hwnd:
        return 0
    try:
        pid = wt.DWORD(0)
        u32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid))
        return int(pid.value or 0)
    except Exception:
        return 0


def enforce(
    hwnd: int,
    snap: FocusSnapshot | None = None,
    *,
    pid: int = 0,
    timeout_s: float = SETTLE_TIMEOUT_S,
) -> dict[str, Any]:
    """Restore the visible state recorded in ``snap`` after an action touched ``hwnd``.

    ``pid`` is the target process: when the foreground moved to a *different*
    window that still belongs to that process (a modal dialog, a sibling
    window), it is reported but never touched — closing a dialog the app owns
    would break the app, and it is not the human's window either.

    Returns an audit dict (embedded in backend result details as ``no_raise``).
    Never raises: a broken guard must not turn a successful action into a failure.
    """
    hwnd = int(hwnd or 0)
    if snap is None:
        snap = FocusSnapshot(hwnd=hwnd, foreground_hwnd=0, iconic=False, visible=True)
    report: dict[str, Any] = {
        "checked": False,
        "was_iconic": snap.iconic,
        "was_visible": snap.visible,
        "reminimized": False,
        "rehidden": False,
        "demoted": False,
        "foreground_released": False,
        "foreground_before": snap.foreground_hwnd,
        "foreground_after": snap.foreground_hwnd,
        "ok": True,
    }
    if not is_no_raise_enabled():
        report["skipped"] = f"disabled by {NO_RAISE_ENV}"
        return report
    is_win, u32, _wt = _win32()
    if not is_win or u32 is None or hwnd <= 0:
        report["ok"] = False
        report["skipped"] = "win32 unavailable"
        return report
    try:
        if not u32.IsWindow(hwnd):
            report["ok"] = False
            report["skipped"] = "window no longer exists"
            return report
        report["checked"] = True

        if snap.iconic:
            # The action had to restore it to deliver input; put it back to sleep.
            if not u32.IsIconic(hwnd):
                u32.ShowWindow(hwnd, SW_MINIMIZE)
                report["reminimized"] = _wait_until(lambda: bool(u32.IsIconic(hwnd)), timeout_s)
        elif not snap.visible:
            # Acting on a hidden window must not leave it on screen.
            if u32.IsWindowVisible(hwnd):
                u32.ShowWindow(hwnd, SW_HIDE)
                report["rehidden"] = not bool(u32.IsWindowVisible(hwnd))
        else:
            fg = int(u32.GetForegroundWindow() or 0)
            if fg == hwnd and fg != int(snap.foreground_hwnd or 0):
                # The target raised itself; put it back under the human's window.
                released = _hand_back_foreground(hwnd)
                report["foreground_released"] = released
                report["demoted"] = released
            elif fg and fg != int(snap.foreground_hwnd or 0) and fg != hwnd:
                # Somebody else took the foreground. If it is the target's own
                # child/modal window, record it and leave it alone (closing an
                # app dialog is not ours to do); if it is a foreign process it
                # is most likely the human and must not be touched either.
                report["foreign_foreground_hwnd"] = fg
                owner = window_pid(fg)
                report["foreign_foreground_pid"] = owner
                if pid and owner == int(pid):
                    report["foreign_foreground_kind"] = "target_process_sibling"
                elif owner:
                    report["foreign_foreground_kind"] = "foreign_process"

        report["foreground_after"] = int(u32.GetForegroundWindow() or 0)
        report["foreground_preserved"] = report["foreground_after"] == int(snap.foreground_hwnd or 0)
    except Exception as exc:  # pragma: no cover - defensive: guard must never break an action
        report["ok"] = False
        report["error"] = f"{type(exc).__name__}: {exc}"
    return report


def demote_now(hwnd: int, *, timeout_s: float = SETTLE_TIMEOUT_S) -> dict[str, Any]:
    """Force a hand-back when ``hwnd`` currently holds the foreground.

    Unlike :func:`enforce` this does not care what the state was before: it is for
    callers (CLI/MCP entry points) that only know "this window should not be in
    front right now".
    """
    snap = FocusSnapshot(hwnd=int(hwnd or 0), foreground_hwnd=0, iconic=False, visible=True)
    return enforce(hwnd, snap, timeout_s=timeout_s)
