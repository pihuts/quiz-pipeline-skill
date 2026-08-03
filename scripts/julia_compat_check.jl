using JSON

# =============================================================================
# julia_compat_check.jl — Julia Solver Validator
#
# Usage:
#   julia julia_compat_check.jl <scenario_dir>
#
# Validates scenario directory against blueprint rules.
# Exit codes: 0=pass, 1=errors found, 2=usage error
# =============================================================================

mutable struct ErrorCollector
    file::String
    errors::Vector{String}
    warnings::Vector{String}
end
ErrorCollector(file="") = ErrorCollector(file, String[], String[])

add_error!(ec, msg) = push!(ec.errors, msg)
add_warn!(ec, msg) = push!(ec.warnings, msg)

# ── File role detection ──
@enum FileRole begin
    ROLE_UNKNOWN
    ROLE_SOLVE_FILE
    ROLE_ORCHESTRATOR
    ROLE_CONFIG
end

function detect_role(filepath::String)::FileRole
    normalized = replace(filepath, '\\' => '/')
    fname = basename(normalized)
    if (occursin("/solves/", normalized) || startswith(fname, "canonical") || startswith(fname, "trap_")) && endswith(normalized, ".jl")
        return ROLE_SOLVE_FILE
    elseif endswith(normalized, "scenario_solver.jl") || endswith(fname, "scenario_solver.jl")
        return ROLE_ORCHESTRATOR
    elseif endswith(normalized, "config.json") || endswith(fname, "config.json")
        return ROLE_CONFIG
    else
        return ROLE_UNKNOWN
    end
end

# ── Text extraction ──
strip_docstrings(text) = replace(text, r"(?s)\"\"\".*?\"\"\"" => "")
strip_block_comments(text) = replace(text, r"(?s)#=.*?=#" => "")
strip_comments(text) = replace(text, r"(?m)#.*$" => "")
code_text(text) = strip_comments(strip_block_comments(strip_docstrings(text)))

# ── Universal check tables ──
const FORBIDDEN_UNITS = [
    ("u\"%\"", "Unitful does not support u\"%\"."),
    ("u\"min\"", "Use u\"minute\" instead of u\"min\"."),
    ("u\"second\"", "Use u\"s\" instead of u\"second\"."),
    ("u\"lbm\"", "Use u\"lb\" instead of u\"lbm\"."),
    ("u\"dollar\"", "Unitful has no currency units. Use @sprintf + ustrip for display."),
    ("u\"tiles\"", "Use u\"m/m\" for dimensionless counts."),
    ("u\"LH\"", "Use u\"hr\" instead of u\"LH\"."),
    ("u\"1\"", "Use u\"m/m\" for dimensionless quantities, not u\"1\" (returns Int64)."),
    ("u\"NoUnits\"", "Use u\"m/m\" for dimensionless quantities instead of u\"NoUnits\"."),
]

const GREEK_STEMS = [
    "alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta",
    "theta", "iota", "kappa", "lambda", "mu", "nu", "xi", "omicron",
    "pi", "rho", "sigma", "tau", "upsilon", "phi", "chi", "psi", "omega",
    "Alpha", "Beta", "Gamma", "Delta", "Theta", "Sigma", "Tau", "Phi",
]

const GREEK_STEM_MAP = Dict(
    "alpha" => "α", "beta" => "β", "gamma" => "γ", "delta" => "Δ",
    "epsilon" => "ε", "zeta" => "ζ", "eta" => "η", "theta" => "θ",
    "iota" => "ι", "kappa" => "κ", "lambda" => "λ", "mu" => "μ",
    "nu" => "ν", "xi" => "ξ", "omicron" => "ο", "pi" => "π",
    "rho" => "ρ", "sigma" => "σ", "tau" => "τ", "upsilon" => "υ",
    "phi" => "φ", "chi" => "χ", "psi" => "ψ", "omega" => "ω",
    "Alpha" => "Α", "Beta" => "Β", "Gamma" => "Γ", "Delta" => "Δ",
    "Theta" => "Θ", "Sigma" => "Σ", "Tau" => "Τ", "Phi" => "Φ",
)

const FORBIDDEN_UNIT_SUFFIXES = [
    "_mm", "_cm", "_m", "_km", "_ft", "_in", "_yd", "_mi",
    "_N", "_kN", "_MN", "_GN", "_lbf", "_kip",
    "_Pa", "_kPa", "_MPa", "_GPa", "_ksi", "_psi",
    "_mm2", "_mm3", "_mm4", "_cm2", "_cm3", "_cm4",
    "_m2", "_m3", "_m4", "_in2", "_in3", "_in4", "_ft2",
    "_Nmm", "_kNm", "_Nm", "_lbfft",
    "_deg", "_rad", "_Hz", "_kHz", "_MHz",
]

const SEMANTIC_OK_SUFFIXES = [
    "_y", "_x", "_w", "_top", "_bot", "_allow", "_ctrl",
    "_eff", "_ext", "_p", "_s", "_c", "_t", "_v", "_b",
    "_n", "_u", "_a", "_d", "_r", "_net", "_gross",
]

# ── Function body extraction (depth-based, quote-aware) ──

const BLOCK_START_KW = Regex("\\b(begin|for|while|if|let|struct|function|macro|quote|do|try)\\b")

"""
    strip_string_literals(s::AbstractString) -> String

Replace the contents of all string literals (double-quoted and triple-quoted)
with empty strings, preserving the quotes themselves. This prevents keywords
inside English text from inflating the depth counter.
"""
function strip_string_literals(s::AbstractString)::String
    # Triple-quoted strings first (greedy match)
    result = replace(s, r"\"\"\".*?\"\"\"" => "\"\"\"\"\"\"")
    # Then double-quoted strings (non-greedy, skip escaped quotes)
    result = replace(result, r"(?<!\\)\"(?:[^\"\\]|\\.)*\"" => "\"\"")
    return result
end

_count_block_starts(s::AbstractString) = length(collect(eachmatch(BLOCK_START_KW, s)))
_count_ends(s::AbstractString) = length(collect(eachmatch(r"\bend\b", s)))

"""
    extract_function_bodies(code::String) -> Vector{Tuple{String,String}}

Extract all function definitions and their complete bodies using depth tracking.
Tracks block-start keywords vs `end` to find the correct function-closing `end`,
even when intermediate `end` lines exist from @smartmath begin...end or for/if blocks.
Matches both top-level `function name(...)` and Dict-literal `=> function name(...)`.
Returns (function_name, body_text) for each function.
"""
function extract_function_bodies(code::String)::Vector{Tuple{String,String}}
    lines = split(code, "\n")
    results = Tuple{String,String}[]
    i = 1
    while i <= length(lines)
        stripped_i = strip(lines[i])
        # Match: `function name(...)` at line start, OR `=> function name(...)` in Dict literals
        fn_m = match(r"(?:^|=>\s*)function\s+(\w+)", stripped_i)
        fn_m === nothing && (i += 1; continue)
        fn_name = fn_m.captures[1]
        depth = 0
        body_lines = String[]
        j = i
        while j <= length(lines)
            stripped = strip_string_literals(strip(lines[j]))
            depth += _count_block_starts(stripped)
            depth -= _count_ends(stripped)
            if depth <= 0
                j > i && break
            end
            j > i && push!(body_lines, lines[j])
            j += 1
        end
        push!(results, (fn_name, join(body_lines, "\n")))
        i = j + 1  # advance past the closing end line
    end
    return results
