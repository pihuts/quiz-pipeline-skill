# Scenario Templates

These templates are the only reusable authoring examples. Do not inspect or
refer to previous run directories, outputs, logs, database rows, or generated
solver files. Populate each template only from the source supplied for the
current invocation and independent engineering reasoning.

Use the scaffold before editing:

```bash
python $SKILL_DIR/scripts/scenario_authoring.py init scenarios/{slug} \
  --title "Scenario title" --topic psad_structural \
  --difficulty medium --questions 2
```

## Config

```json
{
  "title": "Rectangular Flood Gate",
  "topic": "hpge_fluid_mechanics",
  "difficulty": "medium",
  "image_path": "problems/flood-gate.png",
  "source_paths": ["sources/fluid-mechanics-sheet.pdf"],
  "precision": 2,
  "params": {
    "b": {
      "unit": "m",
      "check": "positive",
      "default": 2.0,
      "range": [1.5, 3.0, 0.25]
    },
    "h": {
      "unit": "m",
      "check": "positive",
      "default": 3.0,
      "range": [2.0, 4.0, 0.25]
    },
    "gamma_w": {
      "unit": "kN/m^3",
      "check": "positive",
      "default": 9.81
    }
  },
  "questions": [
    "Determine the hydrostatic force on the gate.",
    "Determine the center of pressure depth."
  ],
  "scenario_text": "A rectangular gate is {b} m wide and {h} m tall. Water has unit weight {gamma_w} kN/m^3.",
  "entity_params": {}
}
```

Each numeric parameter has `unit`, `check`, and `default`. Add `range` when the
parameter varies. Available checks are `positive`, `nonneg`, `nonzero`,
`fraction`, and `none`.

`scenario_text` uses `{key}` placeholders matching `params`. Put swappable
strings in `entity_params`.

## Unitful Reference

Use these symbols in config `unit` fields and Julia `u"..."` expressions:

| Quantity | Symbols |
|---|---|
| Length | `mm`, `cm`, `m`, `km`, `inch`, `ft`, `yd`, `mi` |
| Area / volume | `mm^2`, `cm^2`, `m^2`, `ft^2`, `m^3`, `ft^3`, `L` |
| Mass | `g`, `kg`, `lb`, `slug` |
| Time | `s`, `minute`, `hr`, `d`, `yr` |
| Force | `N`, `kN`, `MN`, `lbf` |
| Pressure / stress | `Pa`, `kPa`, `MPa`, `GPa`, `psi`, `ksi`, `bar`, `atm` |
| Energy / power | `J`, `kJ`, `btu`, `W`, `kW` |
| Temperature | `K`, `°C`, `°F`, `Ra` |
| Angle / frequency | `°`, `rad`, `Hz`, `rpm` |
| Dimensionless | `m/m` |

Compound units use normal Unitful syntax, such as `kN/m`, `kg/m^3`,
`kN/m^3`, `N*m`, and `m/s^2`.

## Canonical Solve

```julia
@solve_file "Solution" nothing begin

function solve_1(params)
    b = params["b"]
    h = params["h"]
    γ_w = params["gamma_w"]
    steps = []

    @smartmath steps "Given parameters" type="parameters" begin
        b ; "gate width" ;
        h ; "gate height" ;
        γ_w ; "water unit weight" ;
    end

    @smartmath steps "Hydrostatic force" type="result" begin
        A = b * h |> u"m^2" ; "gate area" ;
        F = γ_w * A |> u"kN" ; "hydrostatic force" ;
    end

    computed = Dict(:A => A, :F => F)
    return (answer=F, steps=steps, computed=computed)
end

function solve_2(params)
    _, prior_steps, prior = solve_1(params)
    h = params["h"]
    F = prior[:F]
    steps = []

    @smartmath steps "Given parameters" type="parameters" begin
        h ; "gate height" ;
        F ; "hydrostatic force" ;
    end
    merge_steps!(steps, prior_steps)

    @smartmath steps "Center of pressure" type="result" begin
        y_cp = 2 * h / 3 |> u"m" ; "center of pressure depth" ;
    end

    computed = merge(prior, Dict(:y_cp => y_cp))
    return (answer=y_cp, steps=steps, computed=computed)
end

end
```

Warnings embedded in this template:

- Extract values from `params` before `@smartmath`.
- Put engineering arithmetic inside `@smartmath` and pipe results to a unit.
- Every solve has a parameters step and a result step.
- Return `(answer, steps, computed)`.
- Chain Questions through the same file's solve and `merge_steps!`.
- Use Unicode symbols for Greek variables, such as `γ_w`.

## Trap Solve

```julia
@solve_file "Used Half the Area" "The Student used half of the gate area." begin

function solve_1(params)
    b = params["b"]
    h = params["h"]
    γ_w = params["gamma_w"]
    steps = []

    @smartmath steps "Given parameters (incorrect)" type="parameters" begin
        b ; "gate width" ;
        h ; "gate height" ;
        γ_w ; "water unit weight" ;
    end

    @smartmath steps "Hydrostatic force (incorrect)" type="result" begin
        A = b * h / 2 |> u"m^2" ; "mistake: used half the gate area" ;
        F = γ_w * A |> u"kN" ; "incorrect hydrostatic force" ;
    end

    computed = Dict(:A => A, :F => F)
    return (answer=F, steps=steps, computed=computed)
end

function solve_2(params)
    _, prior_steps, prior = solve_1(params)
    h = params["h"]
    F = prior[:F]
    steps = []

    @smartmath steps "Given parameters (incorrect)" type="parameters" begin
        h ; "gate height" ;
        F ; "incorrect hydrostatic force" ;
    end
    merge_steps!(steps, prior_steps)

    @smartmath steps "Center of pressure (incorrect)" type="result" begin
        y_cp = h / 2 |> u"m" ; "mistake: used the centroid depth" ;
    end

    computed = merge(prior, Dict(:y_cp => y_cp))
    return (answer=y_cp, steps=steps, computed=computed)
end

end
```

Every trap file:

- Implements the same `solve_N` functions as canonical.
- Is self-contained.
- Names and explains one plausible mistake.
- Marks incorrect steps with `mistake:` or `(incorrect)`.
- Produces an answer distinct from canonical for every Question.

The publish command reports any remaining contract or Unitful violation with
the file that needs correction.
