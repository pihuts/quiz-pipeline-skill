#!/usr/bin/env python3
"""Scaffold and validate config-driven quiz scenarios."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

VALID_TOPIC_SLUGS = frozenset({
    "mstc_economics", "mstc_mathematics", "mstc_surveying",
    "mstc_transportation", "mstc_construction",
    "hpge_fluid_mechanics", "hpge_hydraulics", "hpge_hydrology",
    "hpge_geotechnical", "psad_structural", "psad_mechanics",
})
VALID_DIFFICULTIES = frozenset({"easy", "medium", "hard"})
VALID_CHECKS = frozenset({"positive", "nonneg", "nonzero", "fraction", "none"})
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
JULIA_TEMPLATE_RE = re.compile(r"\$\(\s*p\s*\[")
SOURCE_PREFIX = "sources/"


def _validate_range(path: str, value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) != 3:
        return [f"{path} must be a 3-element [lo, hi, step] array."]
    lo, hi, step = value
    if not all(isinstance(item, (int, float)) and not isinstance(item, bool)
               for item in value):
        return [f"{path}: [lo, hi, step] must be numeric."]
    errors = []
    if lo >= hi:
        errors.append(f"{path}: lo ({lo}) must be less than hi ({hi}).")
    if step <= 0:
        errors.append(f"{path}: step ({step}) must be positive.")
    if step >= hi - lo:
        errors.append(f"{path}: step ({step}) must be smaller than range ({hi - lo}).")
    return errors


def validate_config_data(config: Any) -> list[str]:
    """Return all authoring errors for one parsed config."""
    if not isinstance(config, dict):
        return ["config.json must be a JSON object."]

    errors: list[str] = []
    for field in ("title", "topic", "difficulty"):
        if field not in config:
            errors.append(f"config.json missing required field: {field}")

    if config.get("topic") not in VALID_TOPIC_SLUGS:
        errors.append(f"config.json topic must be a valid slug, got: {config.get('topic')}.")
    if config.get("difficulty") not in VALID_DIFFICULTIES:
        errors.append(
            "config.json difficulty must be easy|medium|hard, "
            f"got: {config.get('difficulty')}."
        )
    if config.get("image_path") is not None and not isinstance(config.get("image_path"), str):
        errors.append("config.json image_path must be a string or null.")
    source_paths = config.get("source_paths")
    if (
        not isinstance(source_paths, list)
        or not source_paths
        or not all(isinstance(path, str) and path.strip() for path in source_paths)
    ):
        errors.append("config.json source_paths must be a non-empty string array.")
    else:
        normalized_paths = [path.replace("\\", "/") for path in source_paths]
        invalid = [path for path in normalized_paths if not path.startswith(SOURCE_PREFIX)]
        if invalid:
            errors.append(
                "config.json source_paths entries must start with sources/: "
                + ", ".join(invalid)
            )
        basenames = [Path(path).name.casefold() for path in normalized_paths]
        if len(basenames) != len(set(basenames)):
            errors.append("config.json source_paths must have unique filenames.")

    precision = config.get("precision", 2)
    if not isinstance(precision, int) or isinstance(precision, bool) or not 0 <= precision <= 5:
        errors.append(f"config.json precision must be an integer 0-5, got: {precision}.")

    params = config.get("params")
    questions = config.get("questions")
    scenario_text = config.get("scenario_text")
    config_driven_fields = (params, questions, scenario_text)
    config_driven = any(value is not None for value in config_driven_fields)

    if config_driven and not all(value is not None for value in config_driven_fields):
        errors.append(
            "Config-driven scenarios require params, questions, and scenario_text together."
        )

    if config_driven:
        if not isinstance(params, dict) or not params:
            errors.append("config.json params must be a non-empty JSON object.")
            params = {}
        else:
            for key, entry in params.items():
                path = f"config.json params.{key}"
                if not isinstance(entry, dict):
                    errors.append(f"{path} must be an object.")
                    continue
                if "unit" not in entry:
                    errors.append(f"{path} missing required 'unit' field.")
                if "default" not in entry:
                    errors.append(f"{path} missing required 'default' field.")
                check = entry.get("check", "none")
                if check not in VALID_CHECKS:
                    errors.append(
                        f"{path}.check must be one of {', '.join(sorted(VALID_CHECKS))}."
                    )
                if "range" in entry:
                    errors.extend(_validate_range(f"{path}.range", entry["range"]))

        if not isinstance(questions, list) or not questions:
            errors.append("config.json questions must be a non-empty array.")
        elif not all(isinstance(question, str) and question.strip() for question in questions):
            errors.append("config.json questions must contain non-empty strings.")

        if not isinstance(scenario_text, str) or not scenario_text.strip():
            errors.append("config.json scenario_text must be a non-empty string.")
        else:
            if JULIA_TEMPLATE_RE.search(scenario_text):
                errors.append(
                    "config.json scenario_text uses Julia interpolation. "
                    "Use {param_name} placeholders."
                )
            placeholders = set(PLACEHOLDER_RE.findall(scenario_text))
            param_keys = set(params)
            unknown = sorted(placeholders - param_keys)
            if unknown:
                errors.append(
                    "config.json scenario_text has unknown placeholders: "
                    + ", ".join(unknown)
                )
            residual = PLACEHOLDER_RE.sub("", scenario_text)
            if "{" in residual or "}" in residual:
                errors.append(
                    "config.json scenario_text has malformed braces; "
                    "use {param_name} placeholders."
                )

    param_ranges = config.get("param_ranges")
    if param_ranges is not None:
        if not isinstance(param_ranges, dict):
            errors.append("config.json param_ranges must be a JSON object.")
        else:
            for key, value in param_ranges.items():
                errors.extend(_validate_range(f"config.json param_ranges.{key}", value))

    entity_params = config.get("entity_params", {})
    if not isinstance(entity_params, dict):
        errors.append("config.json entity_params must be a JSON object.")
    else:
        for key, values in entity_params.items():
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(value, str) and value for value in values)
            ):
                errors.append(
                    f"config.json entity_params.{key} must be a non-empty string array."
                )

    return errors


def validate_config(scenario_dir: Path) -> list[str]:
    config_path = scenario_dir / "config.json"
    if not config_path.exists():
        return ["Missing config.json -- required."]
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return [f"config.json is not valid JSON: {exc}"]
    errors = validate_config_data(config)
    source_paths = config.get("source_paths")
    if isinstance(source_paths, list):
        project_root = scenario_dir.resolve()
        while project_root.parent != project_root and not (project_root / "sources").is_dir():
            project_root = project_root.parent
        sources_dir = project_root / "sources"
        if not sources_dir.is_dir():
            errors.append("Missing shared sources/ directory at the repository root.")
        else:
            known_basenames: dict[str, Path] = {}
            duplicate_basenames: set[str] = set()
            for source_file in sources_dir.rglob("*"):
                if not source_file.is_file():
                    continue
                key = source_file.name.casefold()
                if key in known_basenames:
                    duplicate_basenames.add(source_file.name)
                else:
                    known_basenames[key] = source_file
            if duplicate_basenames:
                errors.append(
                    "sources/ contains duplicate filenames: "
                    + ", ".join(sorted(duplicate_basenames))
                )
            for source_path in source_paths:
                if not isinstance(source_path, str):
                    continue
                normalized = source_path.replace("\\", "/")
                resolved = (project_root / normalized).resolve()
                try:
                    resolved.relative_to(sources_dir.resolve())
                except ValueError:
                    continue
                if not resolved.is_file():
                    errors.append(f"Source file not found: {normalized}")
    return errors


def _solve_template(question_count: int, trap_index: int | None = None) -> str:
    if trap_index is None:
        label = '"Solution" nothing'
        factor = 1
        title = "Result"
        annotation = "replace with the canonical engineering calculation"
    else:
        label = (
            f'"Plausible Mistake {trap_index}" '
            f'"Replace with the description of mistake {trap_index}."'
        )
        factor = trap_index + 1
        title = "Result (incorrect)"
        annotation = f"mistake: replace with mistake {trap_index}"
    functions = []
    for index in range(1, question_count + 1):
        functions.append(
            f"""function solve_{index}(params)
    x = params["x"]
    steps = []

    @smartmath steps "Given parameters" type="parameters" begin
        x ; "starter parameter" ;
    end

    @smartmath steps "{title}" type="result" begin
        answer = x * {factor} |> u"m/m" ; "{annotation}" ;
    end

    computed = Dict(:answer => answer)
    return (answer=answer, steps=steps, computed=computed)