end

# ── Universal checks ──
function check_universal!(ec::ErrorCollector, raw::String, code::String, role::FileRole)
    # @handcalcs must route through @smartmath
    if !occursin("quiz_blueprint.jl", ec.file)
        text_no_macro = replace(code, r"(?s)render_expr\s*=\s*:\(@handcalcs.*?\)" => "SMARTMATH_INTERNAL")
        text_no_macro = replace(text_no_macro, r"(?s)quote\s*\n.*?@handcalcs.*?\n.*?end" => "SMARTMATH_QUOTE")
        occursin("@handcalcs", text_no_macro) &&
            add_error!(ec, "Do not call @handcalcs directly; route through @smartmath only.")
    end

    # No handcrafted LaTeX
    occursin(r"\"latex\"\s*=>\s*\"", code) &&
        add_error!(ec, "Do not hardcode LaTeX string values. Use @smartmath-rendered variables.")
    occursin(r"\"latex_blocks\"\s*=>", code) &&
        add_error!(ec, "No latex_blocks output field. Use _step() with @smartmath.")
    occursin(r"\\\\(frac|sqrt|cdot|text|Delta|rho)\{?", code) &&
        add_error!(ec, "Handcrafted LaTeX banned. Render via @smartmath.")

    # include() must use @__DIR__ (skip for blueprint — its include() calls are inside functions
    # that receive the directory from the orchestrator, not top-level directives)
    if !occursin("quiz_blueprint.jl", ec.file)
        for m in eachmatch(r"include\(([^)]*)\)", code)
            !occursin("@__DIR__", m.captures[1]) &&
                add_error!(ec, "include() must use @__DIR__: include(joinpath(@__DIR__, ...)).")
        end
    end

    # No {} literal Dict
    if occursin(r"(?m)^[^#\n]*\{[^\n\}]*=>", code)
        add_error!(ec, "{} literal Dict construction not allowed. Use Dict().")
    end

    # Unit traps
    for (bad, msg) in FORBIDDEN_UNITS
        occursin(bad, code) && add_error!(ec, msg)
    end

    # Validation helpers: ternary not ||
    for m in eachmatch(r"(?m)^_must_be_\w+[^=]*=.+", code)
        if occursin("|| throw", m.match) && !occursin("?", m.match)
            add_error!(ec, "_must_be_* must use ternary (? ... : throw(...)), not || throw(...).")
            break
        end
    end

    # Bare ustrip without unit arg
    if occursin(r"(?m)^\s*[\p{L}_][\p{L}0-9_]*\s*=\s*ustrip\(\s*(?!u\")", code)
        add_error!(ec, "Bare ustrip(...) without unit argument banned.")
    end

    # *_num scalar intermediates
    if occursin(r"(?m)^\s*[\p{L}_][\p{L}0-9_]*_num\s*=", code)
        add_error!(ec, "*_num scalar intermediates banned.")
    end

    # Greek stems (with Unicode suggestion)
    for m in eachmatch(r"(?m)^\s*([\p{L}_][\p{L}0-9_]*)\s*=", code)
        lhs = m.captures[1]
        lhs_lower = lowercase(lhs)
        for stem in GREEK_STEMS
            if startswith(lhs_lower, lowercase(stem))
                unicode_char = get(GREEK_STEM_MAP, lowercase(stem), "?")
                add_error!(ec, "Transliterated Greek stem in `$lhs`. Use `$unicode_char` instead of `$stem`.")
                break
            end
        end
    end

    # _val suffix
    for m in eachmatch(r"\b([\p{L}_][\p{L}0-9_]*_val)\b", code)
        !occursin(r"\"", m.match) && (add_error!(ec, "_val suffix banned on `$(m.captures[1])`."); break)
    end

    # Double underscores
    for m in eachmatch(r"\b([\p{L}_][\p{L}0-9_]*__[A-Za-z0-9_]+)\b", code)
        add_error!(ec, "Double underscore in `$(m.captures[1])` banned."); break
    end

    # Unit-suffixed variables
    reported = Set{String}()
    for m in eachmatch(r"\b([\p{L}_][\p{L}0-9_]*)\b", code)
        name = m.captures[1]
        name in reported && continue
        for suf in FORBIDDEN_UNIT_SUFFIXES
            if endswith(lowercase(name), lowercase(suf))
                semantic = any(ok -> endswith(lowercase(name), lowercase(ok)), SEMANTIC_OK_SUFFIXES)
                semantic && continue
                push!(reported, name)
                add_error!(ec, "Unit-suffixed variable `$name` banned. Use Unitful |> u\"...\".")
                break
            end
        end
    end

    # Step title hygiene
    for m in eachmatch(r"\"step_title\"\s*=>\s*\"([^\"]+)\"", code)
        title = m.captures[1]
        if occursin(r"^(Q\d+\b|Question\b|Problem\b|Scenario\b)", title)
            add_error!(ec, "Step title `$title` uses numbering wrapper. Use plain labels."); break
        end
    end

    # Conversion factor constants banned — use Unitful |> u"..." directly
    for m in eachmatch(r"(?m)^const\s+(\w+)\s*=\s*[\d.]+", code)
        name = m.captures[1]
        if occursin(r"_TO_|_PER_", name)
            add_error!(ec, "Conversion factor constant `$name` banned. Use Unitful |> u\"...\" for unit conversions (e.g., density |> u\"lb/ft^3\").")
            break
        end
    end

    # round(Int, ...) banned — use direct interpolation or round(Float64, ...)
    if occursin(r"round\s*\(\s*Int\s*,", code)
        add_error!(ec, "round(Int, ...) banned — variant sampling may produce non-integer values. Use direct interpolation \$(x) or round(Float64, x).")
    end

    # Bare $ in strings (not \$ or $(...) — triggers Julia interpolation)
    for m in eachmatch(r"\"([^\"]*?)\"", raw)
        inner = m.captures[1]
        # Check for bare $ followed by a non-(, non-\, non-space char
        if occursin(r"(?<!\\)\$(?!\(|\s|\\|[A-Za-z_])", inner)
            add_error!(ec, "Bare `\$` in string literal triggers Julia interpolation. Use `\\\$` for literal dollar signs and `\\\$(value)` for currency display.")
            break
        end
    end
end

# ── Helper: detect real arithmetic after stripping unit pipes and annotations ──

