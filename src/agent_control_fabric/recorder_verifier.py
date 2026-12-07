"""Recorder-based verification wrapped to the ACF verifier protocol.

The legacy ``ccfabric.verifier`` proved actions from the *input log*: did the
target actually receive the typed characters, the pressed keys, the scroll
notches or the clicked point? ACF's built-in :class:`ObservationVerifier`
proves outcomes from an external observation (UIA tree / pixels). The two are
complementary: this recorder verifier pairs naturally with
:class:`~virtual_backend.VirtualBackend` (or any live backend that exposes the
same log accessors) and is what offline regression tests use to prove the
planner -> backend chain really delivered the intended input.

Protocol (matches ACF ``verification.py``)
------------------------------------------
``verify(action)`` returns a ``VerificationResult`` whose ``status`` is one of:

* ``satisfied`` -- the recorded log matches the action's expectation;
* ``unsatisfied`` -- the target is reachable but the log contradicts it;
* ``unknown`` -- no record-based check applies, the backend exposes no log,
  or the observation could not be read.

Merge note
----------
Fused from the legacy ``ccfabric.verifier`` in this release.
"""

from __future__ import annotations

from typing import Any, Optional

from .models import Action
from .verification import VerificationResult


class RecorderVerifier:
    """Verify an action against the backend's recorded input log."""

    def __init__(self, backend: Any) -> None:
        self._backend = backend

    # ------------------------------------------------------------- log access
    def _log(self, action: Action, accessor: str) -> tuple[Optional[Any], Optional[str]]:
        getter = getattr(self._backend, accessor, None)
        if not callable(getter):
            return None, f"backend exposes no {accessor} log"
        try:
            return getter(action.target), None
        except Exception as exc:  # verifier must never crash the router run
            return None, f"{accessor} read failed: {exc}"

    # ------------------------------------------------------------- predicates
    def verify(self, action: Action) -> VerificationResult:
        kind = action.kind
        params = action.parameters

        if kind == "type":
            actual, err = self._log(action, "typed_text")
            if err is not None:
                return VerificationResult("unknown", {"reason": err, "method": "typed_text"})
            expected = str(params.get("content", ""))
            satisfied = actual == expected
            return VerificationResult(
                "satisfied" if satisfied else "unsatisfied",
                {"method": "typed_text", "actual": actual, "expected": expected},
            )

        if kind == "press":
            actual, err = self._log(action, "presses")
            if err is not None:
                return VerificationResult("unknown", {"reason": err, "method": "key_log"})
            expected = str(params.get("key", "")).lower()
            satisfied = expected in [str(k).lower() for k in actual]
            return VerificationResult(
                "satisfied" if satisfied else "unsatisfied",
                {"method": "key_log", "actual": actual, "expected": expected},
            )

        if kind == "hotkey":
            actual, err = self._log(action, "presses")
            if err is not None:
                return VerificationResult("unknown", {"reason": err, "method": "key_log"})
            expected = [str(k).lower() for k in params.get("keys", [])]
            recorded = [str(k).lower() for k in actual]
            satisfied = bool(expected) and all(k in recorded for k in expected)
            return VerificationResult(
                "satisfied" if satisfied else "unsatisfied",
                {"method": "key_log", "actual": recorded, "expected": expected},
            )

        if kind in {"click", "double_click", "right_click", "middle_click"}:
            actual, err = self._log(action, "clicks")
            if err is not None:
                return VerificationResult("unknown", {"reason": err, "method": "click_log"})
            x, y = params.get("x"), params.get("y")
            if x is None or y is None:
                return VerificationResult("unknown", {"reason": "click has no point to match", "method": "click_log"})
            satisfied = any(c.get("x") == x and c.get("y") == y for c in actual)
            return VerificationResult(
                "satisfied" if satisfied else "unsatisfied",
                {"method": "click_log", "actual": actual, "expected": {"x": x, "y": y}},
            )

        if kind == "scroll":
            actual, err = self._log(action, "scrolls")
            if err is not None:
                return VerificationResult("unknown", {"reason": err, "method": "scroll_count"})
            if not actual:
                return VerificationResult("unknown", {"reason": "no scroll recorded", "method": "scroll_count"})
            last = actual[-1]
            expected_dir = str(params.get("direction", "down"))
            expected_amount = int(params.get("amount", 1))
            satisfied = last.get("direction") == expected_dir and int(last.get("amount", 0)) == expected_amount
            return VerificationResult(
                "satisfied" if satisfied else "unsatisfied",
                {"method": "scroll_count", "last": last,
                 "expected": {"direction": expected_dir, "amount": expected_amount}},
            )

        return VerificationResult(
            "unknown",
            {"reason": f"no recorder-based check for action kind {kind!r}", "method": "none"},
        )

