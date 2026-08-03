#!/usr/bin/env python3
"""Regression tests for julia_compat_check.jl."""

import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parents[1]
CHECKER_PATH = SKILL_DIR / "scripts" / "julia_compat_check.jl"


# =============================================================================
# Compliant fixture templates
# =============================================================================

def _fixture_quiz_blueprint_jl() -> str:
    """Minimal quiz_blueprint.jl with all required types and helpers."""
    return textwrap.dedent("""\
    using Unitful, Latexify, Handcalcs, UnitfulLatexify, JSON, StructuralUnits, Random

    const SIG5_FMT = FancyNumberFormatter(5)
    Latexify.set_default(permode = :frac, fmt = SIG5_FMT)
    set_handcalcs(not_funcs = [:asind, :atand, :acosd, :asinh, :acosh, :atanh,
                                :tand, :sind, :cosd])

    macro smartmath(math_block, kwargs...)
        render_expr = :(@handcalcs $math_block $(kwargs...))
        return esc(render_expr)
    end

    Base.@kwdef struct SolveResult
        answer::Any
        steps::Vector{Dict{String,Any}}
        computed::Dict{Symbol,Any}
    end

    Base.@kwdef struct SolveFileOutput
        label::String
        mistake_desc::Union{String,Nothing}
        questions::Dict{Symbol,SolveResult}
    end

    Base.@kwdef struct ScenarioPlan
        traps_per_question::Int = 3
        precision::Int = 1
        seed::Int = 0
    end

    function normalize(params, spec::Dict)
        result = Dict{String,Any}()
        for (key, entry) in spec
            k = string(key)
            v = params[k]
            unit = entry isa NamedTuple ? entry.unit : entry
            if unit === nothing
                result[k] = v isa Number ? float(v) : v
            elseif v isa Unitful.AbstractQuantity
                result[k] = uconvert(unit, v)
            else
                result[k] = v * unit
            end
        end
        return result
    end

    function validate_inputs(vals, spec)
        for (key, entry) in spec
            entry isa NamedTuple || continue
            kind = get(entry, :check, nothing)
            kind === nothing && continue
            if kind == :positive
                _must_be_positive(vals[key], key)
            elseif kind == :fraction
                _must_be_fraction(vals[key], key)
            end
        end
    end

    _must_be_positive(x, n) = x > zero(x) ? x : throw(DomainError(x, "$n must be positive"))
    function _must_be_fraction(x, n)
        v = float(x)
        0 < v <= 1 ? v : throw(DomainError(v, "$n must be in (0, 1]"))
    end

    _step(title, content; type, step_number) = Dict(
        "step_number" => step_number,
        "type" => type,
        "content" => string(content),
        "step_title" => title,
    )

    _rnd(v, d) = string(round(ustrip(v), digits=d))

    function merge_steps!(target_list, incoming_steps)
        for s in incoming_steps
            get(s, "type", nothing) == "parameters" && continue
            new_step = copy(s)
            new_step["step_number"] = length(target_list) + 1
            push!(target_list, new_step)
        end
        return target_list
    end

    function run_solves(solves, params)
        results = Dict{Symbol, SolveResult}()
        for (qid, fn) in solves
            result = fn(params)
            results[qid] = SolveResult(
                answer = result.answer,
                steps = result.steps,
                computed = result.computed,
            )
        end
        return results
    end

    function _shuffle_digits(s)
        chars = collect(s)
        decimal_idx = findfirst(==('.'), chars)
        digits_only = filter(c -> c != '.' && c != '-', chars)
        isempty(digits_only) && return s
        result = copy(digits_only)
        while join(result) == join(digits_only)
            shuffle!(result)
        end
        if decimal_idx !== nothing
            pos = min(decimal_idx, length(result) + 1)
            insert!(result, pos, '.')
        end
        return join(result)
    end

    function _double_digit(s)
        chars = collect(s)
        candidates = findall(c -> isdigit(c) && c != '0', chars)
        isempty(candidates) && return s
        idx = rand(candidates)
        digit = parse(Int, chars[idx])
        new_digit = min(digit * 2, 9)
        if new_digit != digit
            chars[idx] = string(new_digit)[1]
            return join(chars)
        end
        return s
    end

    function _safe_padding(correct_str)
        parsed = parse(Float64, correct_str)
        return string(round(parsed * 1.5, digits=3))
    end

    function _ensure_four_unique!(vals)
        while length(unique(vals)) < 4
            pad = _safe_padding(vals[1])
            pad in vals || push!(vals, pad)
        end
        return unique(vals)[1:4]
    end

    function _values_not_close(vals)
        parsed = parse.(Float64, vals)
        for i in 1:length(parsed)
            for j in i+1:length(parsed)
                diff = abs(parsed[i] - parsed[j])
                avg = (abs(parsed[i]) + abs(parsed[j])) / 2
                if avg > 0 && diff / avg < 0.05
                    return false
                end
            end
        end
        return true
    end

    function build_choices(correct_answer, trap_answers, precision)
        p = precision
        correct_str = _rnd(correct_answer, p)
        all_vals = String[correct_str]
        for ta in trap_answers
            s = _rnd(ta, p)
            s in all_vals || push!(all_vals, s)
        end
        while length(all_vals) < 4
            candidate = _shuffle_digits(correct_str)
            candidate in all_vals || push!(all_vals, candidate)
            length(all_vals) >= 4 && break
            candidate = _double_digit(correct_str)
            candidate in all_vals || push!(all_vals, candidate)
            length(all_vals) >= 4 && break
            candidate = _safe_padding(correct_str)
            candidate in all_vals || push!(all_vals, candidate)
        end
        all_vals = _ensure_four_unique!(all_vals)
        for _ in 1:10
            _values_not_close(all_vals) && break
            all_vals[4] = _safe_padding(correct_str)
            all_vals = _ensure_four_unique!(all_vals)
        end
        shuffled = shuffle(all_vals)
        return (choices = shuffled, correct_answer_text = correct_str)
    end

    function build_solution_tabs(canonical, selected_traps, qid)
        tabs = Dict{String,Any}[]
        if haskey(canonical.questions, qid)
            push!(tabs, Dict(
                "label" => canonical.label,
                "mistake_desc" => nothing,
                "steps" => canonical.questions[qid].steps,
            ))
        end
        for trap in selected_traps
            if haskey(trap.questions, qid)
                push!(tabs, Dict(
                    "label" => trap.label,
                    "mistake_desc" => trap.mistake_desc,
                    "steps" => trap.questions[qid].steps,
                ))
            end
        end
        return tabs
    end

    function sample_variant_params(base_params, param_ranges, n)
        variants = []
        for _ in 1:n
            v = copy(base_params)
            for (key, (lo, hi)) in param_ranges
                v[key] = lo + (hi - lo) * rand()
            end
            push!(variants, v)
        end
        return variants
    end

    function assemble_quiz(canonical, all_traps, plan, pipeline_run_id, q_texts, scenario_params)
        q_ids = sort(collect(keys(canonical.questions)), by=string)
        seed = plan.seed == 0 ? abs(rand(Int) % 100000 + 1) : plan.seed
        Random.seed!(seed)
        questions = []
        for (i, qid) in enumerate(q_ids)
            available = filter(all_traps) do trap
                haskey(trap.questions, qid) &&
                _rnd(trap.questions[qid].answer, plan.precision) !=
                _rnd(canonical.questions[qid].answer, plan.precision)
            end
            selected = isempty(available) ? SolveFileOutput[] :
                       shuffle(available)[1:min(plan.traps_per_question, length(available))]
            trap_answers = [t.questions[qid].answer for t in selected]
            choices = build_choices(canonical.questions[qid].answer, trap_answers, plan.precision)
            solution_tabs = build_solution_tabs(canonical, selected, qid)
            push!(questions, Dict(
                "question_text" => q_texts[i],
                "choices" => choices.choices,
                "correct_answer_text" => choices.correct_answer_text,
                "question_type" => 0,
                "pipeline_run_id" => pipeline_run_id,
                "steps" => vcat([tab["steps"] for tab in solution_tabs]...),
                "solution_tabs" => solution_tabs,
            ))
        end
        return Dict(
            "scenario" => Dict(
                "title" => get(scenario_params, "title", "Quiz Scenario"),
                "main_text" => get(scenario_params, "main_text", "Scenario text"),
                "topic" => get(scenario_params, "topic", "structural"),
                "difficulty" => get(scenario_params, "difficulty", "medium"),
                "image_path" => nothing,
                "pipeline_run_id" => pipeline_run_id,
                "pipeline_run_base_id" => pipeline_run_id,
                "pipeline_run_revision" => 1,
            ),
            "questions" => questions,
            "animation_output" => Dict(),
        )
    end
    """).strip() + "\n"


