# -*- coding: utf-8 -*-
"""Tests for planner_plan: UI-TARS / Agent-S / UFO2 -> Plan -> ACF Action list.

Pure-stdlib unittest; no real windows, no third-party dependencies.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agent_control_fabric import Action, Target  # noqa: E402

from agent_control_fabric.planner_plan import (  # noqa: E402
    Plan,
    Step,
    parse_agent_s,
    parse_plan,
    parse_ufo2,
    parse_ui_tars,
    plan_to_actions,
)


UI_TARS_1000 = """Thought: I should click the save icon then type a name.
Action: click(start_box='(499,457)')
Action: type(content='hello world')
Action: hotkey(key='ctrl s')
Action: scroll(direction='down', amount=3)
Action: finished(content='done')
"""

UI_TARS_PX = """Action: click(start_box='(1500,800)')
Action: double_click(start_box='(100, 200)')
"""

AGENT_S = """# comment line
Click on the Save button
Type 'quarterly report' into the editor
Press ctrl+s
Scroll down 5 pages
Wait 2 seconds
"""

UFO2 = {
    "apps": [
        {"name": "Notepad", "steps": [
            {"action": "click", "x": 12, "y": 34},
            {"action": "type", "text": "ufo2 doc"},
            {"action": "hotkey", "keys": "ctrl+s"},
        ]},
        {"name": "Calculator", "steps": [
            {"Action": "CLICK", "X": 5, "Y": 6},
        ]},
    ]
}


def _factory(step: Step) -> Target:
    return Target(kind="window", pid=1, window_id=1, title_hint=step.target_window)


class TestParseUiTars(unittest.TestCase):
    def test_ambiguous_coords_default_normalized(self):
        plan = parse_ui_tars("Action: click(start_box='(960,540)')")
        self.assertEqual(plan.coordinate_space, "normalized_1000")

    def test_normalized_coords_auto_detected(self):
        plan = parse_ui_tars(UI_TARS_1000)
        self.assertEqual(plan.coordinate_space, "normalized_1000")
        self.assertEqual(
            [s.tool for s in plan.steps],
            ["click", "type", "key", "scroll", "done"],
        )
        click = plan.steps[0]
        self.assertEqual((click.args["x"], click.args["y"]), (499, 457))
        self.assertEqual(plan.steps[1].args["text"], "hello world")
        self.assertEqual(plan.steps[2].args["keys"], ["ctrl", "s"])
        self.assertEqual(plan.steps[3].args, {"direction": "down", "amount": 3})

    def test_pixel_coords_auto_detected(self):
        plan = parse_ui_tars(UI_TARS_PX)
        self.assertEqual(plan.coordinate_space, "screen_px")
        self.assertEqual(plan.steps[1].tool, "double_click")

    def test_explicit_override(self):
        plan = parse_ui_tars(UI_TARS_1000, coordinate_space="screen_px")
        self.assertEqual(plan.coordinate_space, "screen_px")

    def test_missing_start_box_raises(self):
        with self.assertRaises(ValueError):
            parse_ui_tars("Action: click()")

    def test_unknown_action_raises(self):
        with self.assertRaises(ValueError):
            parse_ui_tars("Action: teleport(target='moon')")


class TestParseAgentS(unittest.TestCase):
    def test_hints_and_keys(self):
        plan = parse_agent_s(AGENT_S)
        self.assertEqual(
            [s.tool for s in plan.steps],
            ["click", "type", "key", "scroll", "wait"],
        )
        self.assertEqual(plan.steps[0].args["ui_hint"], "Save button")
        self.assertEqual(plan.steps[1].args["text"], "quarterly report")
        self.assertEqual(plan.steps[2].args["keys"], ["ctrl", "s"])
        self.assertEqual(plan.steps[3].args, {"direction": "down", "amount": 5})
        self.assertEqual(plan.steps[4].args["seconds"], 2.0)
        self.assertEqual(plan.coordinate_space, "none")

    def test_explicit_pixels(self):
        plan = parse_agent_s("Click at (120, 300)")
        self.assertEqual((plan.steps[0].args["x"], plan.steps[0].args["y"]), (120, 300))
        self.assertEqual(plan.coordinate_space, "screen_px")

    def test_unknown_verb_raises(self):
        with self.assertRaises(ValueError):
            parse_agent_s("Teleport to the moon")


class TestParseUfo2(unittest.TestCase):
    def test_flexible_casing_and_multi_app(self):
        plan = parse_ufo2(UFO2)
        self.assertEqual(len(plan.steps), 4)
        self.assertEqual(plan.steps[0].target_window, "Notepad")
        self.assertEqual(plan.steps[0].args["x"], 12.0)
        self.assertEqual(plan.steps[2].args["keys"], ["ctrl", "s"])
        self.assertEqual(plan.steps[3].target_window, "Calculator")
        self.assertEqual(plan.steps[3].args["x"], 5.0)
        self.assertEqual(plan.coordinate_space, "screen_px")

    def test_json_string_input(self):
        plan = parse_ufo2(json.dumps(UFO2))
        self.assertEqual(plan.steps[1].args["text"], "ufo2 doc")

    def test_bad_action_raises(self):
        with self.assertRaises(ValueError):
            parse_ufo2({"apps": [{"name": "X", "steps": [{"action": "wish"}]}]})


class TestParseDispatch(unittest.TestCase):
    def test_dispatch_and_unknown(self):
        plan = parse_plan(UI_TARS_1000, "ui-tars")
        self.assertEqual(plan.source_format, "ui-tars")
        self.assertTrue(plan.steps)
        with self.assertRaises(ValueError):
            parse_plan("x", "sky-net")

    def test_ir_roundtrip_json(self):
        plan = parse_ufo2(UFO2)
        d = plan.to_dict()
        self.assertEqual(d["steps"][0]["step_id"], "s01")
        self.assertTrue(d["steps"][0]["preconditions"]["window_visible"])


class TestPlanToActions(unittest.TestCase):
    def test_basic_conversion_skips_done(self):
        plan = parse_ui_tars(UI_TARS_1000)
        actions = plan_to_actions(
            plan,
            target_factory=_factory,
            agent_id="agent-01",
            action_id_prefix="plan-",
            window_size=(1920, 1080),
        )
        # finished() terminal step is dropped; four executable actions remain.
        self.assertEqual(len(actions), 4)
        self.assertEqual([a.kind for a in actions], ["click", "type", "hotkey", "scroll"])
        self.assertTrue(all(a.agent_id == "agent-01" for a in actions))
        self.assertEqual(actions[0].action_id, "plan-s01")
        self.assertTrue(all(a.source == "ui-tars" for a in actions))
        self.assertEqual(actions[1].parameters["content"], "hello world")
        self.assertEqual(actions[2].parameters["keys"], ["ctrl", "s"])

    def test_normalized_point_scales_to_pixels(self):
        plan = parse_ui_tars("Action: click(start_box='(500,500)')")
        actions = plan_to_actions(
            plan,
            target_factory=_factory,
            agent_id="agent-01",
            window_size=(800, 600),
        )
        self.assertEqual((actions[0].parameters["x"], actions[0].parameters["y"]), (400.0, 300.0))

    def test_pixel_point_is_not_scaled(self):
        plan = parse_ui_tars("Action: click(start_box='(400,300)')", coordinate_space="screen_px")
        actions = plan_to_actions(
            plan,
            target_factory=_factory,
            agent_id="agent-01",
            window_size=(800, 600),
        )
        self.assertEqual((actions[0].parameters["x"], actions[0].parameters["y"]), (400, 300))

    def test_hint_only_click_carries_selector(self):
        plan = parse_agent_s("Click on the Save button")
        actions = plan_to_actions(
            plan,
            target_factory=_factory,
            agent_id="agent-01",
        )
        self.assertEqual(actions[0].kind, "click")
        self.assertEqual(actions[0].parameters["selector"]["ui_hint"], "Save button")

    def test_single_key_becomes_press(self):
        plan = parse_ui_tars("Action: hotkey(key='enter')")
        actions = plan_to_actions(
            plan,
            target_factory=_factory,
            agent_id="agent-01",
        )
        self.assertEqual(actions[0].kind, "press")
        self.assertEqual(actions[0].parameters["key"], "enter")

    def test_target_factory_receives_step_hint(self):
        captured: list[Step] = []

        def factory(step: Step) -> Target:
            captured.append(step)
            return Target(kind="window", pid=7, window_id=9, title_hint=step.target_window)

        plan = parse_ufo2(UFO2)
        actions = plan_to_actions(plan, target_factory=factory, agent_id="agent-01")
        self.assertEqual(len(captured), len(plan.steps))
        self.assertEqual(actions[0].target.title_hint, "Notepad")
        self.assertEqual((actions[0].target.pid, actions[0].target.window_id), (7, 9))


if __name__ == "__main__":
    unittest.main(verbosity=2)