"""
    extract_smartmath_blocks(fn_body::String) -> Vector{Tuple{Int,String,String}}

Extract all @smartmath begin...end blocks from a function body.
Returns (start_line, block_text, block_type) where block_type is
"parameters", "result", or "calculation".
"""
function extract_smartmath_blocks(fn_body::String)
    blocks = Tuple{Int,String,String}[]
    fn_lines = split(fn_body, "\n")
    li = 1
    while li <= length(fn_lines)
        if occursin("@smartmath", fn_lines[li]) && occursin("begin", strip(fn_lines[li]))
            start_line = li
            block_lines = String[fn_lines[li]]
            depth = 1
            li += 1
            while li <= length(fn_lines) && depth > 0
                s = strip(fn_lines[li])
                depth += count(r"\bbegin\b", s)
                depth -= count(r"\bend\b", s)
                push!(block_lines, fn_lines[li])
                li += 1
            end
            block_text = join(block_lines, "\n")
            # Detect block type: explicit type= annotation, or infer from content pattern
            if occursin("type=\"parameters\"", block_text)
                block_type = "parameters"
            elseif occursin("type=\"result\"", block_text)
                block_type = "result"
            else
                # Infer parameters block: all content lines are bare variable refs
                # Pattern: var ; "desc" ;  or  var |> u"..." ; "desc" ;  (no LHS assignment)
                content_lines = filter(block_lines) do bl
                    s = strip(bl)
                    !isempty(s) && !occursin("@smartmath", s) && !occursin(r"^end\b", s)
                end
                all_bare = all(content_lines) do bl
                    s = strip(bl)
                    # Bare variable: starts with identifier, immediately followed by ; or |>
                    # (no assignment = between identifier and description)
                    occursin(r"^[\p{L}_][\p{L}0-9_]*(\s*\|>\s*u\"[^\"]*\")?\s*;\s*\"", s) &&
                    !occursin(r"^[\p{L}_][\p{L}0-9_]*\s*=", s)
                end
                # Also detect "parameters-like" blocks: all lines are simple variable re-assignments
                # (var = simple_var |> u"..." ; "desc" ;) — no real arithmetic
                all_simple_assign = all(content_lines) do bl
                    s = strip(bl)
                    occursin(r"^\s*[\p{L}_][\p{L}0-9_]*\s*=\s*[\p{L}_][\p{L}0-9_]*(\s*\|>\s*u\"[^\"]*\")?\s*;\s*\"", s) &&
                    !occursin(r"[+\-*/\^]", replace(s, r"u\"[^\"]*\"" => ""))
                end
                block_type = !isempty(content_lines) && (all_bare || all_simple_assign) ? "parameters" : "calculation"
            end
            push!(blocks, (start_line, block_text, block_type))
        else
            li += 1
        end
    end
    return blocks
end

# ── Solve file checks ──
function check_solve_file!(ec::ErrorCollector, code::String, filepath::String)
    # Detect @solve_file macro usage — skips let-block and tuple checks
    uses_solve_file_macro = occursin(r"@solve_file\b", code)

    if !uses_solve_file_macro
        # Must use bare let-block (no variable assignment like FOO = let)
        if occursin(r"(?m)^\s*[\p{L}_][\p{L}0-9_]*\s*=\s*let\b", code)
            add_error!(ec, "Solve file must use bare let-block (no variable assignment). Use `let ... (label, mistake_desc, solves) end` or `@solve_file` macro.")
        end

        # Must use positional tuple output (not NamedTuple)
        has_named_output = occursin(r"label\s*=\s*\"", code) && occursin(r"mistake_desc\s*=", code) && occursin(r"solves\s*=\s*Dict", code)
        if has_named_output
            # Check if the output is a NamedTuple: (label = ..., mistake_desc = ..., solves = ...)
            if occursin(r"\(\s*label\s*=", code) || occursin(r"\(\s*label\s+=", code)
                add_error!(ec, "Solve file output must be positional tuple (label, mistake_desc, solves), not NamedTuple.")
            end
        end
    end

    # Must have label and solves (either via @solve_file or manual)
    has_label = occursin("label", code) || uses_solve_file_macro
    has_solves = occursin(r"(solves|l_solves)", code) || uses_solve_file_macro

    # Solve functions must use solve_N naming pattern
    fns = extract_function_bodies(code)
    solve_fns = filter(fn -> startswith(fn[1], "solve_"), fns)
    if isempty(solve_fns)
        add_warn!(ec, "No solve_N functions found. Solve files should define at least one solve function.")
    end

    # Check each solve function has a "Given parameters" type="parameters" block
    for (fn_name, fn_body) in solve_fns
        has_params_block = occursin("Given parameters", fn_body)
        if !has_params_block
            add_error!(ec, "$fn_name missing @smartmath \"Given parameters\" type=\"parameters\" block. Every solve function must declare its own parameters.")
        end
    end

    # Check each solve function has a @smartmath type="result" block (renders final answer)
    for (fn_name, fn_body) in solve_fns
        has_result_block = occursin("type=\"result\"", fn_body)
        if !has_result_block
            add_error!(ec, "$fn_name missing @smartmath type=\"result\" block. Every solve function must render its final answer via @smartmath.")
        end
    end

    # Check @smartmath |> u"..." on arithmetic lines in solve functions
    for (fn_name, fn_body) in solve_fns
        in_smartmath = false
        depth = 0
        for line in split(fn_body, "\n")
            stripped = strip(line)
            if !in_smartmath && occursin("@smartmath", line) && occursin("begin", line)
                in_smartmath = true; depth = 1; continue
            elseif in_smartmath
                depth += count(r"\bbegin\b", stripped)
                depth -= count(r"\bend\b", stripped)
                depth <= 0 && (in_smartmath = false; continue)
                m_a = match(r"^\s*([\p{L}_][\p{L}0-9_]*)\s*=\s*(.+)$", stripped)
                m_a === nothing && continue
                rhs = strip(m_a.captures[2])
                # Strip inline annotations before arithmetic check (hyphens in annotation text cause false positives)
                rhs_clean = replace(rhs, r";\s*\"[^\"]*\"\s*;?\s*$" => "")
                has_arithmetic = occursin(r"(\+|[\w)\]]\s*\-[\s(]|\*|/|\^|sqrt\(|sin\(|cos\(|tan\(|abs\()", rhs_clean)
                has_pipe = occursin(r"\|>\s*u\"", rhs)
                # Skip pure annotation lines (no arithmetic, just inline comment)
                !has_arithmetic && occursin(r";\s*\"[^\"]*\"", stripped) && continue
                if has_arithmetic && !has_pipe
                    add_error!(ec, "Arithmetic in $fn_name missing |> u\"...\": `$stripped`.")
                    break
                end
            end
        end

        # Unified @smartmath block checks using extract_smartmath_blocks helper
        sm_blocks = extract_smartmath_blocks(fn_body)
        for (start_line, block_text, block_type) in sm_blocks
            has_len = occursin(r"end\s*;?\s*len\s*=\s*:long", block_text)

            # 1. len=:long validation
            # The @smartmath macro auto-injects len=:long for calculation and result blocks,
            # so explicit len=:long is never required. Only enforce that givens blocks don't use it.
            if block_type == "parameters"
                has_len && add_error!(ec, "Givens block in $fn_name must NOT use len=:long.")
            end

            # 2. Ban dict-access syntax inside @smartmath blocks
            for bl in split(block_text, "\n")
                if occursin(r"\w+\[[\p{L}_\"]", bl)
                    add_error!(ec, "Dict-access syntax in @smartmath in $fn_name: `$(strip(bl))`. Extract parameters before the @smartmath block — dict access renders as code, not handwritten math.")
                    break
                end
            end

            # 3. Ban simple variable re-assignment in @smartmath blocks (renders as code, not handwritten math)
            # Pattern: var = simple_var ; "description" ;  — should be: var ; "description" ;
            # Only flags simple re-assignments (RHS is a bare identifier, no arithmetic).
            # In non-parameters blocks: unit conversions (var = expr |> u"...") are allowed.
            for bl in split(block_text, "\n")
                sbl = strip(bl)
                isempty(sbl) && continue
                occursin("@smartmath", sbl) && continue
                startswith(sbl, "end") && continue
                code_only = replace(sbl, r"(?<!u)\"[^\"]*\"" => "\"\"")
                if occursin(r"\^\s*\(\s*\d+\s*(?<!/)/(?!/)\s*\d+\s*\)", code_only)
                    add_error!(ec, "Floating fractional exponent in @smartmath in $fn_name: `$(sbl)`. Julia evaluates `2/3` as Float64, which can create pathological Unitful dimensions. Use an exact rational exponent such as `2//3`.")
                    break
                end
                # Unit conversions (|> u"...") are meaningful in calculation/result blocks
                block_type != "parameters" && occursin(r"\|>\s*u\"", sbl) && continue
                # Strip unit pipe for pattern matching: |> u"..." is not arithmetic
                sbl_stripped = replace(sbl, r"\|>\s*u\"[^\"]*\"" => "")
                # Match: var = simple_var ; "desc" ;  (RHS is just an identifier, no arithmetic)
                if occursin(r"^\s*[\p{L}_][\p{L}0-9_]*\s*=\s*[\p{L}_][\p{L}0-9_]*\s*;\s*\"", sbl_stripped) &&
                   !occursin(r"[+\-*/\^]", sbl_stripped)
                    add_error!(ec, "Assignment syntax in @smartmath in $fn_name: `$(sbl)`. Use direct variable reference: `var ; \"description\" ;` — assignment renders as code, not handwritten math.")
                    break
                end
            end
        end
    end

    # Return shape: solve functions must return (answer=..., steps=..., computed=...)
    for (fn_name, fn_body) in solve_fns
        if occursin("return", fn_body)
            if !occursin("answer", fn_body)
                add_warn!(ec, "$fn_name return missing `answer` key.")
            end
            if !occursin("steps", fn_body)
                add_warn!(ec, "$fn_name return missing `steps` key.")
            end
            if !occursin("computed", fn_body)
                add_warn!(ec, "$fn_name return missing `computed` key.")
            end
        end
    end

    # If a solve function calls another solve function (e.g., solve_1(params)),
    # it must have at least one merge_steps! call to merge the upstream steps.
    for (fn_name, fn_body) in solve_fns
        calls_another = occursin(r"solve_\d+\(params\)", fn_body)
        if calls_another && !occursin("merge_steps!", fn_body)
            add_error!(ec, "$fn_name calls another solve function but has no merge_steps!() call. Use merge_steps!(steps, upstream_steps) to merge upstream steps.")
        end
    end
