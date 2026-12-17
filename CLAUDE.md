# CLAUDE.md — Instructions for Claude Code

`oneshot` (One Shot At A Time) ranks a day's photos against your personal taste in `RUBRIC.md`, lets you approve the queue, and drips one post a day to Instagram automatically.

## First-Time User Onboarding

If `RUBRIC.md` is missing or still contains `{{...}}` placeholders:
1. Walk the user through [`QUESTIONNAIRE.md`](./QUESTIONNAIRE.md) conversationally (2–3 questions at a time).
2. Have them rank the photo axes (1–5), describe their house style and light/tone taste, and define their caption voice + banned clichés.
3. Write their personalized `RUBRIC.md` (preserving the exact `verdict.json` schema from `RUBRIC.template.md`).
4. Guide them to run `uv run oneshot init` to create the inbox folder and `.env`.

## Daily Ranking Flow (Two-Stage)

1. Read `RUBRIC.md` completely.
2. **Stage 1 (coarse pass):** View every thumbnail in `<inbox>/.thumbs/` and pick the ~5 strongest finalists.
3. **Stage 2 (sharpness gate):** Run `uv run oneshot detail <folder> <finalist-files>` and inspect both the full frame and native-resolution `.crop.jpg` before choosing the winner and queue entries (`score >= 8.0`).
4. Write `<inbox>/verdict.json` matching the schema in `RUBRIC.md` (including captions in the user's voice, `near_dupe_of:<file>` flags, and optional `"set": "<slug>"` carousels).

## Privacy

Never commit `RUBRIC.md`, `.env`, `.mcp.json`, or personal photos.