def _fixture_canonical_jl() -> str:
    """Minimal valid canonical.jl with bare let-block and positional tuple."""
    return textwrap.dedent("""\
    let
    label = "Solution"
    mistake_desc = nothing

    function solve_1(params)
        x = params["x"]
        steps = []
        @smartmath steps "Given parameters" type="parameters" cols=3 begin
            x ; "Input value" ;
        end
        @smartmath steps "Calculation" begin
            y = x * 2 |> u"kN" ; "Doubled value" ;
        end len=:long
        @smartmath steps "Result" type="result" begin
            y ; "Final answer" ;
        end

        computed = Dict(:y => y)
        return (answer=y, steps=steps, computed=computed)
    end

    solves = Dict(:q1 => solve_1)
    (label, mistake_desc, solves)
    end
    """).strip() + "\n"


def _fixture_trap_jl() -> str:
    """Minimal valid trap file with bare let-block and mistake annotation."""
    return textwrap.dedent("""\
    let
    label = "Forgot to Double"
    mistake_desc = "The student forgot to multiply the input by 2."

    function solve_1(params)
        x = params["x"]
        steps = []
        @smartmath steps "Given parameters" type="parameters" cols=3 begin
            x ; "Input value" ;
        end
        @smartmath steps "Wrong Path (incorrect)" begin
            y_alt = x * 1 |> u"kN" ; "mistake: Forgot to double" ;
        end len=:long
        @smartmath steps "Result" type="result" begin
            y_alt ; "Final answer (incorrect)" ;
        end

        computed = Dict(:y_alt => y_alt)
        return (answer=y_alt, steps=steps, computed=computed)
    end

    solves = Dict(:q1 => solve_1)
    (label, mistake_desc, solves)
    end
    """).strip() + "\n"


def _fixture_scenario_solver_jl() -> str:
    """Minimal valid scenario_solver.jl orchestrator with dynamic trap discovery."""
    return textwrap.dedent("""\
    include(joinpath(@__DIR__, "..", "..", "..", ".claude", "skills", "quiz-pipeline", "references", "quiz_blueprint.jl"))

    const PARAM_SPEC = Dict(
        "x" => (unit = u"kN", check = :positive),
    )

    function scenario_text_from_params(p)
        "Test scenario with $(p["x"]) kN."
    end

    const QUESTION_TEXTS = [
        "Determine the doubled value.",
    ]

    include(joinpath(@__DIR__, "solves", "canonical.jl"))

    solve_dir = joinpath(@__DIR__, "solves")
    trap_files = sort(filter(f -> startswith(f, "trap_") && endswith(f, ".jl"), readdir(solve_dir)))
    ALL_TRAP_OUTPUTS = [include(joinpath(@__DIR__, "solves", f)) for f in trap_files]

    base_params = Dict{String,Any}("x" => 100.0)
    config = JSON.parsefile(joinpath(@__DIR__, "config.json"))

    function run_one_scenario(params, pipeline_run_id)
        plan = ScenarioPlan(traps_per_question=3, precision=1)
        _label_c, _md_c, solves_c = include(joinpath(@__DIR__, "solves", "canonical.jl"))
        n = normalize(params, PARAM_SPEC)
        validate_inputs(n, PARAM_SPEC)
        canonical_out = SolveFileOutput(label=_label_c, mistake_desc=_md_c, questions=run_solves(solves_c, n))
        trap_outputs = [
            SolveFileOutput(label=label, mistake_desc=md, questions=run_solves(s, n))
            for (label, md, s) in ALL_TRAP_OUTPUTS
        ]
        return assemble_quiz(canonical_out, trap_outputs, plan, pipeline_run_id, QUESTION_TEXTS, config)
    end

    plan = ScenarioPlan(traps_per_question=3, precision=1)
    output = run_one_scenario(base_params, "run-test")
    mkpath(joinpath(@__DIR__, "main"))
    open(joinpath(@__DIR__, "main", "final_output.json"), "w") do io
        JSON.print(io, output, 2)
    end
    """).strip() + "\n"


def _fixture_config_json() -> str:
    """Minimal valid config.json with 3-element param_ranges."""
    return textwrap.dedent("""\
    {
        "title": "Test Scenario",
        "topic": "mstc_construction",
        "difficulty": "medium",
        "image_path": "problems/test.png",
        "source_paths": ["sources/source.txt"],
        "param_ranges": {
            "x": [50.0, 150.0, 10.0]
        }
    }
    """).strip() + "\n"


