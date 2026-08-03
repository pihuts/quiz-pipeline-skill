#!/usr/bin/env python3
"""Regression tests for the unified check_and_upload.py entry point."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SKILL_DIR = Path(__file__).resolve().parents[1]
UPLOADER_PATH = SKILL_DIR / "scripts" / "check_and_upload.py"
SPEC = importlib.util.spec_from_file_location("check_and_upload", UPLOADER_PATH)
assert SPEC and SPEC.loader
UPLOADER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(UPLOADER)


class ValidateConfigTests(unittest.TestCase):
    def test_rejects_param_range_without_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            scenario_dir = Path(tmp)
            (scenario_dir / "config.json").write_text(
                json.dumps({
                    "title": "T",
                    "topic": "mstc_construction",
                    "difficulty": "medium",
                    "source_paths": ["sources/source.txt"],
                    "param_ranges": {"x": [1, 10]},
                }),
                encoding="utf-8",
            )

            errors = UPLOADER.validate_config(scenario_dir)

        self.assertIn("must be a 3-element [lo, hi, step] array", errors[0])

    def test_rejects_malformed_config_driven_scenario_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            scenario_dir = Path(tmp)
            (scenario_dir / "config.json").write_text(
                json.dumps({
                    "title": "T",
                    "topic": "mstc_construction",
                    "difficulty": "medium",
                    "source_paths": ["sources/source.txt"],
                    "params": {
                        "x": {
                            "unit": "m",
                            "check": "positive",
                            "default": 2,
                            "range": [1, 3, 0.5],
                        }
                    },
                    "questions": ["Q"],
                    "scenario_text": "Value: $(p[])",
                }),
                encoding="utf-8",
            )

            errors = UPLOADER.validate_config(scenario_dir)

        self.assertTrue(any("Julia interpolation" in error for error in errors))

    def test_variant_revision_uses_filename_index(self):
        self.assertEqual(UPLOADER.variant_revision("final_output-v1.json"), 2)
        self.assertEqual(UPLOADER.variant_revision("final_output-v5.json"), 6)
        self.assertIsNone(UPLOADER.variant_revision("final_output-extra.json"))


class CompatGateTests(unittest.TestCase):
    def test_explicit_skip_is_the_only_successful_bypass(self):
        passed, message = UPLOADER.run_compat_check(Path("missing"), skip=True)

        self.assertTrue(passed)
        self.assertEqual(message, "skipped")

    def test_missing_checker_fails_closed(self):
        with patch.object(UPLOADER, "JULIA_COMPAT_CHECKER", Path("missing-checker")):
            passed, message = UPLOADER.run_compat_check(Path("."))

        self.assertFalse(passed)
        self.assertEqual(message, "checker_not_found")

    def test_missing_julia_fails_closed(self):
        with patch.object(UPLOADER, "JULIA_COMPAT_CHECKER", Path(__file__)):
            with patch.object(UPLOADER.shutil, "which", return_value=None):
                passed, message = UPLOADER.run_compat_check(Path("."))

        self.assertFalse(passed)
        self.assertEqual(message, "julia_not_found")

    def test_missing_scenario_directory_fails_closed(self):
        with patch.object(UPLOADER, "JULIA_COMPAT_CHECKER", Path(__file__)):
            with patch.object(UPLOADER.shutil, "which", return_value="julia"):
                passed, message = UPLOADER.run_compat_check(Path("missing-scenario"))

        self.assertFalse(passed)
        self.assertEqual(message, "scenario_dir_not_found")

    def test_checker_execution_error_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(UPLOADER, "JULIA_COMPAT_CHECKER", Path(__file__)):
                with patch.object(UPLOADER.shutil, "which", return_value="julia"):
                    with patch.object(UPLOADER.subprocess, "run", side_effect=OSError("boom")):
                        passed, message = UPLOADER.run_compat_check(Path(tmp))

        self.assertFalse(passed)
        self.assertEqual(message, "run_error")

    def test_config_driven_solver_uses_shared_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            scenario_dir = Path(tmp)
            (scenario_dir / "config.json").write_text(
                json.dumps({
                    "params": {},
                    "questions": [],
                    "scenario_text": "Test",
                }),
                encoding="utf-8",
            )
            with patch.object(UPLOADER.shutil, "which", return_value="julia"):
                with patch.object(UPLOADER.subprocess, "run") as run:
                    run.return_value.returncode = 0
                    run.return_value.stdout = ""
                    run.return_value.stderr = ""
                    (scenario_dir / "main").mkdir()
                    (scenario_dir / "main" / "final_output.json").write_text(
                        "{}", encoding="utf-8"
                    )

                    passed, _ = UPLOADER.run_julia_solver(scenario_dir, variant=2)

        self.assertTrue(passed)
        command = run.call_args.args[0]
        self.assertIn(str(UPLOADER.GENERIC_SCENARIO_RUNNER), command)
        self.assertIn(str(scenario_dir), command)


class UpsertQuestionsTests(unittest.TestCase):
    def test_solution_tabs_are_flattened_with_track_metadata(self):
        question = {
            "question_text": "Q",
            "choices": ["A", "B", "C", "D"],
            "correct_answer_text": "A",
            "solution_tabs": [
                {
                    "label": "Solution",
                    "mistake_desc": None,
                    "steps": [{"type": "parameters", "content": "x = 2", "step_title": "Given"}],
                },
                {
                    "label": "Forgot Area",
                    "mistake_desc": "The area term was omitted.",
                    "steps": [{"type": "parameters", "content": "x = 2", "step_title": "Given (incorrect)"}],
                },
            ],
        }

        with patch.object(UPLOADER, "rest_delete", return_value=(204, "")):
            with patch.object(UPLOADER, "rest_post", return_value=(201, "[]", None)) as post:
                passed, _ = UPLOADER.upsert_questions(
                    "https://example.test",
                    {},
                    "scenario-id",
                    [question],
                    UPLOADER.LEGACY_QUESTION_COLUMNS,
                )

        self.assertTrue(passed)
        rows = post.call_args.args[2]
        steps = rows[0]["steps"]
        self.assertEqual(steps[0]["solution_track_label"], "Solution")
        self.assertEqual(steps[0]["solution_track_kind"], "canonical")
        self.assertEqual(steps[1]["solution_track_label"], "Forgot Area")
        self.assertEqual(steps[1]["solution_track_kind"], "trap")
        self.assertEqual(steps[1]["solution_track_mistake_desc"], "The area term was omitted.")

    def test_delete_failure_blocks_insert(self):
        with patch.object(UPLOADER, "rest_delete", return_value=(500, "delete failed")):
            with patch.object(UPLOADER, "rest_post") as post:
                passed, count = UPLOADER.upsert_questions(
                    "https://example.test",
                    {},
                    "scenario-id",
                    [{"question_text": "Q", "choices": ["A", "B", "C", "D"]}],
                    UPLOADER.LEGACY_QUESTION_COLUMNS,
                )

        self.assertFalse(passed)
        self.assertEqual(count, 0)
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
