# Quiz Pipeline Flow

## 1. Isolate the Current Run

Use only the source supplied for the current invocation. Do not inspect or
refer to any previous run, including existing Scenario directories, generated
JSON, Julia solve files, logs, reports, caches, or Supabase records.

Create a new empty `scenarios/{slug}/` directory. If that path already exists,
choose a different slug without opening or reading the existing directory. Do
not search for similar problems or borrow prior wording, values, equations,
traps, answers, or code. Dependencies between Questions inside the current
solve execution are allowed.

## 2. Preserve the Source

Store source files once in the repository-level `sources/` directory:

- Image or PDF: preserve the original file.
- URL or text prompt: save it as a `.txt` or `.md` file.

List every source in `config.json.source_paths`. Keep `image_path` only for a
renderable Scenario image.

## 3. Scaffold

```bash
python $SKILL_DIR/scripts/scenario_authoring.py init scenarios/{slug} \
  --title "Scenario title" --topic psad_structural \
  --difficulty medium --questions 2
```

The scaffold creates `config.json`, the canonical solve, the required trap
files, and `main/`.

## 4. Author

Edit only:

```text
config.json
solves/canonical.jl
solves/trap_*.jl
```

Use `references/templates.md`. Keep the canonical and every trap aligned to the
same Question count. Each trap represents one plausible Student error and must
produce a distinct answer for every Question.

Derive all authored content from the current source and engineering principles.
Do not use historical runs as examples, comparisons, or validation evidence.

## 5. Publish

```bash
python $SKILL_DIR/scripts/check_and_upload.py \
  --run-dir scenarios/{slug}/main/final_output.json
```

This command performs the complete flow:

```text
config validation -> Julia source validation -> solve -> variants
-> JSON validation -> Supabase upsert
```

The upsert may match a row by the current source hash. Do not read or adapt that
row during authoring.

Fix the reported file and rerun the same command when it fails.

For validation without database writes:

```bash
python $SKILL_DIR/scripts/check_and_upload.py \
  --run-dir scenarios/{slug}/main/final_output.json --dry-run
```

`--variant N` controls variant count. The default is five.

The output contains a wrapped `scenario`, Questions with four unique choices,
and canonical/trap `solution_tabs`.

## Figure Publication

Quiz publication does not create WebGL figure data. After the quiz is
published, use `scenario-figure-publisher` to patch figures into the existing
Supabase rows.