def _fixture_minimal_orchestrator_jl() -> str:
    """Minimal orchestrator — dynamic trap discovery, canonical only (0 trap files on disk)."""
    return textwrap.dedent("""\
    include(joinpath(@__DIR__, "..", "..", "..", ".claude", "skills", "quiz-pipeline", "references", "quiz_blueprint.jl"))

    const PARAM_SPEC = Dict(
        "x" => (unit = u"kN", check = :positive),
    )

    function scenario_text_from_params(p)
        "Test with $(p["x"]) kN."
    end

    const QUESTION_TEXTS = [
        "Determine the doubled value.",
    ]

    include(joinpath(@__DIR__, "solves", "canonical.jl"))

    solve_dir = joinpath(@__DIR__, "solves")
    trap_files = sort(filter(f -> startswith(f, "trap_") && endswith(f, ".jl"), readdir(solve_dir)))
    ALL_TRAP_OUTPUTS = [include(joinpath(@__DIR__, "solves", f)) for f in trap_files]

    base_params = Dict{String,Any}("x" => 100.0)
    config = JSON.parsefile(joinpath(@__DIR__, "config.json"))

    function run_one_scenario(params, pipeline_run_id)
        plan = ScenarioPlan(traps_per_question=3, precision=1)
        _label_c, _md_c, solves_c = include(joinpath(@__DIR__, "solves", "canonical.jl"))
        n = normalize(params, PARAM_SPEC)
        validate_inputs(n, PARAM_SPEC)
        canonical_out = SolveFileOutput(label=_label_c, mistake_desc=_md_c, questions=run_solves(solves_c, n))
        trap_outputs = [
            SolveFileOutput(label=label, mistake_desc=md, questions=run_solves(s, n))
            for (label, md, s) in ALL_TRAP_OUTPUTS
        ]
        return assemble_quiz(canonical_out, trap_outputs, plan, pipeline_run_id, QUESTION_TEXTS, config)
    end

    plan = ScenarioPlan(traps_per_question=3, precision=1)
    output = run_one_scenario(base_params, "run-test")
    mkpath(joinpath(@__DIR__, "main"))
    open(joinpath(@__DIR__, "main", "final_output.json"), "w") do io
        JSON.print(io, output, 2)
    end
    """).strip() + "\n"


def _fixture_thin_orchestrator_jl() -> str:
    """Orchestrator that includes quiz_blueprint.jl from the real path (thin pattern)."""
    return textwrap.dedent("""\
    include(joinpath(@__DIR__, "..", "..", "..", ".claude", "skills", "quiz-pipeline", "references", "quiz_blueprint.jl"))

    const PARAM_SPEC = Dict(
        "x" => (unit = u"kN", check = :positive),
    )

    function scenario_text_from_params(p)
        "Test with $(p["x"]) kN."
    end

    const QUESTION_TEXTS = [
        "Determine the doubled value.",
    ]

    include(joinpath(@__DIR__, "solves", "canonical.jl"))

    solve_dir = joinpath(@__DIR__, "solves")
    trap_files = sort(filter(f -> startswith(f, "trap_") && endswith(f, ".jl"), readdir(solve_dir)))
    ALL_TRAP_OUTPUTS = [include(joinpath(@__DIR__, "solves", f)) for f in trap_files]

    base_params = Dict{String,Any}("x" => 100.0)
    config = JSON.parsefile(joinpath(@__DIR__, "config.json"))

    function run_one_scenario(params, pipeline_run_id)
        plan = ScenarioPlan(traps_per_question=3, precision=1)
        _label_c, _md_c, solves_c = include(joinpath(@__DIR__, "solves", "canonical.jl"))
        n = normalize(params, PARAM_SPEC)
        validate_inputs(n, PARAM_SPEC)
        canonical_out = SolveFileOutput(label=_label_c, mistake_desc=_md_c, questions=run_solves(solves_c, n))
        trap_outputs = [
            SolveFileOutput(label=label, mistake_desc=md, questions=run_solves(s, n))
            for (label, md, s) in ALL_TRAP_OUTPUTS
        ]
        return assemble_quiz(canonical_out, trap_outputs, plan, pipeline_run_id, QUESTION_TEXTS, config)
    end

    plan = ScenarioPlan(traps_per_question=3, precision=1)
    output = run_one_scenario(base_params, "run-test")
    mkpath(joinpath(@__DIR__, "main"))
    open(joinpath(@__DIR__, "main", "final_output.json"), "w") do io
        JSON.print(io, output, 2)
    end
    """).strip() + "\n"


def _fixture_pipeline_orchestrator_jl() -> str:
    """Thin orchestrator using run_scenario_pipeline from blueprint."""
    return textwrap.dedent("""\
    include(joinpath(@__DIR__, "..", "..", "..", ".claude", "skills", "quiz-pipeline", "references", "quiz_blueprint.jl"))

    const PARAM_SPEC = Dict(
        "x" => (unit = u"kN", check = :positive),
    )

    function scenario_text_from_params(p)
        "Test with $(p["x"]) kN."
    end

    const QUESTION_TEXTS = [
        "Determine the doubled value.",
    ]

    base_params = Dict{String,Any}("x" => 100.0)

    run_scenario_pipeline(@__DIR__, PARAM_SPEC, scenario_text_from_params,
                          QUESTION_TEXTS, base_params; precision=2)
    """).strip() + "\n"


# =============================================================================
# Tests
# =============================================================================