end

# ── Trap completeness check ──

"""
    extract_solve_functions(code::String)::Vector{String}

Extract all solve_XX function names from a solve file.
"""
function extract_solve_functions(code::String)::Vector{String}
    return sort(unique([m.captures[1] for m in eachmatch(r"function\s+(solve_\d+)\b", code)]))
end

"""
    check_trap_completeness!(ec::ErrorCollector, trap_code::String, canonical_fns::Vector{String}, filepath::String)

Verify a trap file defines exactly the same set of solve_XX functions as canonical.
"""
function check_trap_completeness!(ec::ErrorCollector, trap_code::String, canonical_fns::Vector{String}, filepath::String)
    isempty(canonical_fns) && return
    trap_fns = extract_solve_functions(trap_code)
    missing_fns = setdiff(canonical_fns, trap_fns)
    extra_fns = setdiff(trap_fns, canonical_fns)
    if !isempty(missing_fns)
        add_error!(ec, "Trap file missing solve functions: $(join(missing_fns, ", ")). Must define the same set as canonical: $(join(canonical_fns, ", ")).")
    end
    if !isempty(extra_fns)
        add_error!(ec, "Trap file defines extra solve functions not in canonical: $(join(extra_fns, ", ")). Trap files must define exactly the canonical set.")
    end
end

# ── Arithmetic-outside-@smartmath check ──

const ARITHMETIC_OPS = Regex("(\\+|\\-|\\*|/|\\^)")
const MATH_FUNCTIONS = Regex("\\b(sqrt|sin|cos|tan|abs|min|max|log|exp|asin|acos|atan|sinh|cosh|tanh|round|floor|ceil)\\s*\\(")

"""
    check_arithmetic_in_smartmath!(ec::ErrorCollector, code::String, filepath::String)

Verify that all arithmetic in all functions happens inside @smartmath begin...end blocks.
Allowed outside @smartmath: param lookups, variable forwarding, Dict accesses, function calls.
"""
function check_arithmetic_in_smartmath!(ec::ErrorCollector, code::String, filepath::String)
    fns = extract_function_bodies(code)
    for (fn_name, fn_body) in fns
        in_smartmath = false
        depth = 0
        for line in split(fn_body, "\n")
            stripped = strip(line)
            isempty(stripped) && continue
            startswith(stripped, "#") && continue

            # Track @smartmath begin...end blocks by depth
            if !in_smartmath && occursin("@smartmath", line) && occursin("begin", stripped)
                in_smartmath = true
                depth = 1
                continue
            elseif in_smartmath
                depth += count(r"\bbegin\b", stripped)
                depth -= count(r"\bend\b", stripped)
                depth <= 0 && (in_smartmath = false)
                continue
            end

            # Line is outside any @smartmath block — check for arithmetic

            # Check 1: Plain assignment (var = expr)
            m_assign = match(r"^\s*([\p{L}_][\p{L}0-9_]*)\s*=\s*(.+)$", stripped)
            if m_assign !== nothing
                rhs = m_assign.captures[2]
                occursin(r"^\s*\"", rhs) && continue
                has_op = occursin(ARITHMETIC_OPS, rhs)
                has_math = occursin(MATH_FUNCTIONS, rhs)
                if has_op || has_math
                    is_pure_lookup = occursin(r"^params\[[^\]]+\]$", rhs) ||
                                     occursin(r"^\w+\[[^\]]+\]$", rhs) ||
                                     occursin(r"^solve_\d+\(params\)(\.computed)?$", rhs) ||
                                     occursin(r"^solve_\d+\(params\)\.computed\[[^\]]+\]$", rhs) ||
                                     occursin(r"^\w+$", rhs)
                    if !is_pure_lookup
                        add_error!(ec, "Arithmetic outside @smartmath in $fn_name: `$(strip(stripped))`. All calculations must be inside @smartmath begin...end blocks.")
                        break
                    end
                end
                continue
            end

            # Check 2: Compound assignment (var += expr, var /= expr, etc.)
            # Flag when RHS itself has arithmetic operators (not just simple var/number)
            m_compound = match(r"^\s*([\p{L}_][\p{L}0-9_]*)\s*([+\-*/])=\s*(.+)$", stripped)
            if m_compound !== nothing
                rhs = strip(m_compound.captures[3])
                if occursin(ARITHMETIC_OPS, rhs) || occursin(MATH_FUNCTIONS, rhs)
                    add_error!(ec, "Arithmetic outside @smartmath in $fn_name (compound): `$(strip(stripped))`. All calculations must be inside @smartmath begin...end blocks.")
                    break
                end
                continue
            end

            # Check 3: Return statement with arithmetic
            m_ret = match(r"^\s*return\s+(.+)$", stripped)
            if m_ret !== nothing
                ret_expr = m_ret.captures[1]
                if occursin(ARITHMETIC_OPS, ret_expr) || occursin(MATH_FUNCTIONS, ret_expr)
                    add_error!(ec, "Arithmetic outside @smartmath in $fn_name (return): `$(strip(stripped))`. All calculations must be inside @smartmath begin...end blocks.")
                    break
                end
                continue
            end
        end
    end
