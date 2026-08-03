---
name: quiz-pipeline
description: "Engineering problem to Supabase quiz with Julia-rendered solutions and trap distractors."
platforms: [linux, win32]
---

# Quiz Pipeline

Create a Scenario from an engineering problem, solve it with Unitful Julia,
generate trap choices, validate the complete output, and upsert it to Supabase.

## Run Isolation

Author every Scenario only from the source supplied for the current invocation.
Never inspect, mention, compare with, copy from, or infer from previous runs,
including other Scenario directories, generated outputs, solver files, logs,
reports, cached artifacts, or existing Supabase rows.

- Use a new empty `scenarios/{slug}/` directory for every invocation.
- If the target directory already exists, choose a new slug; do not read it.
- Do not search the repository or database for similar completed problems.
- Do not use previous answers, parameters, wording, traps, or implementation as
  examples or validation evidence.
- Current-run files may refer to earlier Questions in the same solve execution.
- Publication may upsert by the current source hash, but authoring must not read
  or adapt the matched database record.

## Scenario Structure

```text
scenarios/{slug}/
|-- config.json
|-- solves/
|   |-- canonical.jl
|   `-- trap_*.jl
`-- main/
```

`quiz_blueprint.jl` owns normalization, validation, trap discovery, variants,
choice construction, solution tabs, and JSON assembly. Scenario files contain
only Scenario data and engineering calculations.

## Workflow

1. Start from only the source supplied in the current invocation.
2. Preserve source files in the repository-level `sources/` directory.
3. Scaffold the Scenario:

```bash
python $SKILL_DIR/scripts/scenario_authoring.py init scenarios/{slug} \
  --title "Scenario title" --topic psad_structural \
  --difficulty medium --questions 2
```

4. Edit `config.json`, `solves/canonical.jl`, and `solves/trap_*.jl` using
   `references/templates.md`.
5. Publish:

```bash
python $SKILL_DIR/scripts/check_and_upload.py \
  --run-dir scenarios/{slug}/main/final_output.json
```

The publish command validates config and Julia source, runs the solver, creates
five variants, validates JSON, and upserts the Scenario and Questions. Any
failure stops publication and prints the file-specific correction.

Use `--dry-run` for the same complete flow without Supabase writes. Use
`--variant N` to change the variant count.

## Required Content

- `scenario_text` uses `{param_name}` placeholders.
- `source_paths` lists one or more repository-relative `sources/...` files.
- Every Question has one canonical `solve_N`.
- Every trap file implements the same `solve_N` set with distinct answers.
- Use `entity_params` when names, objects, materials, colors, or locations can vary.
- Keep all engineering values Unitful through the solve.
- Figures are published separately with `scenario-figure-publisher`.

## References

| File | Purpose |
|------|---------|
| `references/pipeline-phases.md` | Concise end-to-end authoring flow |
| `references/templates.md` | Config, canonical solve, and trap solve templates |
| `references/quiz_blueprint.jl` | Shared solver implementation |
| `scripts/scenario_authoring.py` | Scenario scaffold |
| `scripts/check_and_upload.py` | Complete validation, solve, and publish command |