@unittest.skipUnless(shutil.which("julia"), "julia executable is required")
class JuliaCompatCheckTests(unittest.TestCase):
    def _run_checker(self, script_text: str, filename: str = "test.jl") -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / filename
            target.write_text(script_text, encoding="utf-8")
            return subprocess.run(
                ["julia", str(CHECKER_PATH), str(target)],
                capture_output=True,
                text=True,
            )

    def _run_dir_checker(self, files: dict) -> subprocess.CompletedProcess:
        """files is {relative_path: content} dict. Creates temp dir, runs checker."""
        with tempfile.TemporaryDirectory() as td:
            for relpath, content in files.items():
                target = Path(td) / relpath
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            return subprocess.run(
                ["julia", str(CHECKER_PATH), str(td)],
                capture_output=True,
                text=True,
            )

    # ── PASS tests ────────────────────────────────────────────────────────

    def test_canonical_passes(self):
        result = self._run_checker(_fixture_canonical_jl(), "canonical.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("julia_compat_check: PASS", result.stdout)

    def test_trap_file_passes(self):
        result = self._run_checker(_fixture_trap_jl(), "trap_forgot_half.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("julia_compat_check: PASS", result.stdout)

    def test_orchestrator_passes(self):
        result = self._run_checker(_fixture_scenario_solver_jl(), "scenario_solver.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("julia_compat_check: PASS", result.stdout)

    def test_full_directory_passes(self):
        files = {
            "config.json": _fixture_config_json(),
            "sources/source.txt": "Original source problem statement.\n",
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_forgot_half.jl": _fixture_trap_jl(),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
            "main/.gitkeep": "",
        }
        result = self._run_dir_checker(files)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("julia_compat_check: PASS", result.stdout)

    def test_thin_orchestrator_with_blueprint_passes(self):
        """Thin orchestrator that includes quiz_blueprint.jl should pass."""
        with tempfile.TemporaryDirectory() as td:
            bp_dir = Path(td) / ".claude" / "skills" / "quiz-pipeline" / "references"
            bp_dir.mkdir(parents=True, exist_ok=True)
            (bp_dir / "quiz_blueprint.jl").write_text(_fixture_quiz_blueprint_jl(), encoding="utf-8")

            cfg_dir = Path(td)
            (cfg_dir / "config.json").write_text(_fixture_config_json(), encoding="utf-8")
            sources_dir = Path(td) / "sources"
            sources_dir.mkdir(parents=True, exist_ok=True)
            (sources_dir / "source.txt").write_text("Original source problem statement.\n", encoding="utf-8")

            solves_dir = Path(td) / "solves"
            solves_dir.mkdir(parents=True, exist_ok=True)
            (solves_dir / "canonical.jl").write_text(_fixture_canonical_jl(), encoding="utf-8")

            main_dir = Path(td) / "main"
            main_dir.mkdir(parents=True, exist_ok=True)

            target = Path(td) / "scenario_solver.jl"
            target.write_text(_fixture_thin_orchestrator_jl(), encoding="utf-8")
            result = subprocess.run(
                ["julia", str(CHECKER_PATH), str(target)],
                capture_output=True, encoding="utf-8", errors="replace",
            )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("julia_compat_check: PASS", result.stdout)

    def test_quiz_blueprint_passes_standalone(self):
        """quiz_blueprint.jl itself should pass all checks."""
        result = self._run_checker(_fixture_quiz_blueprint_jl(), "quiz_blueprint.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("julia_compat_check: PASS", result.stdout)

    def test_full_directory_with_blueprint_passes(self):
        """Full directory with thin orchestrator pattern should pass."""
        with tempfile.TemporaryDirectory() as td:
            bp_dir = Path(td) / ".claude" / "skills" / "quiz-pipeline" / "references"
            bp_dir.mkdir(parents=True, exist_ok=True)
            (bp_dir / "quiz_blueprint.jl").write_text(_fixture_quiz_blueprint_jl(), encoding="utf-8")
            (Path(td) / "config.json").write_text(_fixture_config_json(), encoding="utf-8")
            sources_dir = Path(td) / "sources"
            sources_dir.mkdir(parents=True, exist_ok=True)
            (sources_dir / "source.txt").write_text("Original source problem statement.\n", encoding="utf-8")
            solves_dir = Path(td) / "solves"
            solves_dir.mkdir(parents=True, exist_ok=True)
            (solves_dir / "canonical.jl").write_text(_fixture_canonical_jl(), encoding="utf-8")
            (solves_dir / "trap_forgot_half.jl").write_text(_fixture_trap_jl(), encoding="utf-8")
            main_dir = Path(td) / "main"
            main_dir.mkdir(parents=True, exist_ok=True)
            (Path(td) / "scenario_solver.jl").write_text(_fixture_scenario_solver_jl(), encoding="utf-8")
            result = subprocess.run(
                ["julia", str(CHECKER_PATH), str(td)],
                capture_output=True, encoding="utf-8", errors="replace",
            )
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("julia_compat_check: PASS", result.stdout)

    # ── FAIL: structure checks ────────────────────────────────────────────

    def test_rejects_missing_source_file(self):
        files = {
            "config.json": _fixture_config_json(),
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_forgot_half.jl": _fixture_trap_jl(),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing shared sources/ directory", result.stdout)

    def test_rejects_missing_canonical_jl(self):
        files = {
            "config.json": _fixture_config_json(),
            "solves/trap_forgot_half.jl": _fixture_trap_jl(),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing solves/canonical.jl", result.stdout)

    def test_rejects_missing_scenario_solver(self):
        files = {
            "config.json": _fixture_config_json(),
            "solves/canonical.jl": _fixture_canonical_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing required file: scenario_solver.jl", result.stdout)

    def test_rejects_no_solve_files(self):
        files = {
            "config.json": _fixture_config_json(),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No solve files found", result.stdout)

    # ── FAIL: @smartmath violations ───────────────────────────────────────

    def test_rejects_arithmetic_missing_unit_pipe(self):
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            answer = x * 2
            return (answer=answer, steps=[], computed=Dict())
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("solve_1", result.stdout)  # error references the bad function

    def test_rejects_floating_fractional_exponent(self):
        text = _fixture_canonical_jl().replace(
            'y = x * 2 |> u"kN"',
            'y = x^(2/3) |> u"kN"',
        )
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Floating fractional exponent", result.stdout)

    # ── FAIL: handcalcs / LaTeX violations ────────────────────────────────

    def test_rejects_handcalcs_direct_call(self):
        text = _fixture_canonical_jl() + "\n@handcalcs begin\n    x = 1\nend\n"
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Do not call @handcalcs directly", result.stdout)

    def test_rejects_handcrafted_latex(self):
        text = _fixture_canonical_jl() + '\n_latex = "\\\\frac{1}{2}"\n'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Handcrafted LaTeX banned", result.stdout)

    def test_rejects_latex_blocks_field(self):
        text = _fixture_canonical_jl() + '\nreturn Dict("latex_blocks" => [])\n'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No latex_blocks output field", result.stdout)

    # ── FAIL: unit violations ─────────────────────────────────────────────

    def test_rejects_u_percent(self):
        text = _fixture_canonical_jl() + '\nx = 1u"%"'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('u"%"', result.stdout)

    def test_rejects_u_min(self):
        text = _fixture_canonical_jl() + '\nx = 1u"min"'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('u"minute"', result.stdout)

    def test_rejects_bare_ustrip(self):
        text = _fixture_canonical_jl() + "\nval = ustrip(x)\n"
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Bare ustrip", result.stdout)

    # ── FAIL: naming violations ───────────────────────────────────────────

    def test_rejects_transliterated_greek(self):
        text = _fixture_canonical_jl().replace(
            'y = x * 2 |> u"kN" ; "Doubled value" ;',
            'sigma = x * 2 |> u"kN" ; "Doubled value" ;'
        )
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Transliterated Greek stem", result.stdout)

    def test_rejects_val_suffix_variable(self):
        text = _fixture_canonical_jl() + "\nforce_val = 1.0\n"
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("_val suffix banned", result.stdout)

    def test_rejects_double_underscore_variable(self):
        text = _fixture_canonical_jl() + "\nforce__total = 1.0\n"
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Double underscore", result.stdout)

    def test_rejects_num_scalar_intermediate(self):
        text = _fixture_canonical_jl() + "\nforce_num = 1.0\n"
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("*_num scalar intermediates", result.stdout)

    def test_rejects_step_title_numbering_wrapper(self):
        text = _fixture_canonical_jl() + '\nhs = Dict("step_title" => "Q1 Given Values", "type" => "text", "content" => "")\n'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("numbering wrapper", result.stdout)

    # ── FAIL: include() violations ────────────────────────────────────────

    def test_rejects_include_without_dir(self):
        text = _fixture_scenario_solver_jl().replace(
            'include(joinpath(@__DIR__, "solves", "canonical.jl"))',
            'include("solves/canonical.jl")'
        )
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("include() must use @__DIR__", result.stdout)

    # ── FAIL: curly brace literal ─────────────────────────────────────────

    def test_rejects_curly_brace_literals(self):
        text = _fixture_canonical_jl() + "\nd = {:a => 1}\n"
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("{} literal Dict construction not allowed", result.stdout)

    # ── FAIL: must_be ternary form ────────────────────────────────────────

    def test_rejects_must_be_with_or_throw(self):
        text = _fixture_quiz_blueprint_jl().replace(
            '_must_be_positive(x, n) = x > zero(x) ? x : throw(DomainError(x, "$n must be positive"))',
            '_must_be_positive(x, n) = x > zero(x) || throw(DomainError(x, "$n must be positive"))'
        )
        result = self._run_checker(text, "quiz_blueprint.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("_must_be_* must use ternary", result.stdout)

    # ── FAIL: orchestrator contract ───────────────────────────────────────

    def test_rejects_orchestrator_missing_blueprint_include(self):
        text = _fixture_scenario_solver_jl().replace(
            'include(joinpath(@__DIR__, "..", "..", "..", ".claude", "skills", "quiz-pipeline", "references", "quiz_blueprint.jl"))',
            '# quiz_blueprint not included'
        )
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must include quiz_blueprint.jl", result.stdout)

    def test_rejects_orchestrator_missing_assemble_quiz(self):
        text = _fixture_scenario_solver_jl().replace(
            "assemble_quiz",
            "do_not_assemble"
        )
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must call assemble_quiz()", result.stdout)

    def test_rejects_orchestrator_missing_param_spec(self):
        text = _fixture_scenario_solver_jl().replace(
            "const PARAM_SPEC",
            "# const PARAM_SPEC"
        )
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must define const PARAM_SPEC", result.stdout)

    def test_rejects_orchestrator_missing_validate_inputs(self):
        text = _fixture_scenario_solver_jl().replace(
            "validate_inputs(n, PARAM_SPEC)",
            "# validate_inputs removed"
        )
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must call validate_inputs", result.stdout)

    # ── FAIL: platform hygiene ────────────────────────────────────────────

    def test_rejects_unit_suffixed_variable(self):
        text = _fixture_canonical_jl().replace(
            'y = x * 2 |> u"kN" ; "Doubled value" ;',
            'y_kN = x * 2 |> u"kN" ; "Doubled value" ;'
        )
        # Also rename the variable in the steps to avoid additional unrelated errors
        text = text.replace('Dict(:y => y)', 'Dict(:y_kN => y_kN)')
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unit-suffixed variable", result.stdout)

    # ── FAIL: trap count ───────────────────────────────────────────────────

    def test_rejects_insufficient_traps_multi_subproblem(self):
        """2+ subproblems require minimum 3 trap files."""
        # Canonical with 2 subproblems
        two_q_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y=>y)
            return (answer=y, steps=steps, computed=computed)
        end

        function solve_2(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                z = x * 3 |> u"kN" ; "tripled" ;
            end
            @smartmath steps "Result" type="result" begin
                z ; "Final answer" ;
            end
            computed = Dict(:z=>z)
            return (answer=z, steps=steps, computed=computed)
        end

        solves=Dict(:q1=>solve_1, :q2=>solve_2)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        files = {
            "config.json": _fixture_config_json(),
            "solves/canonical.jl": two_q_canonical,
            "solves/trap_a.jl": two_q_canonical.replace(
                'label = "Solution"',
                'label = "Trap A"\nmistake_desc = "Made mistake A"'
            ).replace('"Calc"', '"Calc (incorrect)"'),
            "solves/trap_b.jl": two_q_canonical.replace(
                'label = "Solution"',
                'label = "Trap B"\nmistake_desc = "Made mistake B"'
            ).replace('"Calc"', '"Calc (incorrect)"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Must have at least 3 trap files", result.stdout)

    def test_warns_1_2_traps_single_subproblem(self):
        """Single subproblem with 1-2 traps: WARN but PASS (exit 0)."""
        trap1 = _fixture_trap_jl().replace(
            'label = "Forgot to Double"',
            'label = "Trap 1"'
        )
        files = {
            "config.json": _fixture_config_json(),
            "sources/source.txt": "Original source problem statement.\n",
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_1.jl": trap1,
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("trap file(s)", result.stdout)

    def test_rejects_0_traps_single_subproblem(self):
        """Single subproblem with 0 traps: ERROR."""
        files = {
            "config.json": _fixture_config_json(),
            "solves/canonical.jl": _fixture_canonical_jl(),
            "scenario_solver.jl": _fixture_minimal_orchestrator_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Must have at least 1 trap file", result.stdout)

    # ── FAIL: trap completeness ────────────────────────────────────────────

    def test_rejects_trap_missing_solve_functions(self):
        """Trap file must define same solve_N set as canonical."""
        two_q_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y=>y)
            return (answer=y, steps=steps, computed=computed)
        end

        function solve_2(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                z = x * 3 |> u"kN" ; "tripled" ;
            end
            @smartmath steps "Result" type="result" begin
                z ; "Final answer" ;
            end
            computed = Dict(:z=>z)
            return (answer=z, steps=steps, computed=computed)
        end

        solves=Dict(:q1=>solve_1, :q2=>solve_2)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        # Trap only defines solve_1, missing solve_2
        trap_incomplete = textwrap.dedent("""\
        let
        label = "Partial Trap"
        mistake_desc = "Only changed solve_1."

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Wrong Calc (incorrect)" begin
                y_bad = x * 1.5 |> u"kN" ; "mistake: only 1.5x" ;
            end
            @smartmath steps "Result" type="result" begin
                y_bad ; "Final answer (incorrect)" ;
            end
            computed = Dict(:y_bad=>y_bad)
            return (answer=y_bad, steps=steps, computed=computed)
        end

        solves=Dict(:q1=>solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        files = {
            "config.json": _fixture_config_json(),
            "solves/canonical.jl": two_q_canonical,
            "solves/trap_incomplete.jl": trap_incomplete,
            "solves/trap_a.jl": two_q_canonical.replace(
                'label = "Solution"',
                'label = "Trap A"\nmistake_desc = "Made mistake A"'
            ).replace('"Calc"', '"Calc (incorrect)"'),
            "solves/trap_b.jl": two_q_canonical.replace(
                'label = "Solution"',
                'label = "Trap B"\nmistake_desc = "Made mistake B"'
            ).replace('"Calc"', '"Calc (incorrect)"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Trap file missing solve functions", result.stdout)

    # ── FAIL: arithmetic outside @smartmath ─────────────────────────────────

    def test_rejects_arithmetic_outside_smartmath(self):
        """Arithmetic outside @smartmath blocks must be flagged."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            answer = x * 2 |> u"kN"

            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => answer)

            return (answer = answer, steps = steps, computed = computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Arithmetic outside @smartmath", result.stdout)

    # ── FAIL: hardcoded trap includes ──────────────────────────────────────

    # ── FAIL: new blueprint rules ──────────────────────────────────────────

    def test_rejects_solve_missing_params_block(self):
        """Every solve_N must have a @smartmath 'Given parameters' block."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y=>y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves=Dict(:q1=>solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing @smartmath", result.stdout)

    def test_rejects_solve_file_with_named_output(self):
        """Solve files must use positional tuple, not NamedTuple."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y=>y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves=Dict(:q1=>solve_1)
        (label = label, mistake_desc = mistake_desc, solves = solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("positional tuple", result.stdout)

    def test_rejects_solve_file_with_assigned_let(self):
        """Solve files must use bare let-block, no variable assignment."""
        bad_canonical = textwrap.dedent("""\
        FOO = let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y=>y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves=Dict(:q1=>solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("bare let-block", result.stdout)

    def test_rejects_orchestrator_missing_text_from_params(self):
        """Orchestrator must define scenario_text_from_params."""
        text = _fixture_scenario_solver_jl().replace(
            "scenario_text_from_params",
            "not_this_function"
        )
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must define scenario_text_from_params", result.stdout)

    def test_rejects_orchestrator_has_using_import(self):
        """Orchestrator must not have using imports."""
        text = "using Unitful\n" + _fixture_scenario_solver_jl()
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must not have `using` imports", result.stdout)

    def test_rejects_orchestrator_has_interactive_guard(self):
        """Orchestrator must not use !isinteractive() guard."""
        text = _fixture_thin_orchestrator_jl() + "\nif !isinteractive()\n    nothing\nend\n"
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must not use !isinteractive()", result.stdout)

    def test_rejects_orchestrator_missing_question_texts_const(self):
        """Orchestrator must use const QUESTION_TEXTS vector."""
        text = _fixture_scenario_solver_jl().replace(
            "const QUESTION_TEXTS",
            "const NOT_QUESTION_TEXTS"
        )
        result = self._run_checker(text, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("const QUESTION_TEXTS", result.stdout)

    def test_warns_config_param_ranges_not_3_element(self):
        """config.json param_ranges must be 3-element arrays."""
        files = {
            "config.json": '{"title":"T","topic":"x","difficulty":"medium","param_ranges":{"x":[50.0,150.0]}}',
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap B"').replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap C"').replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be 3-element", result.stdout)

    def test_rejects_hardcoded_trap_includes(self):
        """Orchestrator must auto-discover traps, not hardcode includes."""
        hardcoded = textwrap.dedent("""\
        include(joinpath(@__DIR__, "..", "..", "..", ".claude", "skills", "quiz-pipeline", "references", "quiz_blueprint.jl"))
        const PARAM_SPEC = Dict("x" => (unit = u"kN", check = :positive))
        function scenario_text_from_params(p)
            "Test."
        end
        const QUESTION_TEXTS = ["Determine the doubled value."]
        include(joinpath(@__DIR__, "solves", "canonical.jl"))
        include(joinpath(@__DIR__, "solves", "trap_mistake1.jl"))
        include(joinpath(@__DIR__, "solves", "trap_mistake2.jl"))
        ALL_TRAP_OUTPUTS = [TRAP_MISTAKE1_OUTPUT, TRAP_MISTAKE2_OUTPUT]
        config = Dict("title"=>"T", "topic"=>"x", "difficulty"=>"medium")
        function run_one_scenario(params, pipeline_run_id)
            plan = ScenarioPlan(traps_per_question = 3, precision = 1)
            _label_c, _md_c, solves_c = include(joinpath(@__DIR__, "solves", "canonical.jl"))
            n = normalize(params, PARAM_SPEC)
            validate_inputs(n, PARAM_SPEC)
            canonical_out = SolveFileOutput(label = _label_c, mistake_desc = _md_c,
                questions = run_solves(solves_c, n))
            return assemble_quiz(canonical_out, ALL_TRAP_OUTPUTS, plan, pipeline_run_id,
                                 QUESTION_TEXTS, config)
        end
        params = Dict("x" => 100.0)
        output = run_one_scenario(params, "run-test")
        mkpath(joinpath(@__DIR__, "main"))
        open(joinpath(@__DIR__, "main", "final_output.json"), "w") do io
            JSON.print(io, output)
        end
        """).strip() + "\n"
        result = self._run_checker(hardcoded, "scenario_solver.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("auto-discover trap files via readdir/filter", result.stdout)

    # ── FAIL: new forbidden units ─────────────────────────────────────────

    def test_rejects_u_lbm(self):
        text = _fixture_canonical_jl() + '\nx = 1u"lbm"'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('u"lb"', result.stdout)

    def test_rejects_u_dollar(self):
        text = _fixture_canonical_jl() + '\nx = 1u"dollar"'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("currency", result.stdout)

    def test_rejects_u_tiles(self):
        text = _fixture_canonical_jl() + '\nx = 1u"tiles"'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('u"m/m"', result.stdout)

    def test_rejects_u_LH(self):
        text = _fixture_canonical_jl() + '\nx = 1u"LH"'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('u"hr"', result.stdout)

    def test_rejects_u_1(self):
        text = _fixture_canonical_jl() + '\nx = 1u"1"'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('u"m/m"', result.stdout)

    def test_rejects_u_NoUnits(self):
        text = _fixture_canonical_jl() + '\nx = 1u"NoUnits"'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('u"m/m"', result.stdout)

    # ── FAIL: round(Int, ...) ban ─────────────────────────────────────────

    def test_rejects_round_int(self):
        text = _fixture_canonical_jl() + '\nx = round(Int, 17.5)\n'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("round(Int", result.stdout)

    def test_rejects_round_int_with_spaces(self):
        text = _fixture_canonical_jl() + '\nx = round( Int , 17.5)\n'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("round(Int", result.stdout)

    # ── FAIL: bare $ in strings ──────────────────────────────────────────

    def test_rejects_bare_dollar_in_string(self):
        text = _fixture_canonical_jl() + '\ns = "cost is $30/hr"\n'
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Bare `$`", result.stdout)

    # ── PASS: escaped $ in strings ───────────────────────────────────────

    def test_allows_escaped_dollar_in_string(self):
        text = _fixture_canonical_jl() + '\ns = "cost is \\$30/hr"\n'
        result = self._run_checker(text, "canonical.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    def test_allows_dollar_interpolation_in_string(self):
        text = _fixture_canonical_jl() + '\ns = "cost is \\$(p[\\"x\\"])"\n'
        result = self._run_checker(text, "canonical.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    # ── PASS: quote-aware parsing (Issue 2) ──────────────────────────────

    def test_allows_for_keyword_in_string_literal(self):
        """English 'for' in scenario_text should not trigger false positive."""
        orchestrator = _fixture_scenario_solver_jl().replace(
            '"Test scenario with $(p["x"]) kN."',
            '"A room with openings for doors and windows."'
        )
        result = self._run_checker(orchestrator, "scenario_solver.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    def test_allows_if_keyword_in_string_literal(self):
        """English 'if' in scenario_text should not trigger false positive."""
        orchestrator = _fixture_scenario_solver_jl().replace(
            '"Test scenario with $(p["x"]) kN."',
            '"Determine the cost if the rate changes."'
        )
        result = self._run_checker(orchestrator, "scenario_solver.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    # ── Greek stem suggestion ─────────────────────────────────────────────

    def test_greek_stem_suggests_unicode(self):
        """Greek stem error should suggest the Unicode replacement."""
        text = _fixture_canonical_jl().replace(
            'y = x * 2 |> u"kN" ; "Doubled value" ;',
            'lambda_w = x * 2 |> u"kN" ; "Doubled value" ;'
        )
        text = text.replace('Dict(:y => y)', 'Dict(:lambda_w => lambda_w)')
        result = self._run_checker(text, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        # On Windows, Julia may output UTF-8 bytes for Greek chars
        output = result.stdout
        self.assertTrue("λ" in output or "\\xce\\xbb" in output or "lambda" in output,
                        f"Expected Greek suggestion in output: {output}")
        self.assertIn("lambda", result.stdout)

    def test_greek_fix_updates_references_but_preserves_strings_and_comments(self):
        """--fix must rename every code reference without changing quoted keys or comments."""
        text = _fixture_canonical_jl().replace(
            'x = params["x"]',
            'sigma_allow = params["sigma_allow"]  # sigma_allow remains in this comment',
        ).replace(
            'x ; "Input value" ;',
            'sigma_allow ; "sigma_allow remains in this label" ;',
        ).replace(
            'y = x * 2 |> u"kN" ; "Doubled value" ;',
            'delta_L = sigma_allow * 2 |> u"kN" ; "Doubled value" ;',
        ).replace(
            'y ; "Final answer" ;',
            'delta_L ; "Final answer" ;',
        ).replace(
            'Dict(:y => y)',
            'Dict(:delta_L => delta_L)',
        ).replace(
            'return (answer=y, steps=steps, computed=computed)',
            'return (answer=delta_L, steps=steps, computed=computed)',
        )

        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "canonical.jl"
            target.write_text(text, encoding="utf-8")
            result = subprocess.run(
                ["julia", str(CHECKER_PATH), "--fix", str(target)],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
            )
            fixed = target.read_text(encoding="utf-8")

        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertNotIn("soft scope is ambiguous", result.stderr)
        self.assertIn('σ_allow = params["sigma_allow"]', fixed)
        self.assertIn('σ_allow ; "sigma_allow remains in this label" ;', fixed)
        self.assertIn('Δ_L = σ_allow * 2', fixed)
        self.assertIn('Dict(:Δ_L => Δ_L)', fixed)
        self.assertIn('return (answer=Δ_L, steps=steps, computed=computed)', fixed)
        self.assertIn("# sigma_allow remains in this comment", fixed)
        self.assertNotIn("delta_L", fixed)

    # ── Real-file audit tests ────────────────────────────────────────────────

    def test_real_quiz_blueprint_passes(self):
        """The actual references/quiz_blueprint.jl must pass the compat check."""
        bp_path = SKILL_DIR / "references" / "quiz_blueprint.jl"
        self.assertTrue(bp_path.exists(), f"Missing quiz_blueprint.jl at {bp_path}")
        result = subprocess.run(
            ["julia", str(CHECKER_PATH), str(bp_path)],
            capture_output=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(result.returncode, 0,
            msg=f"quiz_blueprint.jl FAILED compat check:\n{result.stdout}\n{result.stderr}")

    # ── FAIL: dict-access inside @smartmath ────────────────────────────────

    def test_rejects_dict_access_in_smartmath(self):
        """Dict-access syntax (n["key"]) inside @smartmath renders as code, not handwritten math."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                h0 = params["h0"] |> u"ft" ; "height" ;
            end
            @smartmath steps "Calc" begin
                y = h0 * 2 |> u"kN" ; "doubled" ;
            end len=:long
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Dict-access syntax in @smartmath", result.stdout)

    def test_rejects_dict_access_in_smartmath_bracket_notation(self):
        """Dict-access with n[\"key\"] syntax inside @smartmath is rejected."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(n)
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                h0 = n["h0"] |> u"ft" ; "Initial drop height" ;
                r = n["ratio"] |> u"m/m" ; "ratio" ;
            end cols=3
            @smartmath steps "Calc" begin
                y = h0 * r |> u"ft" ; "result" ;
            end len=:long
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Dict-access syntax in @smartmath", result.stdout)

    def test_rejects_dict_access_in_smartmath_bare_identifier_key(self):
        """Dict-access with n[bare_identifier] syntax (no string key) inside @smartmath is rejected."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(n)
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                TC = n[truck_cap] |> u"yd^3" ; "Truck cap" ;
                BC = n[bucket_cap] |> u"yd^3" ; "Bucket cap" ;
            end
            @smartmath steps "Calc" begin
                y = TC * BC |> u"yd^3" ; "result" ;
            end len=:long
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Dict-access syntax in @smartmath", result.stdout)

    # ── PASS: extracted params + givens without len=:long ──────────────────

    def test_allows_givens_with_unit_pipe_no_len_long(self):
        """Givens-only blocks with |> u\"...\" but no real arithmetic should pass without len=:long."""
        good_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            h0 = params["h0"]
            r = params["ratio"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                h0 |> u"ft" ; "Initial height" ;
                r |> u"m/m" ; "ratio" ;
            end cols=3
            @smartmath steps "Calc" begin
                y = h0 * r |> u"ft" ; "result" ;
            end len=:long
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(good_canonical, "canonical.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    def test_allows_equation_block_without_len_long(self):
        """Equation blocks without len=:long pass — @smartmath macro auto-injects it."""
        good_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 + x |> u"kN" ; "doubled plus original" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(good_canonical, "canonical.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    # ── FAIL: assignment syntax in @smartmath parameters ─────────────────

    def test_rejects_assignment_in_smartmath_parameters(self):
        """Assignment syntax (var = expr) in @smartmath parameters renders as code, not handwritten math."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            gwc = params["GW_cars"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                GW_cars = gwc |> u"m/m" ; "Cars on bridge" ;
            end
            @smartmath steps "Calc" begin
                total = GW_cars * 2 |> u"m/m" ; "doubled" ;
            end len=:long
            @smartmath steps "Result" type="result" begin
                total ; "Final answer" ;
            end
            computed = Dict(:total => total)
            return (answer=total, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Assignment syntax in @smartmath", result.stdout)

    # ── PASS: bare variable in @smartmath parameters ─────────────────────

    def test_allows_bare_variable_in_smartmath_parameters(self):
        """Bare variable reference (var ; "desc" ;) in @smartmath parameters is the correct pattern."""
        good_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            gwc = params["GW_cars"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" cols=3 begin
                gwc ; "Cars on bridge" ;
            end
            @smartmath steps "Calc" begin
                total = gwc * 2 |> u"m/m" ; "doubled" ;
            end len=:long
            @smartmath steps "Result" type="result" begin
                total ; "Final answer" ;
            end
            computed = Dict(:total => total)
            return (answer=total, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(good_canonical, "canonical.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    # ── FAIL: len=:long on result block ─────────────────────────────────

    def test_allows_len_long_on_result_block(self):
        """Result blocks may use len=:long — the @smartmath macro auto-injects it, explicit is fine."""
        good_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" cols=3 begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end len=:long
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end len=:long
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(good_canonical, "canonical.jl")
        self.assertEqual(result.returncode, 0, f"Expected pass but got: {result.stdout}")

    # ── FAIL: missing result @smartmath ──────────────────────────────────

    def test_rejects_solve_missing_result_smartmath(self):
        """Every solve function must have a @smartmath type="result" block."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end len=:long
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing @smartmath type=\"result\"", result.stdout)

    # ── FAIL: conversion factor constants ───────────────────────────────

    def test_rejects_conversion_factor_constant(self):
        """Conversion factor constants with _TO_ or _PER_ are banned."""
        bad_blueprint = textwrap.dedent("""\
        const GM_PER_CM3_TO_LBM_PER_FT3 = 0.062428

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_blueprint, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Conversion factor constant", result.stdout)
        self.assertIn("GM_PER_CM3_TO_LBM_PER_FT3", result.stdout)

    def test_allows_normal_constant(self):
        """Normal constants without _TO_ or _PER_ pass."""
        good_canonical = textwrap.dedent("""\
        const GRAVITY = 9.81

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(good_canonical, "canonical.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    # ── FAIL: merge_steps! enforcement ──────────────────────────────────

    def test_rejects_solve_calls_another_without_merge_steps(self):
        """Solve function that calls another solve function must have merge_steps!."""
        bad_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        function solve_2(params)
            _, steps_1, comp_1 = solve_1(params)
            y = comp_1[:y]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                y ; "value" ;
            end
            @smartmath steps "Calc" begin
                z = y * 3 |> u"kN" ; "tripled" ;
            end
            @smartmath steps "Result" type="result" begin
                z ; "Final answer" ;
            end
            computed = Dict(:z => z)
            return (answer=z, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1, :q2 => solve_2)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(bad_canonical, "canonical.jl")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("merge_steps!", result.stdout)

    def test_allows_solve_calls_another_with_merge_steps(self):
        """Solve function with merge_steps! after calling another solve function passes."""
        good_canonical = textwrap.dedent("""\
        let
        label = "Solution"
        mistake_desc = nothing

        function solve_1(params)
            x = params["x"]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                x ; "value" ;
            end
            @smartmath steps "Calc" begin
                y = x * 2 |> u"kN" ; "doubled" ;
            end
            @smartmath steps "Result" type="result" begin
                y ; "Final answer" ;
            end
            computed = Dict(:y => y)
            return (answer=y, steps=steps, computed=computed)
        end

        function solve_2(params)
            _, steps_1, comp_1 = solve_1(params)
            y = comp_1[:y]
            steps = []
            @smartmath steps "Given parameters" type="parameters" begin
                y ; "value" ;
            end
            merge_steps!(steps, steps_1)
            @smartmath steps "Calc" begin
                z = y * 3 |> u"kN" ; "tripled" ;
            end
            @smartmath steps "Result" type="result" begin
                z ; "Final answer" ;
            end
            computed = Dict(:z => z)
            return (answer=z, steps=steps, computed=computed)
        end

        solves = Dict(:q1 => solve_1, :q2 => solve_2)
        (label, mistake_desc, solves)
        end
        """).strip() + "\n"
        result = self._run_checker(good_canonical, "canonical.jl")
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    # ── FAIL: trap count mismatch ────────────────────────────────────────

    def test_rejects_trap_count_mismatch(self):
        """All trap files on disk must appear in the output (final_output.json)."""
        files = {
            "config.json": _fixture_config_json(),
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace(
                '"Forgot to Double"', '"Trap B"'
            ).replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace(
                '"Forgot to Double"', '"Trap C"'
            ).replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
            "main/.gitkeep": "",
        }
        # Create output with only 2 trap tabs (should have 3)
        import json
        fake_output = {
            "questions": [{
                "solution_tabs": [
                    {"label": "Solution", "mistake_desc": None, "steps": []},
                    {"label": "Trap A", "mistake_desc": "A", "steps": []},
                    {"label": "Trap B", "mistake_desc": "B", "steps": []},
                ]
            }]
        }
        with tempfile.TemporaryDirectory() as td:
            for relpath, content in files.items():
                target = Path(td) / relpath
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            # Write fake output with fewer traps
            output_path = Path(td) / "main" / "final_output.json"
            output_path.write_text(json.dumps(fake_output), encoding="utf-8")
            result = subprocess.run(
                ["julia", str(CHECKER_PATH), str(td)],
                capture_output=True, encoding="utf-8", errors="replace",
            )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Trap count mismatch", result.stdout)

    # ── Config: topic slug validation ─────────────────────────────────────

    def test_rejects_invalid_topic_slug(self):
        """config.json topic must be a valid canonical slug."""
        files = {
            "config.json": '{"title":"T","topic":"invalid_topic","difficulty":"medium","param_ranges":{"x":[1.0,10.0,1.0]}}',
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap B"').replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap C"').replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be a valid slug", result.stdout)

    def test_accepts_valid_topic_slug(self):
        """config.json with a valid topic slug should pass."""
        files = {
            "config.json": '{"title":"T","topic":"mstc_surveying","difficulty":"easy","source_paths":["sources/source.txt"],"param_ranges":{"x":[1.0,10.0,1.0]}}',
            "sources/source.txt": "Original source problem statement.\n",
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap B"').replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap C"').replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
            "main/.gitkeep": "",
        }
        result = self._run_dir_checker(files)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)

    # ── Config: param_ranges ordering ─────────────────────────────────────

    def test_rejects_param_ranges_lo_greater_than_hi(self):
        """config.json param_ranges lo must be less than hi."""
        files = {
            "config.json": '{"title":"T","topic":"mstc_construction","difficulty":"medium","param_ranges":{"x":[150.0,50.0,10.0]}}',
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap B"').replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap C"').replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lo", result.stdout)

    def test_rejects_param_ranges_non_positive_step(self):
        """config.json param_ranges step must be positive."""
        files = {
            "config.json": '{"title":"T","topic":"mstc_construction","difficulty":"medium","param_ranges":{"x":[50.0,150.0,0.0]}}',
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap B"').replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap C"').replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("step", result.stdout)

    def test_rejects_param_ranges_step_too_large(self):
        """config.json param_ranges step must be smaller than the range."""
        files = {
            "config.json": '{"title":"T","topic":"mstc_construction","difficulty":"medium","param_ranges":{"x":[50.0,150.0,200.0]}}',
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap B"').replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap C"').replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("step", result.stdout)

    # ── Config: image_path type ───────────────────────────────────────────

    def test_rejects_image_path_non_string(self):
        """config.json image_path must be a string or null."""
        files = {
            "config.json": '{"title":"T","topic":"mstc_construction","difficulty":"medium","image_path":123,"param_ranges":{"x":[1.0,10.0,1.0]}}',
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap B"').replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap C"').replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_scenario_solver_jl(),
        }
        result = self._run_dir_checker(files)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("image_path", result.stdout)

    # ── Orchestrator: run_scenario_pipeline pattern ───────────────────────

    def test_pipeline_orchestrator_passes(self):
        """Orchestrator using run_scenario_pipeline should pass compat check."""
        files = {
            "config.json": _fixture_config_json(),
            "sources/source.txt": "Original source problem statement.\n",
            "solves/canonical.jl": _fixture_canonical_jl(),
            "solves/trap_a.jl": _fixture_trap_jl(),
            "solves/trap_b.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap B"').replace('"The student forgot"', '"Made mistake B"'),
            "solves/trap_c.jl": _fixture_trap_jl().replace('"Forgot to Double"', '"Trap C"').replace('"The student forgot"', '"Made mistake C"'),
            "scenario_solver.jl": _fixture_pipeline_orchestrator_jl(),
            "main/.gitkeep": "",
        }
        result = self._run_dir_checker(files)
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("julia_compat_check: PASS", result.stdout)


if __name__ == "__main__":
    unittest.main()