end

# ── Short-form function check ──

function check_short_form_functions!(ec::ErrorCollector, code::String, filepath::String)
    """
    Check short-form function definitions (name(args...) = expr) for arithmetic
    outside @smartmath. These are invisible to extract_function_bodies because
    they don't use the function...end form.
    """
    for line in split(code, "\n")
        stripped = strip(line)
        isempty(stripped) && continue
        startswith(stripped, "#") && continue
        # Match: name(args...) = expr  (not include(), macro calls, etc.)
        m = match(r"^(\w+)\s*\([^)]*\)\s*=\s*(.+)$", stripped)
        m === nothing && continue
        fn_name = m.captures[1]
        rhs = strip(m.captures[2])
        # Strip string literals to avoid false positives from hyphens in text
        rhs_clean = replace(rhs, r"\"[^\"]*\"" => "\"\"")
        has_op = occursin(ARITHMETIC_OPS, rhs_clean)
        has_math = occursin(MATH_FUNCTIONS, rhs_clean)
        if has_op || has_math
            add_error!(ec, "Arithmetic outside @smartmath in short-form function $fn_name: `$(stripped)`. All calculations must be inside @smartmath begin...end blocks.")
        end
    end
end

# ── Orchestrator checks ──
function check_orchestrator!(ec::ErrorCollector, code::String)
    # Must include quiz_blueprint.jl
    occursin("quiz_blueprint.jl", code) ||
        add_error!(ec, "scenario_solver.jl must include quiz_blueprint.jl.")

    # Detect thin orchestrator pattern (run_scenario_pipeline) vs legacy pattern
    uses_pipeline = occursin("run_scenario_pipeline", code)

    # Config-driven orchestrator (run_from_config) — minimal checks
    uses_config_driven = occursin("run_from_config", code)
    if uses_config_driven
        # Config-driven orchestrators only need include + run_from_config call
        # Skip PARAM_SPEC, scenario_text_from_params, QUESTION_TEXTS checks
        return
    end

    # Must have PARAM_SPEC definition (both patterns)
    occursin(r"const\s+PARAM_SPEC\b", code) ||
        add_error!(ec, "scenario_solver.jl must define const PARAM_SPEC.")

    # Must define scenario_text_from_params (both patterns)
    occursin(r"function\s+scenario_text_from_params\b", code) ||
        add_error!(ec, "scenario_solver.jl must define scenario_text_from_params(p) function.")

    # Must use const QUESTION_TEXTS (both patterns)
    occursin(r"const\s+QUESTION_TEXTS\s*=", code) ||
        add_error!(ec, "scenario_solver.jl must define const QUESTION_TEXTS = [...] (const vector, not function).")

    # No using imports (all in quiz_blueprint.jl)
    for m in eachmatch(r"^using\s+", code)
        add_error!(ec, "scenario_solver.jl must not have `using` imports. All imports are in quiz_blueprint.jl.")
        break
    end

    # No !isinteractive() guard (code runs directly)
    occursin(r"!\s*isinteractive\b", code) &&
        add_error!(ec, "scenario_solver.jl must not use !isinteractive() guard. Code runs directly.")

    # Legacy-pattern-only checks (skip if using run_scenario_pipeline)
    if !uses_pipeline
        # Must use dynamic trap discovery (readdir, not hardcoded)
        if !occursin(r"readdir|filter.*trap_", code)
            add_error!(ec, "scenario_solver.jl must auto-discover trap files via readdir/filter (no hardcoded includes).")
        end

        # Must call assemble_quiz
        occursin("assemble_quiz", code) ||
            add_error!(ec, "scenario_solver.jl must call assemble_quiz().")

        # Must call validate_inputs (defined in quiz_blueprint.jl)
        occursin("validate_inputs", code) ||
            add_error!(ec, "scenario_solver.jl must call validate_inputs.")
    end

end

# ── Orchestrator arithmetic check ──

function check_orchestrator_arithmetic!(ec::ErrorCollector, code::String)
    # Strip scientific notation before operator detection (1e-10 is a literal, not subtraction)
    strip_sci(s) = replace(s, r"\d+\.?\d*[eE][+-]?\d+" => "0")
    strip_strs(s) = replace(s, r"\"[^\"]*\"" => "\"\"")
    strip_all(s) = strip_strs(strip_sci(s))
    for (fn_name, fn_body) in extract_function_bodies(code)
        for line in split(fn_body, "\n")
            stripped = strip(line)
            isempty(stripped) && continue
            startswith(stripped, "#") && continue
            m_a = match(r"^\s*([\p{L}_][\p{L}0-9_]*)\s*=\s*(.+)$", stripped)
            if m_a !== nothing
                rhs = m_a.captures[2]
                occursin(r"^\s*\"", rhs) && continue
                # Only flag actual operators (not function calls like max(), abs())
                if occursin(ARITHMETIC_OPS, strip_all(rhs))
                    !occursin(r"^[\w.\-]+$", rhs) && add_error!(ec, "Orchestrator function $fn_name has arithmetic: `$(strip(stripped))`. Orchestrators must be thin adapters — move computation into solves/.")
                end
                continue
            end
            m_c = match(r"^\s*([\p{L}_][\p{L}0-9_]*)\s*([+\-*/])=\s*(.+)$", stripped)
            if m_c !== nothing
                occursin(ARITHMETIC_OPS, strip_all(strip(m_c.captures[3]))) && add_error!(ec, "Orchestrator function $fn_name has compound arithmetic: `$(strip(stripped))`. Move computation into solves/.")
                continue
            end
            m_r = match(r"^\s*return\s+(.+)$", stripped)
            if m_r !== nothing
                occursin(ARITHMETIC_OPS, strip_all(m_r.captures[1])) && add_error!(ec, "Orchestrator function $fn_name has arithmetic in return: `$(strip(stripped))`. Move computation into solves/.")
            end
        end
    end
    for line in split(code, "\n")
        stripped = strip(line)
        isempty(stripped) && continue
        startswith(stripped, "#") && continue
        m = match(r"^(\w+)\s*\([^)]*\)\s*=\s*(.+)$", stripped)
        m === nothing && continue
        rhs = strip(m.captures[2])
        rhs_clean = replace(rhs, r"\"[^\"]*\"" => "\"\"")
        if occursin(ARITHMETIC_OPS, strip_all(rhs_clean))
            add_error!(ec, "Orchestrator short-form function $(m.captures[1]) has arithmetic: `$(strip(stripped))`. Move computation into solves/.")
        end
    end
end

# ── Config checks ──
const VALID_TOPICS = [
    "mstc_economics", "mstc_mathematics", "mstc_surveying",
    "mstc_transportation", "mstc_construction",
    "hpge_fluid_mechanics", "hpge_hydraulics", "hpge_hydrology", "hpge_geotechnical",
    "psad_structural", "psad_mechanics",
]

