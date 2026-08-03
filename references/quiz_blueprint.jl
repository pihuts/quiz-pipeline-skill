# =============================================================================
# quiz_blueprint.jl — Shared Scenario solver implementation
#
# Owns parameter normalization, validation, solve loading, variants, choice
# construction, solution tabs, and JSON assembly. Scenario authors edit only
# config.json and solves/*.jl.
# =============================================================================

using Unitful, Latexify, Handcalcs, UnitfulLatexify, JSON, StructuralUnits, Random, Printf

const SIG5_FMT = FancyNumberFormatter(5)
Latexify.set_default(permode = :frac, fmt = SIG5_FMT)
set_handcalcs(not_funcs = [:asind, :atand, :acosd, :asinh, :acosh, :atanh,
                            :tand, :sind, :cosd])

"""
    @smartmath steps title [kwargs...] begin ... end

Render math via @handcalcs and push a step onto `steps`.

Examples:
    @smartmath steps "Given parameters" type="parameters" begin
        mass ; "Mass (kg)" ;
    end

    @smartmath steps "Weight" begin
        W = mass * g |> u"N" ; "Weight" ;
    end

    @smartmath steps "Result" type="result" begin
        W ; "Final answer" ;
    end
"""
macro smartmath(args...)
    # We need at least: steps, title, block
    if length(args) < 3
        # Fallback to the 2-arg version if only 1 or 2 args (math_block, kwargs...)
        if length(args) >= 1
            render_expr = :(@handcalcs $(args[1]) $(args[2:end]...))
            return esc(render_expr)
        end
        return nothing
    end

    # Identify parts
    steps = args[1]
    title = args[2]
    
    # The rest are either the math block or kwargs
    math_block = nothing
    raw_kwargs = Any[]
    
    for i in 3:length(args)
        arg = args[i]
        if arg isa Expr && arg.head == :block
            math_block = arg
        elseif arg isa LineNumberNode
            continue
        else
            push!(raw_kwargs, arg)
        end
    end

    # Smart Defaults logic
    step_type = "calculation"
    math_args = Any[]
    has_len = false
    has_cols = false

    for kw in raw_kwargs
        if kw isa Expr && kw.head == :(=)
            if kw.args[1] == :type
                step_type = kw.args[2]
            else
                push!(math_args, kw)
                kw.args[1] == :len && (has_len = true)
                kw.args[1] == :cols && (has_cols = true)
            end
        else
            push!(math_args, kw)
        end
    end

    if step_type == "parameters"
        !has_cols && push!(math_args, :($(Expr(:kw, :cols, 3))))
    elseif (step_type == "calculation" || step_type == "result")
        !has_len && push!(math_args, :($(Expr(:kw, :len, :(:long)))))
    end

    expr = quote
        local res = @handcalcs($math_block, $(math_args...))
        push!($steps, _step($title, res; type=$step_type, step_number=length($steps)+1))
        res
    end
    return esc(expr)
end

# === Types ===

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

# === Boundary normalization and validation ===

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

# === Step builder and rounding ===

_step(title, content; type, step_number) = Dict(
    "step_number" => step_number,
    "type" => type,
    "content" => string(content),
    "step_title" => title,
)

"""
    merge_steps!(target_list, incoming_steps)

Append steps from `incoming_steps` into `target_list`, auto-skipping
any step where type == "parameters" (each solve function has its own
parameters block). Steps are re-indexed to maintain continuous sequence.
"""
function merge_steps!(target_list, incoming_steps)
    for s in incoming_steps
        get(s, "type", nothing) == "parameters" && continue
        new_step = copy(s)
        new_step["step_number"] = length(target_list) + 1
        push!(target_list, new_step)
    end
    return target_list
end

function _rnd(v, d)
    val = round(ustrip(v), digits=d)
    s = string(val)
    occursin('e', s) || occursin('E', s) || return s
    # Fixed-point fallback for scientific notation
    fmt = Printf.Format("%.$(d)f")
    return Printf.format(fmt, val)
end

"""
    safe_ceil(x) -> Int

ceil() that works on Unitful quantities by stripping units first.
Use OUTSIDE @smartmath blocks (renders poorly in LaTeX).
"""
safe_ceil(x::Unitful.AbstractQuantity) = ceil(Int, ustrip(x))
safe_ceil(x::Number) = ceil(Int, x)

