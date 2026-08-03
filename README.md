# quiz-pipeline skill

Codex/Claude skill that turns an engineering problem into a Supabase quiz:
Unitful Julia solutions, LaTeX-rendered calculations, trap distractors,
validation, and publication.

## Install

Clone this repository into your agent's skills directory (or symlink it):

```bash
git clone https://github.com/pihuts/quiz-pipeline-skill.git ~/.agents/skills/quiz-pipeline
```

For Codex, skills under `~/.codex/skills/` are also supported.

## Requirements

- Julia with `Unitful.jl`, `StructuralUnits.jl`, `Handcalcs.jl`, and
  `@smartmath` support
- Python 3 with `dotenv` and `supabase` clients
- `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` (or `SUPABASE_KEY`)
  environment variables for publication

## Usage

Invoke the skill, then scaffold and publish from the repository root:

```bash
python $SKILL_DIR/scripts/scenario_authoring.py init scenarios/{slug} \
  --title "Scenario title" --topic psad_structural \
  --difficulty medium --questions 2

python $SKILL_DIR/scripts/check_and_upload.py \
  --run-dir scenarios/{slug}/main/final_output.json
```

Use `--dry-run` to validate without writing to Supabase.

See `references/pipeline-phases.md` and `references/templates.md` for the full
authoring flow and file templates.
