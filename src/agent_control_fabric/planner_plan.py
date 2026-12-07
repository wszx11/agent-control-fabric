"""Plan-level planner adapters: UI-TARS / Agent-S / UFO2 -> ACF Action list.

This module is the port of the legacy ``ccfabric.planner`` layer into ACF. ACF's
``normalize.py`` only normalizes a *single* action; this module adds the missing
*plan* layer: parse a whole planner transcript / orchestrator JSON into a unified
:class:`Plan` / :class:`Step` intermediate representation (IR), then convert the
IR into canonical ACF :class:`Action` objects by delegating every per-step
coordinate/DSL/semantic normalization to :func:`normalize_action` -- no second
coordinate scaling implementation is introduced here.

Coordinate-space rules (preserved from the legacy planner)
-----------------------------------------------------------
* UI-TARS v1.0 emits normalized coords in [0, 1000]; UI-TARS-1.5 emits
  absolute screen pixels. Auto-detection: every parsed coordinate pair is
  ``<= 1000`` on both axes -> ``normalized_1000``; otherwise ``screen_px``.
  An explicit ``coordinate_space`` override wins over auto-detection.
* UFO2 keys are matched case-insensitively (``Action``/``X``/``Y``/``Hotkey``
  all parse).
* ``screen_px`` maps to ACF coord_space ``pixel``; ``normalized_1000`` maps
  through unchanged; ``none`` (hint-only steps, no coordinates) maps to
  ``pixel`` and carries no point.

Merge note
----------
Fused from the legacy ``ccfabric.planner`` (v0.1.0) in this release; the coordinate
scaling itself is NOT re-implemented here — every step is handed to
:func:`normalize_action`, so there is one scaling rule in the whole project.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Mapping, Optional

from .models import Action, Target
from .normalize import normalize_action


PLANNER_FORMATS = ("ui-tars", "agent-s", "ufo2")
TOOLS = ("click", "double_click", "right_click", "type", "scroll", "key", "wait", "done")

# ACF normalize_action coord_space values accepted by the scaling branch.
_ACF_PIXEL = "pixel"
_ACF_NORMALIZED = "normalized_1000"


@dataclass
class Step:
    """Unified plan step (IR)."""

    step_id: str
    tool: str
    args: dict = field(default_factory=dict)
    target_window: Optional[str] = None
    # precondition keys: window_active / window_visible / rect_in_view (bool)
    preconditions: dict = field(default_factory=dict)
    raw_format: str = ""
    raw_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Plan:
    """Unified plan produced by an adapter."""

    name: str
    source_format: str
    coordinate_space: str = "screen_px"  # screen_px | normalized_1000 | none
    steps: list[Step] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source_format": self.source_format,
            "coordinate_space": self.coordinate_space,
            "steps": [s.to_dict() for s in self.steps],
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)


# --------------------------------------------------------------------------
# ui-tars
# --------------------------------------------------------------------------
_UI_TARS_ACTION_RE = re.compile(r"^\s*Action:\s*(\w+)\((.*)\)\s*$", re.S)
_UI_TARS_ARG_RE = re.compile(
    r"(\w+)\s*=\s*('([^']*)'|\"([^\"]*)\"|\(([^)]*)\)|\[([^\]]*)\)|([^,\s)]+))"
)


def _parse_kv(argstr: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for m in _UI_TARS_ARG_RE.finditer(argstr):
        key = m.group(1)
        val = next((g for g in m.groups()[2:] if g is not None), "")
        val = val.strip()
        if re.fullmatch(r"-?\d+(\.\d+)?", val):
            out[key] = float(val) if "." in val else int(val)
        elif val.lower() in ("true", "false"):
            out[key] = val.lower() == "true"
        else:
            out[key] = val
    return out


def _coord_tuple(v: Any) -> Optional[tuple[float, float]]:
    if isinstance(v, str):
        nums = re.findall(r"-?\d+(?:\.\d+)?", v)
        if len(nums) >= 2:
            return float(nums[0]), float(nums[1])
    elif isinstance(v, (list, tuple)) and len(v) >= 2:
        return float(v[0]), float(v[1])
    return None


def _window_preconds(active: bool, visible: bool, rect_in_view: bool) -> dict[str, bool]:
    return {"window_active": active, "window_visible": visible, "rect_in_view": rect_in_view}


def parse_ui_tars(
    text: str,
    plan_name: str = "ui-tars-plan",
    coordinate_space: str = "auto",
) -> Plan:
    """Parse UI-TARS style ``Action: name(args)`` lines into a Plan.

    ``coordinate_space`` is ``auto`` (default), ``normalized_1000`` or
    ``screen_px``. Under ``auto``, all parsed coords <= 1000 on both axes are
    treated as normalized_1000; any coordinate above 1000 forces screen_px.
    """
    steps: list[Step] = []
    idx = 0
    all_coords: list[tuple[float, float]] = []
    raw_actions: list[tuple[str, dict[str, Any]]] = []

    for block in text.splitlines():
        m = _UI_TARS_ACTION_RE.match(block.strip())
        if not m:
            continue
        raw_actions.append((m.group(1).lower(), _parse_kv(m.group(2))))
        for v in raw_actions[-1][1].values():
            c = _coord_tuple(v)
            if c:
                all_coords.append(c)

    if coordinate_space == "auto":
        resolved = (
            "normalized_1000"
            if all_coords and all(x <= 1000 and y <= 1000 for x, y in all_coords)
            else "screen_px"
        )
    else:
        resolved = coordinate_space

    tool_map = {
        "click": "click",
        "double_click": "double_click",
        "right_click": "right_click",
        "left_double": "double_click",
        "type": "type",
        "scroll": "scroll",
        "hotkey": "key",
        "key": "key",
        "wait": "wait",
        "finished": "done",
        "call_user": "done",
    }
    for action, args in raw_actions:
        idx += 1
        tool = tool_map.get(action)
        if tool is None:
            raise ValueError(f"ui-tars: unsupported action '{action}'")
        sargs: dict[str, Any] = {}
        if tool in ("click", "double_click", "right_click"):
            c = _coord_tuple(args.get("start_box") or args.get("element_box"))
            if not c:
                raise ValueError(f"ui-tars: {action} without start_box")
            sargs.update(x=c[0], y=c[1])
        elif tool == "type":
            if "content" not in args:
                raise ValueError("ui-tars: type without content")
            sargs["text"] = args["content"]
        elif tool == "key":
            combo = args.get("key") or args.get("button")
            if not combo:
                raise ValueError("ui-tars: hotkey without key")
            sargs["keys"] = [k for k in re.split(r"[\s+]", str(combo)) if k]
        elif tool == "scroll":
            sargs["direction"] = args.get("direction", "down")
            amt = args.get("amount") or args.get("pixels") or 3
            try:
                sargs["amount"] = int(amt)
            except (TypeError, ValueError):
                sargs["amount"] = 3
        elif tool == "wait":
            sargs["seconds"] = args.get("time", 1.0)
        elif tool == "done":
            sargs["content"] = args.get("content", "")
        steps.append(
            Step(
                step_id=f"s{idx:02d}",
                tool=tool,
                args=sargs,
                preconditions=_window_preconds(True, True, True),
                raw_format="ui-tars",
                raw_text=f"{action}({args})",
            )
        )
    return Plan(name=plan_name, source_format="ui-tars", coordinate_space=resolved, steps=steps)


# --------------------------------------------------------------------------
# agent-s (natural language)
# --------------------------------------------------------------------------
_HINT_VERBS = [
    ("double click", "double_click"),
    ("double-click", "double_click"),
    ("right click", "right_click"),
    ("right-click", "right_click"),
    ("click", "click"),
    ("type", "type"),
    ("press", "key"),
    ("scroll", "scroll"),
    ("wait", "wait"),
]


def parse_agent_s(text: str, plan_name: str = "agent-s-plan") -> Plan:
    """Parse Agent-S natural-language steps.

    Recognized verbs: click / double click / right click / type / press /
    scroll / wait. Text may embed quoted content or ``click at (x, y)`` pixel
    coordinates; hint-only clicks carry a ``ui_hint`` and resolve later.
    """
    steps: list[Step] = []
    idx = 0
    for line in text.strip().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        low = line.lower()
        idx += 1
        tool, sargs = None, {}
        for verb, t in _HINT_VERBS:
            if low.startswith(verb):
                tool = t
                rest = line[len(verb):].strip()
                break
        if tool is None:
            raise ValueError(f"agent-s: unrecognized step '{line}'")
        if tool in ("click", "double_click", "right_click"):
            m = re.search(r"\(?(-?\d+)\s*,\s*(-?\d+)\)?", rest)
            if m:
                sargs.update(x=float(m.group(1)), y=float(m.group(2)))
            else:
                hint = re.sub(r"^(?:(?:on|at|the)\s+)+", "", rest, flags=re.I)
                hint = re.sub(r"^[\"']+|[\"']+$", "", hint)
                sargs["ui_hint"] = hint
        elif tool == "type":
            m = re.search(r"'([^']*)'|\"([^\"]*)\"", line)
            sargs["text"] = next((g for g in m.groups() if g is not None), "") if m else rest.strip("'\" ")
        elif tool == "key":
            sargs["keys"] = [k.strip() for k in re.split(r"\s*\+\s*", rest.strip(" '\"")) if k.strip()]
        elif tool == "scroll":
            m = re.search(r"(up|down)", low)
            n = re.search(r"(\d+)", low)
            sargs["direction"] = m.group(1) if m else "down"
            sargs["amount"] = int(n.group(1)) if n else 3
        elif tool == "wait":
            n = re.search(r"(\d+(?:\.\d+)?)", low)
            sargs["seconds"] = float(n.group(1)) if n else 1.0
        steps.append(
            Step(
                step_id=f"s{idx:02d}",
                tool=tool,
                args=sargs,
                preconditions=_window_preconds(True, True, True),
                raw_format="agent-s",
                raw_text=line,
            )
        )
    if not steps:
        raise ValueError("agent-s: no steps parsed")
    return Plan(
        name=plan_name,
        source_format="agent-s",
        coordinate_space="screen_px" if all("x" in s.args for s in steps) else "none",
        steps=steps,
    )


# --------------------------------------------------------------------------
# ufo2 (orchestrator JSON)
# --------------------------------------------------------------------------
def _cget(d: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """Case-insensitive dict lookup: matches ``action``/``Action``/``ACTION``."""
    for k in keys:
        for actual in d:
            if actual.lower() == k.lower():
                return d[actual]
    return default


def parse_ufo2(data: Any, plan_name: str = "ufo2-plan") -> Plan:
    """Parse UFO2 orchestrator JSON (string or dict) into a Plan."""
    if isinstance(data, str):
        data = json.loads(data)
    if not isinstance(data, dict):
        raise ValueError("ufo2: JSON object expected")
    steps: list[Step] = []
    idx = 0
    apps = data.get("apps") or [
        {"name": _cget(data, "app", "application", default=""), "steps": data.get("steps") or []}
    ]
    for app in apps:
        wname = _cget(app, "name", "app", "application", default="") if isinstance(app, dict) else ""
        raw_steps = _cget(app, "steps", default=[]) if isinstance(app, dict) else []
        for rs in raw_steps:
            if not isinstance(rs, dict):
                continue
            idx += 1
            action = str(_cget(rs, "action", "type", default="")).lower()
            alias = {"hotkey": "key", "press": "key"}
            act = alias.get(action, action)
            tool = act if act in TOOLS else None
            if tool is None:
                raise ValueError(f"ufo2: unsupported action '{action}'")
            sargs: dict[str, Any] = {}
            if tool in ("click", "double_click", "right_click"):
                x, y = _cget(rs, "x"), _cget(rs, "y")
                if x is None or y is None:
                    raise ValueError(f"ufo2: {tool} step without x/y")
                sargs.update(x=float(x), y=float(y))
            elif tool == "type":
                sargs["text"] = str(_cget(rs, "text", "content", default=""))
            elif tool == "key":
                combo = str(_cget(rs, "key", "keys", "hotkey", default=""))
                sargs["keys"] = [k for k in re.split(r"[\s+]", combo) if k]
            elif tool == "scroll":
                sargs["direction"] = str(_cget(rs, "direction", default="down"))
                sargs["amount"] = int(_cget(rs, "amount", default=3))
            elif tool == "wait":
                sargs["seconds"] = float(_cget(rs, "seconds", default=1.0))
            elif tool == "done":
                sargs["content"] = str(_cget(rs, "content", default=""))
            steps.append(
                Step(
                    step_id=f"s{idx:02d}",
                    tool=tool,
                    args=sargs,
                    target_window=(str(wname) if wname else None),
                    preconditions=_window_preconds(True, True, True),
                    raw_format="ufo2",
                    raw_text=json.dumps(rs, ensure_ascii=False),
                )
            )
    if not steps:
        raise ValueError("ufo2: no steps parsed")
    has_coords = all(
        ("x" in s.args) or s.tool in ("type", "key", "wait", "done") for s in steps
    )
    return Plan(
        name=plan_name,
        source_format="ufo2",
        coordinate_space="screen_px" if has_coords else "none",
        steps=steps,
    )


# --------------------------------------------------------------------------
# unified entry
# --------------------------------------------------------------------------
def parse_plan(text_or_json: str, source_format: str, plan_name: str = "", **kw: Any) -> Plan:
    """Dispatch to the right adapter by ``source_format``."""
    if source_format not in PLANNER_FORMATS:
        raise ValueError(f"unknown source_format {source_format!r}; expected one of {PLANNER_FORMATS}")
    name = plan_name or f"{source_format}-plan"
    if source_format == "ui-tars":
        return parse_ui_tars(text_or_json, plan_name=name, **kw)
    if source_format == "agent-s":
        return parse_agent_s(text_or_json, plan_name=name)
    return parse_ufo2(text_or_json, plan_name=name)


# --------------------------------------------------------------------------
# IR -> canonical ACF Action list
# --------------------------------------------------------------------------
def _space_to_acf(space: str) -> str:
    """Map IR coordinate_space onto the value normalize_action understands."""
    if space == "normalized_1000":
        return _ACF_NORMALIZED
    return _ACF_PIXEL  # screen_px / none both carry no 1000-space scaling


def _step_to_raw(step: Step) -> dict[str, Any]:
    """Build the raw planner mapping consumed by normalize_action for one step."""
    a = step.args
    if step.tool in ("click", "double_click", "right_click"):
        if "ui_hint" in a:
            return {"action": step.tool, "selector": {"ui_hint": a["ui_hint"]}}
        return {"action": step.tool, "start_box": [a["x"], a["y"]]}
    if step.tool == "type":
        return {"action": "type", "content": a.get("text", "")}
    if step.tool == "key":
        keys = a.get("keys", [])
        if len(keys) >= 2:
            return {"action": "hotkey", "keys": list(keys)}
        return {"action": "press", "key": keys[0] if keys else ""}
    if step.tool == "scroll":
        return {"action": "scroll", "direction": a.get("direction", "down"), "amount": a.get("amount", 3)}
    if step.tool == "wait":
        return {"action": "wait", "time": a.get("seconds", 1.0)}
    # done / terminal steps have no ACF executable action kind; dropped upstream.
    return {"action": step.tool, **a}


def plan_to_actions(
    plan: Plan,
    *,
    target_factory: Callable[[Step], Target],
    agent_id: str,
    action_id_prefix: str = "plan-",
    coord_space: Optional[str] = None,
    window_size: tuple[int, int] | None = None,
) -> list[Action]:
    """Convert plan steps into canonical ACF Actions.

    Parameters
    ----------
    plan:
        Parsed :class:`Plan`.
    target_factory:
        Called per step with the :class:`Step`; must return a resolved
        :class:`Target` (window targets need positive pid / window_id, which
        the planner layer cannot invent).
    agent_id:
        Agent id stamped onto every emitted Action.
    action_id_prefix:
        Prefix combined with ``step.step_id`` to form ``action_id``.
    coord_space:
        Override for the coordinate space sent to normalize_action. When
        ``None`` it is derived from ``plan.coordinate_space``
        (``screen_px``/``none`` -> ``pixel``, ``normalized_1000`` ->
        ``normalized_1000``).
    window_size:
        Optional ``(width, height)`` used to scale normalized_1000 points to
        pixels; passed straight through to normalize_action.

    Terminal ``done`` steps are skipped: ACF's canonical action kinds have no
    "finished" terminal marker.
    """
    space = _space_to_acf(plan.coordinate_space) if coord_space is None else coord_space
    actions: list[Action] = []
    for step in plan.steps:
        if step.tool == "done":
            continue
        raw = _step_to_raw(step)
        target = target_factory(step)
        actions.append(
            normalize_action(
                plan.source_format,
                raw,
                target=target,
                action_id=f"{action_id_prefix}{step.step_id}",
                agent_id=agent_id,
                coord_space=space,
                window_size=window_size,
            )
        )
    return actions