"""
    safe_floor(x) -> Int

floor() that works on Unitful quantities by stripping units first.
Use OUTSIDE @smartmath blocks (renders poorly in LaTeX).
"""
safe_floor(x::Unitful.AbstractQuantity) = floor(Int, ustrip(x))
safe_floor(x::Number) = floor(Int, x)

# === Solve file runner ===

"""
    run_solves(solves, params)

Execute all solve functions in `solves` dict with the given params.
Returns `Dict{Symbol, SolveResult}` keyed by question id.
"""
function run_solves(solves, params)
    results = Dict{Symbol, SolveResult}()
    for (qid, fn) in solves
        result = Base.invokelatest(fn, params)
        results[qid] = SolveResult(
            answer = result.answer,
            steps = result.steps,
            computed = result.computed,
        )
    end
    return results
end

# === Choice generation (digit methods only, no deviation) ===

function _shuffle_digits(s::AbstractString)
    chars = collect(s)
    decimal_idx = findfirst(==('.'), chars)
    digits_only = filter(c -> c != '.' && c != '-', chars)
    isempty(digits_only) && return s
    length(digits_only) == 1 && return s
    all(c -> c == digits_only[1], digits_only) && return s
    is_neg = '-' in chars
    result = copy(digits_only)
    while join(result) == join(digits_only)
        shuffle!(result)
    end
    if decimal_idx !== nothing
        pos = min(decimal_idx, length(result) + 1)
        insert!(result, pos, '.')
    end
    shuffled = join(result)
    return is_neg ? "-" * shuffled : shuffled
end

function _double_digit(s::AbstractString)
    chars = collect(s)
    candidates = findall(c -> isdigit(c) && c != '0', chars)
    isempty(candidates) && return s
    for _ in 1:5
        idx = rand(candidates)
        digit = parse(Int, chars[idx])
        new_digit = min(digit * 2, 9)
        if new_digit != digit
            chars[idx] = string(new_digit)[1]
            return join(chars)
        end
    end
    chars[candidates[1]] = '9'
    return join(chars)
end

function _safe_padding(correct_str::AbstractString)
    parsed = parse(Float64, correct_str)
    min_tol = abs(parsed) * 0.1
    if 0 < abs(parsed) < 1.0
        min_tol = max(min_tol, 0.5)
    end
    for _ in 1:50
        candidate = rand() < 0.5 ? parsed * (0.3 + 0.4 * rand()) : parsed * (1.3 + 0.7 * rand())
        if abs(candidate - parsed) > min_tol
            return string(round(candidate, digits=3))
        end
    end
    return string(round(parsed * 2.0, digits=3))
end

function _ensure_four_unique!(vals::Vector{String})
    while length(unique(vals)) < 4
        pad = _safe_padding(vals[1])
        pad in vals || push!(vals, pad)
    end
    return unique(vals)[1:4]
end

function _values_not_close(vals::Vector{String})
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

# === Choice builder ===

"""
    build_choices(correct_answer, trap_answers::Vector, precision::Int)

Build exactly 4 unique choices: correct answer + available trap answers,
filled via digit-shuffle -> digit-double -> safe_padding.
No deviation-based generation. Returns (choices, correct_answer_text).
"""
function build_choices(correct_answer, trap_answers::Vector, precision::Int)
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

# === Solution tabs and assembly ===

"""
    build_solution_tabs(canonical, selected_traps, qid)

Build the uniform solution_tabs array for a question. Tab 1 is always
canonical (mistake_desc: null). Subsequent tabs are selected traps.

```json
"solution_tabs": [
    {"label": "Solution", "mistake_desc": null, "steps": [...]},
    {"label": "Forgot Air Voids", "mistake_desc": "Air void volume was not subtracted...", "steps": [...]}
]
```
"""
function build_solution_tabs(canonical::SolveFileOutput,
        selected_traps::Vector{SolveFileOutput}, qid::Symbol)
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

"""
    sample_variant_params(base_params, param_ranges, n)

Sample `n` parameter sets uniformly within param_ranges.
Supports numeric ranges `[lo, hi, step]` or `[lo, hi]`, and
entity (string) pools `["opt1", "opt2", ...]` for dynamic names/colors/etc.
Returns vector of param dicts.
"""
function sample_variant_params(base_params, param_ranges::AbstractDict, n::Int)
    variants = []
    for _ in 1:n
        v = copy(base_params)
        for (key, rv) in param_ranges
            if rv isa AbstractVector && !isempty(rv) && eltype(rv) <: AbstractString
                # Entity parameter: pick a random string from the pool
                v[key] = rand(rv)
            elseif length(rv) == 3
                lo, hi, step = rv
                # Pick a value from the discrete set lo:step:hi
                choices = collect(lo:step:hi)
                v[key] = rand(choices)
            else
                lo, hi = rv[1], rv[2]
                v[key] = lo + (hi - lo) * rand()
            end
        end
        push!(variants, v)
    end
    return variants
