"""Public package surface for agent-control-fabric.

`__version__` is the single source of truth for the version number. The CLI
(`cli.py`) and the MCP server (`mcp_server.py`) both import it, and
`tests/test_main_entry.py` asserts it matches `pyproject.toml`, so a release
cannot ship with metadata and runtime disagreeing.
"""

__version__ = "0.6.0"

from .backends import CompositeBackend, CuaDriverBackend, DryRunBackend, FunctionBackend
from .capture import CaptureResult, capture_window_offscreen
from .cloudpc import (
    call_cua_driver_tool,
    capture_cloudpc_offscreen,
    cloudpc_status,
    enqueue_cloudpc_a2a,
    find_cloudpc_session_window,
    peek_cloudpc_screen,
    resolve_cua_driver_path,
    route_cloudpc_window_action,
)
from .layout import InputSnapshot, PARKING_SLOTS, UserInputGuard, park_window_noactivate, sample_input_state
from .focus import FocusSnapshot, NO_RAISE_ENV, demote_now, enforce, is_no_raise_enabled, snapshot
from .locks import ResourceLock, active_keys, peek
from .models import Action, ActionValidationError, BackendResult, Target
from .normalize import DslAdapter, SemanticAdapter, CoordinateAdapter, normalize_action
from .planner_plan import (
    Plan,
    Step,
    parse_agent_s,
    parse_plan,
    parse_ufo2,
    parse_ui_tars,
    plan_to_actions,
)
from .recorder_verifier import RecorderVerifier
from .virtual_backend import VirtualBackend, VirtualWindow
from .policy import NO_FOREGROUND_ENV, check_foreground_allowed, is_foreground_request, is_no_foreground_enforced
from .retrospect import RetrospectReport, is_test_record, record_trajectory, run_retrospect
from .router import ActionRouter
from .todesk import copy_files_to_clipboard, get_todesk_telemetry, prepare_sanitized_bundle
from .uia_backend import UIABackend, observe_window_uia
from .verification import ObservationVerifier, StaticVerifier, VerificationResult
from .virtual_desktop import VirtualDesktop, VirtualDesktopError, run_on_virtual_desktop
from .win32_backend import Win32Backend, WindowInfo

__all__ = [
    "__version__",
    "Action",
    "ActionRouter",
    "ActionValidationError",
    "NO_FOREGROUND_ENV",
    "check_foreground_allowed",
    "is_foreground_request",
    "is_no_foreground_enforced",
    "DslAdapter",
    "BackendResult",
    "CaptureResult",
    "CompositeBackend",
    "CuaDriverBackend",
    "DryRunBackend",
    "FunctionBackend",
    "InputSnapshot",
    "FocusSnapshot",
    "NO_RAISE_ENV",
    "demote_now",
    "enforce",
    "is_no_raise_enabled",
    "snapshot",
    "ObservationVerifier",
    "PARKING_SLOTS",
    "ResourceLock",
    "RetrospectReport",
    "StaticVerifier",
    "Target",
    "SemanticAdapter",
    "UIABackend",
    "CoordinateAdapter",
    "UserInputGuard",
    "VirtualDesktop",
    "VirtualDesktopError",
    "run_on_virtual_desktop",
    "VerificationResult",
    "Win32Backend",
    "WindowInfo",
    "active_keys",
    "capture_cloudpc_offscreen",
    "capture_window_offscreen",
    "cloudpc_status",
    "copy_files_to_clipboard",
    "enqueue_cloudpc_a2a",
    "get_todesk_telemetry",
    "normalize_action",
    "Plan",
    "Step",
    "parse_agent_s",
    "parse_plan",
    "parse_ufo2",
    "parse_ui_tars",
    "plan_to_actions",
    "RecorderVerifier",
    "VirtualBackend",
    "VirtualWindow",
    "observe_window_uia",
    "park_window_noactivate",
    "peek",
    "prepare_sanitized_bundle",
    "record_trajectory",
    "is_test_record",
    "route_cloudpc_window_action",
    "run_retrospect",
    "sample_input_state",
]