end"""
        )
    return f"@solve_file {label} begin\n\n" + "\n\n".join(functions) + "\n\nend\n"


def scaffold_scenario(
    scenario_dir: Path,
    *,
    title: str,
    topic: str,
    difficulty: str,
    question_count: int,
    trap_count: int,
) -> None:
    if scenario_dir.exists() and any(scenario_dir.iterdir()):
        raise FileExistsError(f"Refusing to overwrite non-empty directory: {scenario_dir}")
    (scenario_dir / "solves").mkdir(parents=True, exist_ok=True)
    (scenario_dir / "main").mkdir(parents=True, exist_ok=True)

    params = {
        "x": {
            "unit": "m/m",
            "check": "positive",
            "default": 1.0,
            "range": [1.0, 5.0, 1.0],
        }
    }
    config = {
        "title": title,
        "topic": topic,
        "difficulty": difficulty,
        "image_path": None,
        "source_paths": ["sources/replace-with-source.ext"],
        "precision": 2,
        "params": params,
        "questions": [f"Question {index}" for index in range(1, question_count + 1)],
        "scenario_text": "Describe the engineering scenario using {x}.",
        "entity_params": {},
    }
    (scenario_dir / "config.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8"
    )
    (scenario_dir / "solves" / "canonical.jl").write_text(
        _solve_template(question_count), encoding="utf-8"
    )
    for index in range(1, trap_count + 1):
        (scenario_dir / "solves" / f"trap_mistake_{index}.jl").write_text(
            _solve_template(question_count, trap_index=index), encoding="utf-8"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser("check", help="Validate one scenario config")
    check.add_argument("scenario_dir", type=Path)

    init = subparsers.add_parser("init", help="Create a config-driven scenario skeleton")
    init.add_argument("scenario_dir", type=Path)
    init.add_argument("--title", required=True)
    init.add_argument("--topic", required=True, choices=sorted(VALID_TOPIC_SLUGS))
    init.add_argument("--difficulty", default="medium", choices=sorted(VALID_DIFFICULTIES))
    init.add_argument("--questions", type=int, default=1)
    init.add_argument("--traps", type=int)

    args = parser.parse_args()
    if args.command == "check":
        errors = validate_config(args.scenario_dir)
        for error in errors:
            print(f"ERROR: {error}")
        if not errors:
            print("scenario config: PASS")
        return int(bool(errors))

    trap_count = args.traps if args.traps is not None else (3 if args.questions > 1 else 1)
    scaffold_scenario(
        args.scenario_dir,
        title=args.title,
        topic=args.topic,
        difficulty=args.difficulty,
        question_count=args.questions,
        trap_count=trap_count,
    )
    print(args.scenario_dir.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