end


"""
    generate_variant_idents(n)

Pre-generate `n` unique pipeline_run_id strings to avoid RNG-state
interference when seeding before the variant loop.
"""
function generate_variant_idents(n::Int)
    return [string(rand(UInt128)) for _ in 1:n]
end


# === Scenario execution ===

"""
    load_config(dir) -> Dict

Load and parse `config.json` from the given scenario directory.
"""
function _to_plain_value(value)
    if value isa AbstractDict
        return Dict{String,Any}(string(key) => _to_plain_value(item) for (key, item) in value)
    elseif value isa AbstractVector
        return Any[_to_plain_value(item) for item in value]
    end
    return value
end

function load_config(dir::String)
    config_path = joinpath(dir, "config.json")
    isfile(config_path) || error("Missing config.json in $dir")
    return _to_plain_value(JSON.parsefile(config_path))
end

"""
    build_scenario_params(config, text_fn, base_params) -> Dict{String,Any}

Build the scenario_params dict from config, the scenario_text_from_params function,
and base_params (used to generate the initial main_text).
"""
function build_scenario_params(config::AbstractDict, text_fn::Function, base_params::Dict)
    return Dict{String,Any}(
        "title" => config["title"],
        "main_text" => text_fn(base_params),
        "topic" => config["topic"],
        "difficulty" => config["difficulty"],
        "image_path" => get(config, "image_path", nothing),
        "source_files" => basename.(get(config, "source_paths", String[])),
    )
end

"""
    parse_variant_arg(args) -> Int

Parse `--variant N` from ARGS. Returns 0 if not present.
"""
function parse_variant_arg(args)
    variant_n = 0
    for (i, arg) in enumerate(args)
        if arg == "--variant" && i < length(args)
            variant_n = parse(Int, args[i+1])
        end
    end
    return variant_n
end

"""
    run_scenario_pipeline(solver_dir, param_spec, text_fn, q_texts, base_params;
                          precision=2, traps_per_question=3)

Load solve files, execute canonical and trap paths, write final_output.json,
and generate requested variants.
"""
function run_scenario_pipeline(solver_dir::String, param_spec::Dict,
        text_fn::Function, q_texts::Vector{String}, base_params::Dict;
        precision::Int=2, traps_per_question::Int=3)
    println(stderr, "[quiz-pipeline:julia] loading scenario files")
    flush(stderr)
    config = load_config(solver_dir)
    scenario_params = build_scenario_params(config, text_fn, base_params)

    # Auto-discover solves
    solve_dir = joinpath(solver_dir, "solves")
    trap_files = sort(filter(f -> startswith(f, "trap_") && endswith(f, ".jl"), readdir(solve_dir)))
    label_c, _, solves_c = include(joinpath(solve_dir, "canonical.jl"))
    trap_outputs = [include(joinpath(solve_dir, f)) for f in trap_files]

    # CLI variant
    variant_n = parse_variant_arg(ARGS)
    run_ident = string(rand(UInt128))
    variant_idents = generate_variant_idents(variant_n)

    # Inner runner (captures param_spec, solves_c, label_c, trap_outputs)
    function _run(bp, qts, sp, pl, ident, op)
        println(stderr, "[quiz-pipeline:julia] solving $(basename(op))")
        flush(stderr)
        Random.seed!(pl.seed)
        n = normalize(bp, param_spec)
        validate_inputs(n, param_spec)
        c_res = run_solves(solves_c, n)
        c_out = SolveFileOutput(label=label_c, mistake_desc=nothing, questions=c_res)
        all_traps = SolveFileOutput[]
        for (tl, tmd, ts) in trap_outputs
            tr = run_solves(ts, n)
            push!(all_traps, SolveFileOutput(label=tl, mistake_desc=tmd, questions=tr))
        end
        output = assemble_quiz(c_out, all_traps, pl, ident, qts, sp)
        mkpath(dirname(op))
        open(op, "w") do io
            JSON.print(io, output, 2)
        end
        println(stderr, "[quiz-pipeline:julia] wrote $(basename(op))")
        flush(stderr)
        return output
    end

    # Canonical
    plan = ScenarioPlan(traps_per_question=traps_per_question, precision=precision,
                        seed=abs(rand(Int) % 100000 + 1))
    _run(base_params, q_texts, scenario_params, plan, run_ident,
         joinpath(solver_dir, "main", "final_output.json"))

    # Variants
    if variant_n > 0
        param_ranges = Dict{String,Any}()
        for (k, entry) in get(config, "params", Dict())
            if entry isa AbstractDict && haskey(entry, "range")
                v = entry["range"]
                param_ranges[k] = v isa AbstractVector && !isempty(v) && eltype(v) <: AbstractString ? v : Float64.(v)
            end
        end
        for (k, v) in get(config, "param_ranges", Dict())
            param_ranges[k] = v isa AbstractVector && !isempty(v) && eltype(v) <: AbstractString ? v : Float64.(v)
        end
        for (k, v) in get(config, "entity_params", Dict())
            param_ranges[k] = v
        end
        variant_sets = sample_variant_params(base_params, param_ranges, variant_n)
        for (vi, vparams) in enumerate(variant_sets)
            v_pl = ScenarioPlan(traps_per_question=traps_per_question, precision=precision,
                                seed=plan.seed + vi)
            v_scen = copy(scenario_params)
            v_scen["main_text"] = text_fn(vparams)
            _run(vparams, q_texts, v_scen, v_pl, variant_idents[vi],
                 joinpath(solver_dir, "main", "final_output-v$(vi).json"))
        end
    end
