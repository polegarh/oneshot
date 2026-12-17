# AGENTS.md — Universal Agent Guide (Codex, OpenClaw, Grok, Cursor, etc.)

`oneshot` works with any multimodal AI agent alongside its Python CLI.

1. **Onboarding:** If `RUBRIC.md` does not exist yet, interview the user with [`QUESTIONNAIRE.md`](./QUESTIONNAIRE.md) to rank their photo axes and define their caption voice, then write `RUBRIC.md` (keeping the `verdict.json` schema from `RUBRIC.template.md`).
2. **Ranking:** Run `uv run oneshot prep --day latest`, review `<inbox>/.thumbs/`, check finalists at native resolution with `uv run oneshot detail <folder> <files>`, and write `<inbox>/verdict.json`.
3. **Queue & Drip:** `uv run oneshot enqueue` queues frames `>= 8.0`; `uv run oneshot setup-scheduler --hour 21` schedules the daily macOS `launchd` drip and preflight.

`RUBRIC.md` and `.env` are gitignored — keep personal credentials and rubrics local.
