#!/usr/bin/env python3
"""
Unified quiz pipeline: config validation -> compat check -> Julia solver -> Supabase upload.

Single entry point for the full quiz-pipeline skill. Combines pre-flight
validation, Julia compatibility checking, solver execution, and database
upload with upsert semantics.

Usage:
    python check_and_upload.py --run-dir <path/to/final_output.json>
    python check_and_upload.py --run-dir scenarios/{slug}/main/final_output.json --dry-run
    python check_and_upload.py --run-dir scenarios/{slug}/main/final_output.json --variant 3
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from scenario_authoring import validate_config

# =============================================================================
# Constants
# =============================================================================

def detect_project_root() -> Path:
    env_root = os.environ.get("PROJECT_ROOT")
    candidates: list[Path] = []
    if env_root:
        candidates.append(Path(env_root).expanduser())

    script_path = Path(__file__).resolve()
    if len(script_path.parents) > 3:
        candidates.append(script_path.parents[3])
    candidates.append(Path.cwd())

    for candidate in candidates:
        try:
            if (candidate / ".claude/skills").exists() and (candidate / "api").exists():
                return candidate
        except Exception:
            continue

    return candidates[-1]


PROJECT_ROOT = detect_project_root()
JULIA_COMPAT_CHECKER = Path(__file__).resolve().parent / "julia_compat_check.jl"
GENERIC_SCENARIO_RUNNER = Path(__file__).resolve().parent / "run_scenario.jl"
JULIA_CHECK_TIMEOUT = int(os.environ.get("QUIZ_JULIA_CHECK_TIMEOUT", "120"))
JULIA_SOLVER_TIMEOUT = int(os.environ.get("QUIZ_JULIA_SOLVER_TIMEOUT", "300"))

VALID_TOPIC_SLUGS = frozenset({
    "mstc_economics", "mstc_mathematics", "mstc_surveying",
    "mstc_transportation", "mstc_construction",
    "hpge_fluid_mechanics", "hpge_hydraulics", "hpge_hydrology", "hpge_geotechnical",
    "psad_structural", "psad_mechanics",
})

VALID_DIFFICULTIES = frozenset({"easy", "medium", "hard"})

TOPIC_NORMALIZATION = {
    # MSTC
    "economics": "mstc_economics",
    "math": "mstc_mathematics", "mathematics": "mstc_mathematics",
    "algebra": "mstc_mathematics", "applied math - algebra": "mstc_mathematics",
    "applied algebra": "mstc_mathematics", "general algebra": "mstc_mathematics",
    "calculus": "mstc_mathematics", "applied calculus": "mstc_mathematics",
    "differential calculus": "mstc_mathematics", "integral calculus": "mstc_mathematics",
    "geometry": "mstc_mathematics", "plane geometry": "mstc_mathematics",
    "solid geometry": "mstc_mathematics", "trigonometry": "mstc_mathematics",
    "trig": "mstc_mathematics", "arithmetic": "mstc_mathematics",
    "basic math": "mstc_mathematics", "general math": "mstc_mathematics",
    "applied math": "mstc_mathematics",
    "surveying": "mstc_surveying",
    "transportation": "mstc_transportation",
    "construction": "mstc_construction",
    # HPGE
    "fluid": "hpge_fluid_mechanics", "fluids": "hpge_fluid_mechanics",
    "fluid-mechanics": "hpge_fluid_mechanics", "fluid mechanics": "hpge_fluid_mechanics",
    "fluid_mechanics": "hpge_fluid_mechanics", "hydrostatic_pressure": "hpge_fluid_mechanics",
    "hydraulics": "hpge_hydraulics",
    "hydrology": "hpge_hydrology",
    "soil-mechanics": "hpge_geotechnical", "soil_mechanics": "hpge_geotechnical",
    "geotechnical": "hpge_geotechnical", "geotechnical engineering": "hpge_geotechnical",
    # PSAD
    "structural": "psad_structural", "structural-mechanics": "psad_structural",
    "stress_analysis": "psad_structural",
    "mechanics": "psad_mechanics",
    # Legacy
    "physics": "psad_mechanics",
    "statistics": "mstc_mathematics", "probability and statistics": "mstc_mathematics",
    "stats": "mstc_mathematics",
    "thermal": "hpge_hydraulics", "chemistry": "hpge_hydraulics",
    "physical chemistry": "hpge_hydraulics",
}

LEGACY_SCENARIO_COLUMNS = frozenset({
    "title", "main_text", "topic", "difficulty", "image_path", "animation_path",
    "source_hash", "pipeline_run_id", "pipeline_run_base_id", "pipeline_run_revision", "topic_id",
    "source_files",
})

LEGACY_QUESTION_COLUMNS = frozenset({
    "scenario_id", "question_text", "steps", "choices", "correct_answer_text",
    "question_type", "pipeline_run_id", "problem_ordinal",
})


# =============================================================================
# Logging
# =============================================================================

def log(msg: str) -> None:
    try:
        print(f"[quiz-pipeline] {msg}", flush=True)
    except UnicodeEncodeError:
        print(f"[quiz-pipeline] {msg.encode('utf-8', errors='replace').decode('utf-8')}", flush=True)


def _timeout_output(exc: subprocess.TimeoutExpired) -> str:
    chunks = []
    for value in (exc.stdout, exc.stderr):
        if isinstance(value, bytes):
            chunks.append(value.decode("utf-8", errors="replace"))
        elif value:
            chunks.append(value)
    return "".join(chunks)


# =============================================================================
# Julia subprocess runners
# =============================================================================

def run_compat_check(scenario_dir: Path, skip: bool = False) -> tuple[bool, str]:
    """Run julia_compat_check.jl on the scenario directory.

    Returns (passed, message). Hard gate -- zero errors required.
    """
    if skip:
        log("WARNING: julia_compat_check skipped (--skip-check)")
        return True, "skipped"

    if not JULIA_COMPAT_CHECKER.exists():
        log(f"ERROR: Julia compat checker not found at {JULIA_COMPAT_CHECKER}")
        return False, "checker_not_found"

    julia_bin = shutil.which("julia")
    if not julia_bin:
        log("ERROR: julia executable not found on PATH")
        return False, "julia_not_found"

    if not scenario_dir.is_dir():
        log(f"ERROR: Scenario directory not found: {scenario_dir}")
        return False, "scenario_dir_not_found"

    log(f"Running julia_compat_check on {scenario_dir} ...")
    try:
        result = subprocess.run(
            [
                julia_bin,
                "--startup-file=no",
                "--history-file=no",
                str(JULIA_COMPAT_CHECKER),
                str(scenario_dir),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=JULIA_CHECK_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        log(f"ERROR: julia_compat_check timed out ({JULIA_CHECK_TIMEOUT}s)")
        for line in _timeout_output(e).splitlines():
            log(f"  [checker] {line}")
        return False, "timeout"
    except Exception as e:
        log(f"ERROR: Failed to run julia_compat_check: {e}")
        return False, "run_error"

    if result.returncode != 0:
        log("ERROR: julia_compat_check FAILED -- blocking upload")
        for line in (result.stdout + result.stderr).splitlines():
            log(f"  [checker] {line}")
        return False, result.stdout.strip()

    for line in result.stdout.splitlines():
        if "PASS" in line or "ERROR" in line or "WARN" in line:
            log(f"  [checker] {line}")

    return True, "pass"


def run_julia_solver(scenario_dir: Path, skip: bool = False, variant: int = 5) -> tuple[bool, str]:
    """Run julia scenario_solver.jl to generate final_output.json + variants."""
    if skip:
        log("WARNING: Julia solver skipped (--skip-solver)")
        return True, "skipped"

    julia_bin = shutil.which("julia")
    if not julia_bin:
        log("ERROR: julia executable not found on PATH")
        return False, "julia_not_found"

    solver_path = scenario_dir / "scenario_solver.jl"
    config_path = scenario_dir / "config.json"
    config_driven = False
    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config_driven = all(
                key in config for key in ("params", "questions", "scenario_text")
            )
        except (OSError, json.JSONDecodeError):
            pass
    if config_driven:
        solver_path = GENERIC_SCENARIO_RUNNER
    elif not solver_path.exists():
        log(f"ERROR: scenario_solver.jl not found at {solver_path}")
        return False, "solver_not_found"

    log(f"Running Julia solver: {solver_path} (variant={variant}) ...")
    julia_project = Path(__file__).resolve().parent.parent.parent.parent / "julia"
    julia_args = [julia_bin, "--startup-file=no", "--history-file=no"]
    if (julia_project / "Project.toml").exists():
        julia_args += [f"--project={julia_project}"]
    else:
        log("WARNING: julia/Project.toml not found; solver is using the global Julia environment")
    julia_args.append(str(solver_path))
    if config_driven:
        julia_args.append(str(scenario_dir))
    if variant > 0:
        julia_args += ["--variant", str(variant)]

    try:
        log(f"Julia solver timeout: {JULIA_SOLVER_TIMEOUT}s (override with QUIZ_JULIA_SOLVER_TIMEOUT)")
        result = subprocess.run(
            julia_args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=JULIA_SOLVER_TIMEOUT,
            cwd=str(scenario_dir),
        )
    except subprocess.TimeoutExpired as e:
        log(f"ERROR: Julia solver timed out ({JULIA_SOLVER_TIMEOUT}s)")
        for line in _timeout_output(e).splitlines():
            log(f"  [solver] {line}")
        return False, "timeout"
    except Exception as e:
        log(f"ERROR: Failed to run Julia solver: {e}")
        return False, "run_error"

    if result.returncode != 0:
        log("ERROR: Julia solver FAILED")
        for line in (result.stdout + result.stderr).splitlines():
            log(f"  [solver] {line}")
        return False, result.stderr.strip() or result.stdout.strip()

    output_path = scenario_dir / "main" / "final_output.json"
    if not output_path.exists():
        log("ERROR: Julia solver completed but final_output.json not found")
        for line in result.stdout.splitlines():
            log(f"  [solver] {line}")
        return False, "no_output"

    log("Julia solver completed successfully")
    for line in result.stdout.splitlines():
        if line.strip():
            log(f"  [solver] {line}")

    return True, "pass"


# =============================================================================
# HTTP helpers
# =============================================================================

def _clean_env_value(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip().strip('"').strip("'")
    return cleaned or None


def load_env_credentials() -> tuple[str | None, str | None]:
    url = _clean_env_value(os.environ.get("SUPABASE_URL"))
    key = _clean_env_value(
        os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        or os.environ.get("SUPABASE_KEY")
    )

    for env_path in [PROJECT_ROOT / ".env", PROJECT_ROOT / "api/.env"]:
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                env_name, env_value = line.split("=", 1)
                env_value = _clean_env_value(env_value)
                if env_name == "SUPABASE_URL" and not url:
                    url = env_value
                elif env_name in {"SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_KEY"} and not key:
                    key = env_value
    return url, key


def rest_get(url: str, headers: dict, params: str = "") -> tuple[int, str, str | None]:
    full_url = url + params
    req = urllib.request.Request(full_url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8"), resp.headers.get("Location")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8"), None
    except Exception as e:
        return 0, str(e), None


def rest_post(url: str, headers: dict, payload: Any) -> tuple[int, str, str | None]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8"), resp.headers.get("Location")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8"), None
    except Exception as e:
        return 0, str(e), None


def rest_patch(url: str, headers: dict, payload: Any) -> tuple[int, str]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="PATCH")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")
    except Exception as e:
        return 0, str(e)


def rest_delete(url: str, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=headers, method="DELETE")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")
    except Exception as e:
        return 0, str(e)


def rest_upload(url: str, headers: dict, file_path: Path) -> tuple[int, str]:
    if not file_path.exists():
        return 404, f"File not found: {file_path}"

    with file_path.open("rb") as f:
        data = f.read()

    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    req.add_header("Content-Type", "application/octet-stream")
    req.add_header("x-upsert", "true")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")
    except Exception as e:
        return 0, str(e)


def fetch_table_columns(
    supabase_url: str, headers: dict, table_name: str, fallback: frozenset[str],
) -> frozenset[str]:
    spec_headers = dict(headers)
    spec_headers["Accept"] = "application/openapi+json"
    status, body, _ = rest_get(f"{supabase_url}/rest/v1/", spec_headers)
    if status != 200 or not body:
        return fallback
    try:
        spec = json.loads(body)
    except json.JSONDecodeError:
        return fallback
    definition = spec.get("definitions", {}).get(table_name, {})
    properties = definition.get("properties", {})
    if not isinstance(properties, dict) or not properties:
        return fallback
    return frozenset(properties.keys())


def filter_payload_fields(payload: dict[str, Any], supported_columns: frozenset[str]) -> dict[str, Any]:
    return {k: v for k, v in payload.items() if k in supported_columns and v is not None}


# =============================================================================
# Normalization
# =============================================================================

def normalize_topic(topic: str) -> str | None:
    if not topic:
        return None
    t = topic.lower().strip()
    if t in TOPIC_NORMALIZATION:
        slug = TOPIC_NORMALIZATION[t]
        return slug if slug in VALID_TOPIC_SLUGS else None
    normalized = t.replace(" ", "_").replace("-", "_")
    if normalized in VALID_TOPIC_SLUGS:
        return normalized
    if normalized in TOPIC_NORMALIZATION:
        slug = TOPIC_NORMALIZATION[normalized]
        return slug if slug in VALID_TOPIC_SLUGS else None
    return None


def normalize_choice_items(question: dict) -> list[dict[str, Any]]:
    raw_choices = question.get("choice_items") or question.get("choices") or []
    normalized = []
    for index, choice in enumerate(raw_choices):
        if isinstance(choice, dict):
            text = str(choice.get("text") or "")
            choice_key = str(choice.get("choice_key") or chr(65 + index))
        else:
            text = str(choice)
            choice_key = chr(65 + index)
        normalized.append({"choice_key": choice_key, "text": text})
    return normalized


def normalize_step(step: dict[str, Any], index: int) -> dict[str, Any]:
    content = step.get("content")
    if content is None:
        content = step.get("formula") or step.get("latex") or step.get("image_url") or ""
    if isinstance(content, list):
        content = "\n".join(str(item) for item in content)
    return {
        "step_key": step.get("step_key") or f"step-{index + 1}",
        "step_number": step.get("step_number") or index + 1,
        "step_title": step.get("step_title") or f"Step {index + 1}",
        "type": step.get("type") or ("equation" if step.get("latex") else "text"),
        "content": str(content),
        "media_url": step.get("media_url") or step.get("image_url"),
    }


def normalize_steps(question: dict) -> list[dict[str, Any]]:
    solution_tabs = question.get("solution_tabs") or []
    if solution_tabs:
        normalized: list[dict[str, Any]] = []
        step_index = 0
        for tab_index, tab in enumerate(solution_tabs):
            if not isinstance(tab, dict):
                continue
            tab_steps = tab.get("steps") or []
            for tab_step_index, step in enumerate(tab_steps):
                if not isinstance(step, dict):
                    continue
                normalized_step = normalize_step(step, step_index)
                if tab_step_index == 0:
                    normalized_step["solution_track_label"] = str(
                        tab.get("label") or ("Solution" if tab_index == 0 else f"Trap {tab_index}")
                    )
                    normalized_step["solution_track_kind"] = "canonical" if tab_index == 0 else "trap"
                    if tab.get("mistake_desc"):
                        normalized_step["solution_track_mistake_desc"] = str(tab["mistake_desc"])
                normalized.append(normalized_step)
                step_index += 1
        if normalized:
            return normalized

    raw_steps = question.get("steps") or []
    if not raw_steps:
        can_steps = question.get("canonical_steps") or []
        deriv_steps = question.get("derivative_steps") or []
        raw_steps = can_steps + deriv_steps
    return [normalize_step(step, index) for index, step in enumerate(raw_steps) if isinstance(step, dict)]


# =============================================================================
# Hashing & validation
# =============================================================================

def compute_source_hash(final_output: dict) -> str:
    scenario = final_output.get("scenario", {})
    core = {
        "title": scenario.get("title", ""),
        "main_text": scenario.get("main_text", ""),
        "topic": scenario.get("topic", ""),
        "questions": [
            {
                "question_text": q.get("question_text", ""),
                "choices": normalize_choice_items(q),
                "correct_answer_text": q.get("correct_answer_text", ""),
            }
            for q in final_output.get("questions", [])
        ],
    }
    normalized = json.dumps(core, sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(normalized.encode()).hexdigest()[:16]


def validate_output(final_output: dict) -> list[str]:
    errors = []
    if "scenario" not in final_output:
        errors.append("Missing 'scenario'")
    if "questions" not in final_output or not final_output["questions"]:
        errors.append("Missing or empty 'questions'")
    for i, q in enumerate(final_output.get("questions", []), start=1):
        choices = normalize_choice_items(q)
        if len(choices) != 4:
            errors.append(f"Question {i}: must have exactly 4 choices")
        if "correct_answer_text" not in q:
            errors.append(f"Question {i}: missing 'correct_answer_text'")
        if not q.get("question_text"):
            errors.append(f"Question {i}: missing question_text")
    return errors


def resolve_local_artifact(run_dir: Path, raw_path: str | None) -> Path | None:
    if not raw_path:
        return None
    candidate = Path(str(raw_path))
    if candidate.is_file():
        return candidate
    for root in [run_dir, PROJECT_ROOT]:
        resolved = (root / candidate).resolve()
        if resolved.is_file():
            return resolved
    return None


# =============================================================================
# Derivative helpers
# =============================================================================

def find_derivative_outputs(main_dir: Path) -> list[Path]:
    return sorted(main_dir.glob("final_output-*.json"))


def is_variant_output(filename: str) -> bool:
    import re
    return bool(re.match(r"final_output-v\d+\.json$", filename))


def variant_revision(filename: str) -> int | None:
    import re
    match = re.match(r"final_output-v(\d+)\.json$", filename)
    if not match:
        return None
    return int(match.group(1)) + 1


# =============================================================================
# Database operations (upsert)
# =============================================================================

def resolve_topic_id(supabase_url: str, headers: dict, topic_slug: str) -> str | None:
    encoded_slug = urllib.parse.quote(topic_slug)
    status, body, _ = rest_get(
        f"{supabase_url}/rest/v1/topics", headers,
        f"?slug=eq.{encoded_slug}&select=id,slug&limit=1"
    )
    if status == 200 and body:
        try:
            results = json.loads(body)
            if results:
                return results[0]["id"]
        except (json.JSONDecodeError, IndexError, KeyError):
            pass
    return None


def find_existing_scenario(supabase_url: str, headers: dict, source_hash: str) -> str | None:
    """Find existing scenario by source_hash. Returns scenario_id or None."""
    encoded_hash = urllib.parse.quote(source_hash)
    status, body, _ = rest_get(
        f"{supabase_url}/rest/v1/scenarios", headers,
        f"?source_hash=eq.{encoded_hash}&select=id&limit=1"
    )
    if status == 200 and body:
        try:
            results = json.loads(body)
            if results:
                return results[0]["id"]
        except (json.JSONDecodeError, IndexError, KeyError):
            pass
    return None


def upsert_scenario(
    supabase_url: str,
    headers: dict,
    scenario: dict,
    topic_id: str | None,
    supported_columns: frozenset[str],
    existing_id: str | None,
) -> tuple[bool, str | None]:
    """Insert or update a scenario. Returns (success, scenario_id)."""
    payload = {
        "title": scenario.get("title", ""),
        "main_text": scenario.get("main_text", ""),
        "topic": scenario.get("topic", ""),
        "difficulty": scenario.get("difficulty", "medium"),
        "image_path": scenario.get("image_path"),
        "animation_path": scenario.get("animation_path"),
        "source_hash": scenario.get("source_hash"),
        "pipeline_run_id": scenario.get("pipeline_run_id"),
        "pipeline_run_base_id": scenario.get("pipeline_run_base_id"),
        "pipeline_run_revision": scenario.get("pipeline_run_revision"),
        "source_files": scenario.get("source_files", []),
    }
    if topic_id:
        payload["topic_id"] = topic_id

    payload = filter_payload_fields(payload, supported_columns)

    if existing_id:
        log(f"Updating existing scenario {existing_id} ...")
        update_headers = dict(headers)
        update_headers["Prefer"] = "return=representation"
        status, body = rest_patch(
            f"{supabase_url}/rest/v1/scenarios?id=eq.{urllib.parse.quote(existing_id)}",
            update_headers, payload
        )
        if status in (200, 204):
            return True, existing_id
        log(f"WARNING: Scenario update returned {status}: {body}")
        return False, None
    else:
        status, body, location = rest_post(
            f"{supabase_url}/rest/v1/scenarios", headers, payload
        )
        if status in (200, 201):
            if body:
                try:
                    result = json.loads(body)
                    if isinstance(result, list) and result:
                        return True, result[0].get("id")
                    elif isinstance(result, dict) and "id" in result:
                        return True, result["id"]
                except (json.JSONDecodeError, KeyError):
                    pass
            if location:
                import re
                m = re.search(r'/scenarios\?id=eq\.([^&]+)', location)
                if m:
                    return True, m.group(1)
            return True, None
        return False, None


def upsert_questions(
    supabase_url: str,
    headers: dict,
    scenario_id: str,
    questions: list,
    supported_columns: frozenset[str],
    pipeline_run_id_fallback: str | None = None,
) -> tuple[bool, int]:
    """Replace all questions for a scenario (delete old, insert new)."""
    if not scenario_id or not questions:
        return False, 0

    del_status, del_body = rest_delete(
        f"{supabase_url}/rest/v1/questions?scenario_id=eq.{urllib.parse.quote(scenario_id)}",
        headers,
    )
    if del_status not in (200, 204):
        log(f"ERROR: Question delete returned {del_status}: {del_body}")
        return False, 0

    rows = []
    for index, q in enumerate(questions):
        choice_items = normalize_choice_items(q)
        problem_ordinal = q.get("problem_ordinal") or q.get("display_order")
        try:
            problem_ordinal = int(problem_ordinal)
        except (TypeError, ValueError):
            problem_ordinal = index + 1
        if problem_ordinal < 1:
            problem_ordinal = index + 1

        row = {
            "scenario_id": scenario_id,
            "question_text": q.get("question_text", ""),
            "steps": normalize_steps(q),
            "choices": [item["text"] for item in choice_items],
            "correct_answer_text": q.get("correct_answer_text", ""),
            "pipeline_run_id": q.get("pipeline_run_id") or pipeline_run_id_fallback,
            "problem_ordinal": problem_ordinal,
        }
        if q.get("question_type") is not None:
            row["question_type"] = q["question_type"]
        if q.get("solution_tabs"):
            row["solution_tabs"] = q["solution_tabs"]
        rows.append(filter_payload_fields(row, supported_columns))

    status, body, _ = rest_post(f"{supabase_url}/rest/v1/questions", headers, rows)
    if status in (200, 201):
        try:
            result = json.loads(body)
            count = len(result) if isinstance(result, list) else 1
            return True, count
        except (json.JSONDecodeError, TypeError):
            return True, len(rows)
    return False, 0


# =============================================================================
# Media upload
# =============================================================================

def upload_media(supabase_url: str, headers: dict, run_dir: Path, final_output: dict) -> None:
    image_path = final_output.get("scenario", {}).get("image_path")
    if image_path:
        img_path = resolve_local_artifact(run_dir, image_path)
        if img_path and img_path.exists():
            storage_url = f"{supabase_url}/storage/v1/object/scenario_images/{img_path.name}"
            status, body = rest_upload(storage_url, headers, img_path)
            if status in (200, 201):
                final_output["scenario"]["image_path"] = f"{supabase_url}/storage/v1/object/public/scenario_images/{img_path.name}"
                log(f"Uploaded image: {img_path.name}")
            else:
                log(f"Image upload failed ({status}): {body}")
                final_output["scenario"]["image_path"] = None
        else:
            log(f"Image artifact not found locally: {image_path}")
            final_output["scenario"]["image_path"] = None

    animation_path_local = (
        final_output.get("animation_output", {}).get("video_path")
        or final_output.get("scenario", {}).get("animation_path")
    )
    if animation_path_local:
        anim_path = resolve_local_artifact(run_dir, animation_path_local)
        if anim_path and anim_path.exists():
            storage_url = f"{supabase_url}/storage/v1/object/animations/{anim_path.name}"
            status, body = rest_upload(storage_url, headers, anim_path)
            if status in (200, 201):
                final_output["scenario"]["animation_path"] = f"{supabase_url}/storage/v1/object/public/animations/{anim_path.name}"
                log(f"Uploaded animation: {anim_path.name}")
            else:
                log(f"Animation upload failed ({status}): {body}")
                final_output["scenario"]["animation_path"] = None
        else:
            log(f"Animation artifact not found locally: {animation_path_local}")
            final_output["scenario"]["animation_path"] = None


# =============================================================================
# Result/checkpoint writers
# =============================================================================

def write_result(run_dir: Path, status: str, scenario_id: str | None,
                 question_count: int | None, animation_path: str | None = None,
                 error: dict | None = None) -> None:
    if scenario_id is None:
        checkpoint_path = run_dir / "checkpoint_supabase.json"
        if checkpoint_path.exists():
            try:
                checkpoint_data = json.loads(checkpoint_path.read_text(encoding="utf-8"))
                scenario_id = checkpoint_data.get("scenario_id")
            except (json.JSONDecodeError, KeyError, TypeError):
                pass

    result = {
        "status": status,
        "scenario_id": scenario_id,
        "question_count": question_count,
        "animation_path": animation_path,
    }
    if error:
        result["error"] = error

    tmp = run_dir / "result.json.tmp"
    tmp.write_text(json.dumps(result, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(run_dir / "result.json"))


def write_checkpoint(run_dir: Path, status: str, error: dict | None = None,
                     scenario_id: str | None = None, question_count: int | None = None) -> None:
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")
    checkpoint: dict[str, Any] = {
        "phase": "supabase",
        "status": status,
        "started_at": now,
        "completed_at": now,
        "artifacts": {},
        "error": None,
    }
    if error:
        checkpoint["error"] = error
    if scenario_id:
        checkpoint["scenario_id"] = scenario_id
    if question_count is not None:
        checkpoint["question_count"] = question_count

    tmp = run_dir / "checkpoint_supabase.json.tmp"
    tmp.write_text(json.dumps(checkpoint, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(run_dir / "checkpoint_supabase.json"))


def write_retry_package(run_dir: Path, final_output: dict, source_hash: str,
                        topic_slug: str, error: dict) -> None:
    pkg_dir = run_dir / "supabase_retry"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    pkg = {
        "status": "retryable",
        "pipeline_run_id": final_output.get("scenario", {}).get("pipeline_run_id", "unknown"),
        "topic_slug": topic_slug,
        "source_hash": source_hash,
        "insert_mode": "rest",
        "failure": error,
        "final_output_preview": {
            "scenario": final_output.get("scenario", {}),
            "questions": final_output.get("questions", []),
        },
    }
    pkg_path = pkg_dir / "retry_package.json"
    tmp = pkg_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pkg, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(pkg_path))
    log(f"Retry package written: {pkg_path}")


# =============================================================================
# Main pipeline
# =============================================================================

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, help="Path to final_output.json (canonical)")
    parser.add_argument("--retry", action="store_true", help="Replay from retry package")
    parser.add_argument("--dry-run", action="store_true", help="Validate only, no Supabase writes")
    parser.add_argument("--skip-check", action="store_true", help="Skip julia_compat_check.jl")
    parser.add_argument("--skip-solver", action="store_true", help="Skip Julia solver (use existing final_output.json)")
    parser.add_argument("--variant", type=int, default=5, help="Number of variant outputs to generate (default: 5)")
    args = parser.parse_args()

    final_output_path = Path(args.run_dir).resolve()
    run_dir = final_output_path.parent
    scenario_dir = run_dir.parent

    # -- Phase 1: Config validation (Python-side pre-flight) --
    if not args.retry:
        log("Phase 1: Validating config.json ...")
        config_errors = validate_config(scenario_dir)
        if config_errors:
            log(f"ERROR: config.json validation failed:")
            for err in config_errors:
                log(f"  {err}")
            write_result(run_dir, "error", None, None, error={
                "type": "config_validation_failed",
                "message": "; ".join(config_errors),
                "phase": "config_validation"
            })
            write_checkpoint(run_dir, "failed", error={
                "type": "config_validation_failed",
                "message": "; ".join(config_errors),
                "phase": "config_validation"
            })
            return 1
        log("config.json validation passed")

    # -- Phase 2: Julia compat check (HARD GATE) --
    if not args.retry:
        log("Phase 2: Running Julia compatibility check ...")
        compat_passed, compat_msg = run_compat_check(scenario_dir, skip=args.skip_check)
        if not compat_passed:
            log("ERROR: julia_compat_check failed -- aborting.")
            write_result(run_dir, "error", None, None, error={
                "type": "compat_check_failed",
                "message": compat_msg,
                "phase": "compat_check"
            })
            write_checkpoint(run_dir, "failed", error={
                "type": "compat_check_failed",
                "message": compat_msg,
                "phase": "compat_check"
            })
            return 1

    # -- Phase 3: Julia solver --
    if not args.retry:
        log("Phase 3: Running Julia solver ...")
        solver_passed, solver_msg = run_julia_solver(scenario_dir, skip=args.skip_solver, variant=args.variant)
        if not solver_passed:
            log("ERROR: Julia solver failed -- aborting.")
            write_result(run_dir, "error", None, None, error={
                "type": "solver_failed",
                "message": solver_msg,
                "phase": "julia_solver"
            })
            write_checkpoint(run_dir, "failed", error={
                "type": "solver_failed",
                "message": solver_msg,
                "phase": "julia_solver"
            })
            return 1

    # -- Phase 4: Load and validate output --
    if args.retry:
        retry_dir = final_output_path.parent.parent
        retry_pkg_path = retry_dir / "supabase_retry" / "retry_package.json"
        if not retry_pkg_path.exists():
            log(f"ERROR: No retry package found at {retry_pkg_path}")
            return 1
        log(f"Retry mode: loading {retry_pkg_path}")
        try:
            retry_pkg = json.loads(retry_pkg_path.read_text(encoding="utf-8"))
        except Exception as e:
            log(f"ERROR: Failed to parse retry package: {e}")
            return 1
        preview = retry_pkg.get("final_output_preview", {})
        final_output = {"scenario": preview.get("scenario", {}),
                        "questions": preview.get("questions", [])}
        log(f"Retry: loaded {len(final_output['questions'])} questions")
        run_dir = final_output_path.parent
    else:
        if not final_output_path.exists():
            log(f"ERROR: final_output.json not found at {final_output_path}")
            run_dir = final_output_path.parent
            write_result(run_dir, "error", None, None, error={
                "type": "file_not_found",
                "message": f"final_output.json not found at {final_output_path}",
                "phase": "supabase_upload"
            })
            write_checkpoint(run_dir, "failed", error={
                "type": "file_not_found",
                "message": f"final_output.json not found at {final_output_path}",
                "phase": "supabase_upload"
            })
            return 1

        try:
            final_output = json.loads(final_output_path.read_text(encoding="utf-8"))
        except Exception as e:
            log(f"ERROR: Failed to parse final_output.json: {e}")
            run_dir = final_output_path.parent
            write_result(run_dir, "error", None, None, error={
                "type": "parse_error",
                "message": str(e),
                "phase": "supabase_upload"
            })
            write_checkpoint(run_dir, "failed", error={
                "type": "parse_error",
                "message": str(e),
                "phase": "supabase_upload"
            })
            return 1

    output_errors = validate_output(final_output)
    if output_errors:
        log(f"ERROR: Output validation failed: {output_errors}")
        write_result(run_dir, "error", None, None, error={
            "type": "validation_error",
            "message": "; ".join(output_errors),
            "phase": "supabase_upload"
        })
        write_checkpoint(run_dir, "failed", error={
            "type": "validation_error",
            "message": "; ".join(output_errors),
            "phase": "supabase_upload"
        })
        return 1

    # -- Phase 5: Supabase upload --
    if args.dry_run:
        log("DRY RUN: Skipping Supabase operations")
        supabase_url, supabase_key = "https://dry-run.supabase.co", "dry-run-key"
    else:
        supabase_url, supabase_key = load_env_credentials()
        if not supabase_url or not supabase_key:
            log("ERROR: Supabase credentials not found")
            write_result(run_dir, "deferred", None, None, error={
                "type": "missing_credentials",
                "message": "SUPABASE_URL or SUPABASE_KEY not found",
                "phase": "supabase_upload"
            })
            write_checkpoint(run_dir, "deferred", error={
                "type": "missing_credentials",
                "message": "SUPABASE_URL or SUPABASE_KEY not found",
                "phase": "supabase_upload"
            })
            return 1

    headers = {
        "apikey": supabase_key,
        "Authorization": f"Bearer {supabase_key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }
    scenario_columns = fetch_table_columns(supabase_url, headers, "scenarios", LEGACY_SCENARIO_COLUMNS)
    question_columns = fetch_table_columns(supabase_url, headers, "questions", LEGACY_QUESTION_COLUMNS)

    # Source hash
    source_hash = final_output.get("scenario", {}).get("source_hash")
    if not source_hash:
        source_hash = compute_source_hash(final_output)
        final_output.setdefault("scenario", {})["source_hash"] = source_hash
    log(f"Source hash: {source_hash}")

    # Topic normalization
    topic_raw = final_output.get("scenario", {}).get("topic", "")
    topic_slug = normalize_topic(topic_raw)
    if not topic_slug:
        valid = ", ".join(sorted(VALID_TOPIC_SLUGS))
        log(f"ERROR: Unrecognized topic '{topic_raw}'. Valid slugs: {valid}")
        write_result(run_dir, "error", None, None, error={
            "type": "invalid_topic",
            "message": f"Unrecognized topic '{topic_raw}'. Must be one of: {valid}",
            "phase": "supabase_upload"
        })
        write_checkpoint(run_dir, "failed", error={
            "type": "invalid_topic",
            "message": f"Unrecognized topic '{topic_raw}'. Must be one of: {valid}",
            "phase": "supabase_upload"
        })
        return 1
    log(f"Topic: {topic_raw} -> {topic_slug}")

    # Resolve topic_id
    if args.dry_run:
        log(f"DRY RUN: Would resolve topic_id for '{topic_slug}'")
        topic_id = None
    else:
        topic_id = resolve_topic_id(supabase_url, headers, topic_slug)
    if not topic_id:
        log(f"WARNING: Topic slug '{topic_slug}' not found in topics table, proceeding without topic_id")
    else:
        log(f"Resolved topic_id: {topic_id}")

    # Find existing scenario (for upsert)
    existing_id: str | None = None
    if not args.dry_run:
        existing_id = find_existing_scenario(supabase_url, headers, source_hash)
        if existing_id:
            log(f"Found existing scenario {existing_id} (source_hash={source_hash}) -- will update")
        else:
            log("No existing scenario found -- will insert new")

    # Upload media
    if args.dry_run:
        log("DRY RUN: Skipping media upload")
    else:
        upload_media(supabase_url, headers, run_dir, final_output)

    # Upsert scenario
    if args.dry_run:
        log(f"DRY RUN: Would {'update' if existing_id else 'insert'} scenario '{final_output.get('scenario', {}).get('title', '')}'")
        log(f"DRY RUN: Would insert {len(final_output.get('questions', []))} questions")
        scenario_id = "dry-run-scenario-id"
        q_count = len(final_output.get("questions", []))
        write_result(run_dir, "dry-run", scenario_id, q_count)
        log(f"DRY RUN SUCCESS: would {'update' if existing_id else 'create'} scenario with {q_count} questions")
        return 0

    log(f"{'Updating' if existing_id else 'Inserting'} scenario ...")
    ok, scenario_id = upsert_scenario(
        supabase_url, headers, final_output.get("scenario", {}),
        topic_id, scenario_columns, existing_id
    )
    if not ok:
        log("ERROR: Scenario upsert failed")
        write_result(run_dir, "error", None, None, error={
            "type": "upsert_error",
            "message": "Scenario upsert failed",
            "phase": "supabase_upload"
        })
        write_checkpoint(run_dir, "failed", error={
            "type": "upsert_error",
            "message": "Scenario upsert failed",
            "phase": "supabase_upload"
        })
        return 1

    log(f"Scenario {'updated' if existing_id else 'inserted'} with id: {scenario_id}")

    # Upsert questions
    log("Replacing questions ...")
    ok, q_count = upsert_questions(
        supabase_url, headers, scenario_id,
        final_output.get("questions", []), question_columns,
        final_output.get("scenario", {}).get("pipeline_run_id"),
    )
    if not ok:
        log("ERROR: Questions upsert failed")
        write_result(run_dir, "partial", scenario_id, 0, error={
            "type": "upsert_error",
            "message": "Questions upsert failed",
            "phase": "supabase_upload"
        })
        write_checkpoint(run_dir, "failed", scenario_id=scenario_id, error={
            "type": "upsert_error",
            "message": "Questions upsert failed",
            "phase": "supabase_upload"
        })
        return 1

    log(f"Inserted {q_count} questions")

    # Handle derivative outputs
    main_dir = final_output_path.parent
    derivative_paths = find_derivative_outputs(main_dir)
    canonical_run_id = final_output.get("scenario", {}).get("pipeline_run_id", "")
    if derivative_paths:
        log(f"Found {len(derivative_paths)} derivative output(s): {[p.name for p in derivative_paths]}")
        for deriv_path in derivative_paths:
            try:
                deriv_data = json.loads(deriv_path.read_text(encoding="utf-8"))
            except Exception as e:
                log(f"WARNING: Failed to parse derivative {deriv_path.name}: {e}")
                continue

            deriv_errors = validate_output(deriv_data)
            if deriv_errors:
                log(f"WARNING: Derivative {deriv_path.name} validation failed, skipping: {deriv_errors}")
                continue

            deriv_source_hash = deriv_data.get("scenario", {}).get("source_hash")
            if not deriv_source_hash:
                deriv_source_hash = compute_source_hash(deriv_data)
                deriv_data.setdefault("scenario", {})["source_hash"] = deriv_source_hash

            deriv_existing_id = find_existing_scenario(supabase_url, headers, deriv_source_hash)
            if deriv_existing_id:
                log(f"Found existing derivative {deriv_path.name} (id={deriv_existing_id}) -- will update")

            deriv_scenario = deriv_data.get("scenario", {})
            is_variant = is_variant_output(deriv_path.name)
            if is_variant and canonical_run_id:
                deriv_scenario["pipeline_run_base_id"] = canonical_run_id
                deriv_scenario["pipeline_run_revision"] = variant_revision(deriv_path.name)

            ok_deriv, deriv_scenario_id = upsert_scenario(
                supabase_url, headers, deriv_scenario,
                topic_id, scenario_columns, deriv_existing_id
            )
            if not ok_deriv:
                log(f"WARNING: Derivative {deriv_path.name} scenario upsert failed")
                continue

            ok_deriv_q, deriv_q_count = upsert_questions(
                supabase_url, headers, deriv_scenario_id,
                deriv_data.get("questions", []), question_columns,
                deriv_scenario.get("pipeline_run_id"),
            )
            if ok_deriv_q:
                mode_label = "variant" if is_variant else "derivative"
                log(f"{mode_label.capitalize()} {deriv_path.name}: scenario_id={deriv_scenario_id}, questions={deriv_q_count}")
            else:
                log(f"WARNING: Derivative {deriv_path.name} questions upsert failed")

    # Success
    anim_path = final_output.get("scenario", {}).get("animation_path")
    write_checkpoint(run_dir, "complete", scenario_id=scenario_id, question_count=q_count)
    write_result(run_dir, "success", scenario_id, q_count, anim_path)
    log(f"SUCCESS: scenario_id={scenario_id}, questions={q_count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