end


"""
    assemble_quiz(canonical, all_traps, plan, pipeline_run_id, q_texts, scenario_params)

Build the final wrapped-schema output dict from canonical solve + all trap outputs.
Routes trap selection, choice building, and solution tab assembly.

Output shape:
```json
{
    "scenario": {"title": "...", "main_text": "...", ...},
    "questions": [{"question_text": "...", "choices": [...], "solution_tabs": [...], ...}],
    "animation_output": {}
}
```
"""
function assemble_quiz(canonical::SolveFileOutput,
        all_traps::Vector{SolveFileOutput}, plan::ScenarioPlan,
        pipeline_run_id::String, q_texts::Vector{String}, scenario_params::Dict)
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
        choices = build_choices(canonical.questions[qid].answer, trap_answers,
                                plan.precision)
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

    scenario_text = get(scenario_params, "main_text",
                        get(scenario_params, "title", "Quiz Scenario"))

    return Dict(
        "scenario" => Dict(
            "title" => get(scenario_params, "title", "Quiz Scenario"),
            "main_text" => scenario_text,
            "topic" => get(scenario_params, "topic", "structural"),
            "difficulty" => get(scenario_params, "difficulty", "medium"),
            "image_path" => get(scenario_params, "image_path", nothing),
            "source_files" => get(scenario_params, "source_files", String[]),
            "pipeline_run_id" => pipeline_run_id,
            "pipeline_run_base_id" => pipeline_run_id,
            "pipeline_run_revision" => 1,
        ),
        "questions" => questions,
        "animation_output" => Dict(),
    )
end


# === Solve file macro ===

"""
    @solve_file label mistake_desc begin
        function solve_1(params) ... end
        function solve_2(params) ... end
    end

Wrap solve file boilerplate. Extracts `solve_N` functions, builds the solves
Dict automatically, and returns `(label, mistake_desc, solves)`.

Replaces the manual `let...end` pattern:
    let
        label = "Solution"
        mistake_desc = nothing
        function solve_1(params) ... end
        solves = Dict(:q1 => solve_1)
        (label, mistake_desc, solves)
    end

Usage:
    # Canonical
    @solve_file "Solution" nothing begin
        function solve_1(params) ... end
    end

    # Trap
    @solve_file "Wrong Area" "Student added instead of multiplied" begin
        function solve_1(params) ... end
    end
"""
macro solve_file(label, mistake_desc, body)
    # Extract function names from the block
    fn_names = Symbol[]
    for expr in body.args
        if expr isa Expr && expr.head == :function
            fn_sig = expr.args[1]
            # Handle both `function solve_1(params)` and `function solve_1(params)...end`
            if fn_sig isa Expr && fn_sig.head == :call
                fn_name = fn_sig.args[1]
                if fn_name isa Symbol && startswith(string(fn_name), "solve_")
                    push!(fn_names, fn_name)
                end
            end
        end
    end

    # Build the solves Dict — use the function definitions directly so Julia
    # binds them as local functions accessible within the let block.
    # We inject the dict assignment after the function definitions.
    dict_pairs = [:($(QuoteNode(Symbol("q$i"))) => $(fn_names[i])) for i in 1:length(fn_names)]

    # Build a new block: original body + solves dict + return tuple
    new_body = Expr(:block)
    append!(new_body.args, body.args)
    push!(new_body.args, :(local _solves = Dict{Symbol,Function}($(dict_pairs...))))

    return esc(quote
        let
            local _label = $label
            local _mistake_desc = $mistake_desc
            $new_body
            (_label, _mistake_desc, _solves)
        end
    end)
