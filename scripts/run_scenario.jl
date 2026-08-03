# Generic runner for config-driven scenarios.
include(joinpath(@__DIR__, "..", "references", "quiz_blueprint.jl"))

isempty(ARGS) && error("Usage: julia run_scenario.jl <scenario_dir> [--variant N]")
scenario_dir = abspath(ARGS[1])
run_from_config(scenario_dir)