function check_config!(ec::ErrorCollector, config_path::String)
    if !isfile(config_path)
        add_error!(ec, "Missing config.json — required.")
        return
    end
    try
        config = JSON.parsefile(config_path)
        # Required fields
        for field in ["title", "topic", "difficulty"]
            haskey(config, field) || add_error!(ec, "config.json missing required field: $field")
        end
        # difficulty enum
        if haskey(config, "difficulty")
            config["difficulty"] in ("easy", "medium", "hard") ||
                add_error!(ec, "config.json difficulty must be easy|medium|hard, got: $(config["difficulty"])")
        end
        # topic slug validation
        if haskey(config, "topic")
            config["topic"] in VALID_TOPICS ||
                add_error!(ec, "config.json topic must be a valid slug, got: $(config["topic"]). Valid: $(join(VALID_TOPICS, ", "))")
        end
        # image_path type check
        if haskey(config, "image_path") && config["image_path"] !== nothing
            config["image_path"] isa AbstractString ||
                add_error!(ec, "config.json image_path must be a string or null, got $(typeof(config["image_path"])).")
        end
        if !haskey(config, "source_paths") || !(config["source_paths"] isa AbstractVector) || isempty(config["source_paths"])
            add_error!(ec, "config.json source_paths must be a non-empty string array.")
        else
            source_paths = config["source_paths"]
            all(path -> path isa AbstractString && !isempty(strip(path)), source_paths) ||
                add_error!(ec, "config.json source_paths must contain non-empty strings.")
            normalized = [replace(string(path), '\\' => '/') for path in source_paths]
            all(path -> startswith(path, "sources/"), normalized) ||
                add_error!(ec, "config.json source_paths entries must start with sources/.")
            basenames = lowercase.(basename.(normalized))
            length(basenames) == length(unique(basenames)) ||
                add_error!(ec, "config.json source_paths must have unique filenames.")
        end
        # Config-driven authoring contract
        has_config_fields = [haskey(config, field) for field in ["params", "questions", "scenario_text"]]
        if any(has_config_fields) && !all(has_config_fields)
            add_error!(ec, "Config-driven scenarios require params, questions, and scenario_text together.")
        elseif all(has_config_fields)
            params = config["params"]
            questions = config["questions"]
            scenario_text = config["scenario_text"]
            params isa AbstractDict && !isempty(params) ||
                add_error!(ec, "config.json params must be a non-empty JSON object.")
            if params isa AbstractDict
                for (key, entry) in params
                    if entry isa AbstractDict && get(entry, "unit", nothing) isa AbstractString
                        unit_str = entry["unit"]
                        if occursin(r"\^\s*\(\s*\d+\s*(?<!/)/(?!/)\s*\d+\s*\)", unit_str)
                            add_error!(ec, "config.json params.$key.unit uses a floating fractional exponent: `$unit_str`. Use exact rational syntax such as `1//3` to avoid pathological Unitful dimensions.")
                        end
                    end
                end
            end
            questions isa AbstractVector && !isempty(questions) ||
                add_error!(ec, "config.json questions must be a non-empty array.")
            if scenario_text isa AbstractString
                occursin(r"\$\(\s*p\s*\[", scenario_text) &&
                    add_error!(ec, "config.json scenario_text uses Julia interpolation. Use {param_name} placeholders.")
                if params isa AbstractDict
                    for m in eachmatch(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", scenario_text)
                        haskey(params, m.captures[1]) ||
                            add_error!(ec, "config.json scenario_text has unknown placeholder: $(m.captures[1]).")
                    end
                end
                residual = replace(scenario_text, r"\{[A-Za-z_][A-Za-z0-9_]*\}" => "")
                (occursin("{", residual) || occursin("}", residual)) &&
                    add_error!(ec, "config.json scenario_text has malformed braces. Use {param_name} placeholders.")
            else
                add_error!(ec, "config.json scenario_text must be a non-empty string.")
            end
        end
        # param_ranges: 3-element [lo, hi, step] for numeric, or string[] for entity params
        if haskey(config, "param_ranges")
            pr = config["param_ranges"]
            if pr isa AbstractDict
                for (k, v) in pr
                    if v isa AbstractVector
                        if !isempty(v) && eltype(v) <: AbstractString
                            # String array — entity param pool (should be in entity_params instead)
                            add_warn!(ec, "config.json param_ranges.$k is a string array. Move entity (non-numeric) params to entity_params instead.")
                        elseif length(v) == 3
                            # Numeric range [lo, hi, step] — validate ordering
                            lo, hi, step = v[1], v[2], v[3]
                            lo < hi || add_error!(ec, "config.json param_ranges.$k: lo ($lo) must be less than hi ($hi).")
                            step > 0 || add_error!(ec, "config.json param_ranges.$k: step ($step) must be positive.")
                            step < (hi - lo) || add_error!(ec, "config.json param_ranges.$k: step ($step) must be smaller than range ($hi - $lo = $(hi - lo)).")
                        else
                            add_error!(ec, "config.json param_ranges.$k must be 3-element [lo, hi, step] or a string array, got $(length(v)) elements.")
                        end
                    end
                end
            end
        end
        # entity_params must be a Dict of string → string[]
        if haskey(config, "entity_params")
            ep = config["entity_params"]
            if ep isa AbstractDict
                if isempty(ep)
                    add_warn!(ec, "config.json entity_params is empty. If the scenario has nameable entities (people, objects, colors, etc.), add them here.")
                end
                for (k, v) in ep
                    if !(v isa AbstractVector)
                        add_error!(ec, "config.json entity_params.$k must be a string array, got $(typeof(v)).")
                    elseif isempty(v)
                        add_error!(ec, "config.json entity_params.$k must have at least one option.")
                    end
                end
            else
                add_error!(ec, "config.json entity_params must be a JSON object, got $(typeof(ep)).")
            end
        else
            add_warn!(ec, "config.json missing entity_params. Scenarios with nameable entities (people, vehicles, buildings, colors, materials) MUST define entity_params for variant diversity. Add \"entity_params\": {} if none apply.")
        end
    catch e
        add_error!(ec, "config.json is not valid JSON: $e")
    end
end

# ── Cross-validation: config params vs solve file usage ──

"""
    check_config_solve_cross_validation!(ec::ErrorCollector, scenario_dir::String, solve_files::Vector{String})

Extract params["key"] patterns from solve files and compare against config.json
param_ranges + entity_params keys. Warn on unused config keys, error on missing config keys.
"""
function check_config_solve_cross_validation!(ec::ErrorCollector, scenario_dir::String, solve_files::Vector{String})
    config_path = joinpath(scenario_dir, "config.json")
    !isfile(config_path) && return
    try
        config = JSON.parsefile(config_path)
        # Collect all config param keys
        config_keys = Set{String}()
        for k in keys(get(config, "param_ranges", Dict()))
            push!(config_keys, k)
        end
        for k in keys(get(config, "entity_params", Dict()))
            push!(config_keys, k)
        end
        # Also support new-style "params" field
        for k in keys(get(config, "params", Dict()))
            push!(config_keys, k)
        end
        isempty(config_keys) && return

        # Extract params["key"] patterns from all solve files
        used_keys = Set{String}()
        for fpath in solve_files
            code = code_text(read(fpath, String))
            for m in eachmatch(r"params\[\"(\w+)\"\]", code)
                push!(used_keys, m.captures[1])
            end
            # Also check for p["key"] pattern (some use p instead of params)
            for m in eachmatch(r"\bp\[\"(\w+)\"\]", code)
                push!(used_keys, m.captures[1])
            end
        end

        # Cross-validate
        unused = setdiff(config_keys, used_keys)
        missing = setdiff(used_keys, config_keys)
        for k in sort(collect(unused))
            add_warn!(ec, "Config key '$k' in param_ranges/entity_params not used in any solve file. Remove from config or add to solves.")
        end
        for k in sort(collect(missing))
            add_error!(ec, "Solve files reference params[\"$k\"] but it's not in config.json param_ranges or entity_params.")
        end
    catch e
        # JSON parse error already reported by check_config!
    end
end

# ── Greek auto-fix mode ──

"""
    fix_greek_stems!(filepath::String, code::String) -> Bool

Auto-fix transliterated Greek stems in source file. Returns true if changes were made.
"""
_identifier_start(c::Char) = isletter(c) || c == '_'
_identifier_continue(c::Char) = isletter(c) || isdigit(c) || c == '_'

function replace_identifier_references(code::String, replacements::Dict{String,String})::String
    isempty(replacements) && return code

    chars = collect(code)
    output = IOBuffer()
    index = 1
    state = :code
    block_comment_depth = 0

    while index <= length(chars)
        c = chars[index]
        next_c = index < length(chars) ? chars[index + 1] : '\0'
        next_2 = index + 1 < length(chars) ? chars[index + 2] : '\0'

        if state == :code
            if c == '#' && next_c == '='
                print(output, "#=")
                index += 2
                state = :block_comment
                block_comment_depth = 1
            elseif c == '#'
                print(output, c)
                index += 1
                state = :line_comment
            elseif c == '"' && next_c == '"' && next_2 == '"'
                print(output, "\"\"\"")
                index += 3
                state = :triple_string
            elseif c == '"'
                print(output, c)
                index += 1
                state = :string
            elseif c == '\''
                print(output, c)
                index += 1
                state = :char
            elseif _identifier_start(c)
                stop = index + 1
                while stop <= length(chars) && _identifier_continue(chars[stop])
                    stop += 1
                end
                token = String(chars[index:stop - 1])
                print(output, get(replacements, token, token))
                index = stop
            else
                print(output, c)
                index += 1
            end
        elseif state == :line_comment
            print(output, c)
            index += 1
            c == '\n' && (state = :code)
        elseif state == :block_comment
            if c == '#' && next_c == '='
                print(output, "#=")
                index += 2
                block_comment_depth += 1
            elseif c == '=' && next_c == '#'
                print(output, "=#")
                index += 2
                block_comment_depth -= 1
                block_comment_depth == 0 && (state = :code)
            else
                print(output, c)
                index += 1
            end
        elseif state == :triple_string
            if c == '"' && next_c == '"' && next_2 == '"'
                print(output, "\"\"\"")
                index += 3
                state = :code
            else
                print(output, c)
                index += 1
            end
        elseif state == :string || state == :char
            print(output, c)
            index += 1
            if c == '\\' && index <= length(chars)
                print(output, chars[index])
                index += 1
            elseif (state == :string && c == '"') || (state == :char && c == '\'')
                state = :code
            end
        end
    end

    return String(take!(output))
end

function fix_greek_stems!(filepath::String, code::String)::Bool
    replacements = Dict{String,String}()
    for line in split(code, "\n")
        for m in eachmatch(r"(?m)^\s*([\p{L}_][\p{L}0-9_]*)\s*=", line)
            lhs = m.captures[1]
            lhs_lower = lowercase(lhs)
            for stem in GREEK_STEMS
                stem_lower = lowercase(stem)
                if startswith(lhs_lower, stem_lower)
                    unicode_char = get(GREEK_STEM_MAP, stem_lower, nothing)
                    unicode_char === nothing && continue
                    new_lhs = replace(lhs, Regex("(?i)^$stem") => unicode_char)
                    new_lhs != lhs && (replacements[lhs] = new_lhs)
                    break
                end
            end
        end
    end

    isempty(replacements) && return false
    updated = replace_identifier_references(code, replacements)
    updated == code && return false

    open(filepath, "w") do io
        write(io, updated)
    end
    for lhs in sort(collect(keys(replacements)))
        println("  FIXED: $lhs -> $(replacements[lhs]) in $(basename(filepath))")
    end
    return true
end
const REQUIRED_DIRS = ["solves", "main"]
const REQUIRED_FILES_BASE = ["config.json"]

function check_source_files!(ec::ErrorCollector, scenario_dir::String)
    config_path = joinpath(scenario_dir, "config.json")
    isfile(config_path) || return
    config = try JSON.parsefile(config_path) catch; return end
    source_paths = get(config, "source_paths", Any[])
    source_paths isa AbstractVector || return

    project_root = abspath(scenario_dir)
    while dirname(project_root) != project_root && !isdir(joinpath(project_root, "sources"))
        project_root = dirname(project_root)
    end
    sources_dir = joinpath(project_root, "sources")
    isdir(sources_dir) || return add_error!(ec, "Missing shared sources/ directory at the repository root.")

    names = Dict{String,Int}()
    for (root, _, files) in walkdir(sources_dir), file in files
        key = lowercase(file)
        names[key] = get(names, key, 0) + 1
    end
    duplicates = sort([name for (name, count) in names if count > 1])
    isempty(duplicates) || add_error!(ec, "sources/ contains duplicate filenames: $(join(duplicates, ", ")).")

    for source_path in source_paths
        source_path isa AbstractString || continue
        normalized = replace(source_path, '\\' => '/')
        startswith(normalized, "sources/") || continue
        isfile(joinpath(project_root, split(normalized, '/')...)) ||
            add_error!(ec, "Source file not found: $normalized")
    end
end

function is_config_driven(scenario_dir::String)::Bool
    config_path = joinpath(scenario_dir, "config.json")
    !isfile(config_path) && return false
    try
        config = JSON.parsefile(config_path)
        return haskey(config, "params") && haskey(config, "questions") && haskey(config, "scenario_text")
    catch
        return false
    end
end

function count_canonical_subproblems(canonical_code::String)::Int
    return length(collect(eachmatch(r"function\s+(solve_\d+)\b", canonical_code)))
end

function check_structure!(ec::ErrorCollector, scenario_dir::String, all_files::Vector{String})
    # Config-driven scenarios don't need scenario_solver.jl
    config_driven = is_config_driven(scenario_dir)
    required_files = config_driven ? REQUIRED_FILES_BASE : [REQUIRED_FILES_BASE..., "scenario_solver.jl"]

    for f in required_files
        path = joinpath(scenario_dir, f)
        isfile(path) || add_error!(ec, "Missing required file: $f")
    end
    for d in REQUIRED_DIRS
        path = joinpath(scenario_dir, d)
        isdir(path) || add_warn!(ec, "Missing directory: $d (will be created on run)")
    end
    # Run config checks
    config_path = joinpath(scenario_dir, "config.json")
    check_config!(ec, config_path)
    check_source_files!(ec, scenario_dir)

    # Must have at least one file in solves/
    solve_files = filter(f -> occursin("/solves/", replace(f, '\\' => '/')) && endswith(f, ".jl"), all_files)
    isempty(solve_files) && add_error!(ec, "No solve files found in solves/ directory.")

    # Must have canonical.jl
    canonical_idx = findfirst(f -> endswith(replace(f, '\\' => '/'), "/solves/canonical.jl"), solve_files)
    canonical_idx === nothing && add_error!(ec, "Missing solves/canonical.jl — required.")

    # Must have trap files — min 3 for 2+ subproblems, min 1 for single subproblem
    trap_files = filter(f -> occursin("/trap_", replace(f, '\\' => '/')), solve_files)
    trap_count = length(trap_files)

    if canonical_idx !== nothing
        subproblem_count = count_canonical_subproblems(read(solve_files[canonical_idx], String))
        if subproblem_count >= 2
            trap_count < 3 && add_error!(ec, "Must have at least 3 trap files. Found $trap_count trap(s). Minimum 3 for scenarios with $subproblem_count subproblems.")
        else
            trap_count == 0 && add_error!(ec, "Must have at least 1 trap file. Found 0.")
            trap_count in 1:2 && add_warn!(ec, "Only $trap_count trap file(s). 3 traps ideal even for single-subproblem scenarios.")
        end
    end
end

# ── Trap upload count check ──

"""
    check_trap_upload_count!(ec::ErrorCollector, scenario_dir::String)

Verify that the number of trap files on disk matches the number of trap tabs
in the generated output (final_output.json). All defined traps must be included.
"""
function check_trap_upload_count!(ec::ErrorCollector, scenario_dir::String)
    solve_dir = joinpath(scenario_dir, "solves")
    isdir(solve_dir) || return
    disk_traps = filter(f -> startswith(f, "trap_") && endswith(f, ".jl"), readdir(solve_dir))
    disk_count = length(disk_traps)
    disk_count == 0 && return

    output_path = joinpath(scenario_dir, "main", "final_output.json")
    isfile(output_path) || return
    try
        output = JSON.parsefile(output_path)
        questions = get(output, "questions", [])
        isempty(questions) && return
        # Check max trap tabs across all questions (different questions may have
        # different numbers of distinct trap answers)
        output_trap_count = 0
        for q in questions
            tabs = get(q, "solution_tabs", [])
            q_trap_count = max(0, length(tabs) - 1)
            output_trap_count = max(output_trap_count, q_trap_count)
        end
        if disk_count > output_trap_count
            add_error!(ec, "Trap count mismatch: $disk_count trap file(s) on disk but only $output_trap_count trap(s) in output ($(basename(output_path))). All defined traps must be included in the output.")
        end
    catch e
        add_warn!(ec, "Could not parse $(basename(output_path)) for trap count check: $e")
    end
end

# ── Main ──
function collect_files(target::String)::Vector{String}
    if isfile(target) && endswith(target, ".jl")
        return [target]
    elseif isdir(target)
        jl_files = String[]
        for (root, _, filenames) in walkdir(target)
            for fname in filenames
                endswith(fname, ".jl") && push!(jl_files, joinpath(root, fname))
            end
        end
        return sort(jl_files)
    else
        error("Target not found: $target")
    end
end

function fail_collector!(all_errors::Vector{ErrorCollector})
    any_errors = false
    for ec in all_errors
        if !isempty(ec.errors) || !isempty(ec.warnings)
            println("=== ", ec.file, " ===")
            for err in ec.errors
                any_errors = true
                println("  ERROR: $err")
            end
            for warn in ec.warnings
                println("  WARN:  $warn")
            end
            println()
        end
    end
    any_errors && exit(1)
end

# ── Entry point ──
fix_mode = false
target = ""

if length(ARGS) == 1 && ARGS[1] in ("--help", "-h")
    println("Usage: julia julia_compat_check.jl [--fix] <scenario_dir>")
    println("Validates scenario structure and compliance with quiz-pipeline blueprint.")
    println("  --fix    Auto-fix transliterated Greek stems in source files")
    exit(0)
elseif length(ARGS) == 2 && ARGS[1] == "--fix"
    fix_mode = true
    target = ARGS[2]
elseif length(ARGS) == 1
    target = ARGS[1]
else
    println(stderr, "Usage: julia julia_compat_check.jl [--fix] <scenario_dir>")
    exit(2)
end
files = collect_files(target)
isempty(files) && error("No .jl files found in: $target")

all_collectors = ErrorCollector[]

# Structure check (only for scenario directories, not single files)
if isdir(target)
    struct_ec = ErrorCollector("(directory structure)")
    check_structure!(struct_ec, target, files)
    check_trap_upload_count!(struct_ec, target)
    (!isempty(struct_ec.errors) || !isempty(struct_ec.warnings)) && push!(all_collectors, struct_ec)
end

# Extract canonical solve function set for trap completeness checks
canonical_fns = String[]
for filepath in files
    if detect_role(filepath) == ROLE_SOLVE_FILE && occursin("/canonical.jl", replace(filepath, '\\' => '/'))
        global canonical_fns
        canonical_fns = extract_solve_functions(code_text(read(filepath, String)))
        break
    end
end

# Per-file checks
greek_fix_applied = false
solve_files_for_xval = String[]

for filepath in files
    raw_text = read(filepath, String)
    clean = code_text(raw_text)
    role = detect_role(filepath)
    ec = ErrorCollector(filepath)

    # Greek auto-fix: apply before checking so the fix is validated
    if fix_mode && role == ROLE_SOLVE_FILE
        if fix_greek_stems!(filepath, raw_text)
            global greek_fix_applied = true
            raw_text = read(filepath, String)
            clean = code_text(raw_text)
        end
    end

    check_universal!(ec, raw_text, clean, role)

    if role == ROLE_SOLVE_FILE
        push!(solve_files_for_xval, filepath)
        check_solve_file!(ec, clean, filepath)
        check_arithmetic_in_smartmath!(ec, clean, filepath)
        check_short_form_functions!(ec, clean, filepath)

        # Trap completeness: same solve_XX set as canonical
        if occursin("/trap_", replace(filepath, '\\' => '/'))
            check_trap_completeness!(ec, clean, canonical_fns, filepath)
            # Verify each solve_N has a mistake indicator
            trap_function_bodies = Dict(extract_function_bodies(clean))
            for fn_name in canonical_fns
                if haskey(trap_function_bodies, fn_name)
                    fn_body = trap_function_bodies[fn_name]
                    has_mistake_tag = occursin(r";\s*\"mistake:", fn_body) ||
                                      occursin(r"\"\s*mistake:", fn_body) ||
                                      occursin(r"incorrect", fn_body)
                    has_mistake_tag || add_warn!(ec, "$fn_name in trap file has no \"mistake:\" annotation or \"(incorrect)\" label. Each solve function in a trap must differ from canonical — add a mistake indicator.")
                end
            end
        end
    elseif role == ROLE_ORCHESTRATOR
        check_orchestrator!(ec, clean)
        check_orchestrator_arithmetic!(ec, clean)
    end

    if !isempty(ec.errors) || !isempty(ec.warnings)
        push!(all_collectors, ec)
    end
end

# Cross-validation: config params vs solve file usage
if isdir(target) && !isempty(solve_files_for_xval)
    xval_ec = ErrorCollector("(config cross-validation)")
    check_config_solve_cross_validation!(xval_ec, target, solve_files_for_xval)
    (!isempty(xval_ec.errors) || !isempty(xval_ec.warnings)) && push!(all_collectors, xval_ec)
end

fail_collector!(all_collectors)
if greek_fix_applied
    println("julia_compat_check: PASS with fixes ($(length(files)) files checked)")
else
    println("julia_compat_check: PASS ($(length(files)) files checked)")
end