end


# === Config execution ===

"""
    _build_param_spec(params_config::Dict) -> Dict{String,Any}

Build PARAM_SPEC from the extended config.json `params` field.
Each entry: {"unit": "kN/m", "check": "positive", "default": 20.0, "range": [10,30,1]}
"""
function _build_param_spec(params_config::AbstractDict)
    spec = Dict{String,Any}()
    for (key, entry) in params_config
        unit_str = entry["unit"]
        check_str = get(entry, "check", nothing)
        unit_expr = if unit_str == "none" || unit_str === nothing
            nothing
        else
            # Parse unit string like "kN/m" into u"kN/m"
            # We eval the unit literal at build time
            try
                eval(Meta.parse("u\"$unit_str\""))
            catch e
                error("Invalid Unitful unit for config param '$key': '$unit_str'. $e")
            end
        end
        if unit_expr === nothing
            spec[key] = nothing  # entity param
        elseif check_str !== nothing
            check_sym = Symbol(check_str)
            spec[key] = (unit = unit_expr, check = check_sym)
        else
            spec[key] = unit_expr
        end
    end
    return spec
end

"""
    _build_base_params(params_config::Dict) -> Dict{String,Any}

Build base_params from the extended config.json `params` field.
"""
function _build_base_params(params_config::AbstractDict)
    bp = Dict{String,Any}()
    for (key, entry) in params_config
        default = get(entry, "default", nothing)
        if default !== nothing
            bp[key] = default
        end
    end
    return bp
end

"""
    _build_scenario_text_fn(template::String, param_keys::Vector{String})

Build a scenario_text_from_params function from a template string.
Template uses {key} placeholders that get interpolated from params.
"""
function _build_scenario_text_fn(template::String, param_keys::Vector{String})
    occursin(r"\$\(\s*p\s*\[", template) &&
        error("scenario_text uses Julia interpolation. Use {param_name} placeholders.")

    placeholders = Set{String}()
    for match in eachmatch(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", template)
        push!(placeholders, match.captures[1])
    end
    param_set = Set(param_keys)
    unknown = setdiff(placeholders, param_set)
    isempty(unknown) ||
        error("scenario_text has unknown placeholders: $(join(sort(collect(unknown)), ", ")).")

    residual = replace(template, r"\{[A-Za-z_][A-Za-z0-9_]*\}" => "")
    (!occursin("{", residual) && !occursin("}", residual)) ||
        error("scenario_text has malformed braces. Use {param_name} placeholders.")

    return function(p)
        text = template
        for key in param_keys
            val = get(p, key, "")
            text = replace(text, "{$key}" => string(val))
        end
        return text
    end
end

"""
    run_from_config(solver_dir::String)

Read config.json and run the complete Scenario solve. Requires `params`,
`questions`, and `scenario_text`.
"""
function run_from_config(solver_dir::String)
    config = load_config(solver_dir)

    if !haskey(config, "params") || !haskey(config, "questions") || !haskey(config, "scenario_text")
        error("config.json requires 'params', 'questions', and 'scenario_text'.")
    end

    param_spec = _build_param_spec(config["params"])
    base_params = _build_base_params(config["params"])
    scenario_text = config["scenario_text"]
    question_texts = String[string(q) for q in config["questions"]]
    precision = get(config, "precision", 2)

    param_keys = collect(keys(config["params"]))
    text_fn = _build_scenario_text_fn(scenario_text, param_keys)

    run_scenario_pipeline(solver_dir, param_spec, text_fn, question_texts, base_params;
                          precision=precision)
end
