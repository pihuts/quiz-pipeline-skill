#!/usr/bin/env python3
"""Tests for the config-driven scenario authoring module."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
MODULE_PATH = SKILL_DIR / "scripts" / "scenario_authoring.py"
SPEC = importlib.util.spec_from_file_location("scenario_authoring", MODULE_PATH)
assert SPEC and SPEC.loader
AUTHORING = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUTHORING)


def valid_config():
    return {
        "title": "Test",
        "topic": "psad_structural",
        "difficulty": "medium",
        "source_paths": ["sources/source.pdf"],
        "params": {
            "L": {
                "unit": "m",
                "check": "positive",
                "default": 4.0,
                "range": [3.0, 6.0, 0.5],
            }
        },
        "questions": ["Determine the result."],
        "scenario_text": "A member has length {L} m.",
        "entity_params": {},
    }


class ValidationTests(unittest.TestCase):
    def test_accepts_config_driven_contract(self):
        self.assertEqual(AUTHORING.validate_config_data(valid_config()), [])

    def test_rejects_julia_interpolation_in_scenario_text(self):
        config = valid_config()
        config["scenario_text"] = 'A member has length $(p["L"]) m.'

        errors = AUTHORING.validate_config_data(config)

        self.assertTrue(any("Julia interpolation" in error for error in errors))

    def test_rejects_unknown_placeholders(self):
        config = valid_config()
        config["scenario_text"] = "A member has width {b}."

        errors = AUTHORING.validate_config_data(config)

        self.assertTrue(any("unknown placeholders: b" in error for error in errors))

    def test_rejects_incomplete_config_driven_contract(self):
        config = valid_config()
        del config["questions"]

        errors = AUTHORING.validate_config_data(config)

        self.assertTrue(any("require params, questions, and scenario_text" in error for error in errors))


class ScaffoldTests(unittest.TestCase):
    def test_scaffold_omits_per_scenario_orchestrator(self):
        with tempfile.TemporaryDirectory() as tmp:
            scenario_dir = Path(tmp) / "scenario"
            AUTHORING.scaffold_scenario(
                scenario_dir,
                title="Test",
                topic="psad_structural",
                difficulty="medium",
                question_count=2,
                trap_count=3,
            )

            config = json.loads((scenario_dir / "config.json").read_text(encoding="utf-8"))
            trap_files = sorted((scenario_dir / "solves").glob("trap_*.jl"))

            self.assertFalse((scenario_dir / "input").exists())
            self.assertEqual(config["source_paths"], ["sources/replace-with-source.ext"])
            self.assertFalse((scenario_dir / "scenario_solver.jl").exists())
            self.assertEqual(len(config["questions"]), 2)
            self.assertEqual(len(trap_files), 3)
            self.assertEqual(AUTHORING.validate_config_data(config), [])


if __name__ == "__main__":
    unittest.main()
