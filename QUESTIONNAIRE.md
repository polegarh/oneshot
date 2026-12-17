# Taste & Caption Voice Questionnaire

> **For AI Agents (Claude Code, OpenAI Codex, OpenClaw, Grok, Cursor, etc.):**
> If `RUBRIC.md` does not exist yet (or still has `{{...}}` placeholders), walk the user through these questions conversationally (2–3 at a time). Use their answers to write a personalized `RUBRIC.md` based on `RUBRIC.template.md`, keeping the `verdict.json` schema intact.
>
> **For Humans (CLI):**
> Run the interactive terminal version any time:
> ```bash
> python3 scripts/setup_rubric.py
> ```

---

## 1. Your Account & House Style

1. **What's your Instagram handle (or project name)?** (e.g., `@your_handle`)
2. **In 1–2 sentences, what is this account actually for?**
   - Examples: *"A daily travelogue — the best frame puts you somewhere and tells you what's happening."* / *"Raw, unstaged everyday life."* / *"Quiet urban light and geometry."*

## 2. Rank What Matters Most in a Photo (1–5)

Rate each axis from **1 (don't care)** to **5 (most important)**, and add any custom axis of your own:

| Axis | Rating (1–5) |
|---|---|
| **Sense of place & story** (puts you somewhere, documentary feel) | |
| **People & life** (real human moments vs. empty scenery) | |
| **Character & color** (bold subjects, murals, signs, vivid detail) | |
| **Depth & composition** (foreground → subject → background, framing) | |
| **Light & tone** (golden hour, shadows, filmic grain vs. crisp light) | |
| **Feeling / mood** (atmosphere, humor, energy) | |

3. **Light & tone preference:** What look do you gravitate toward? (e.g., warm and filmic, moody high-contrast, clean and bright)
4. **Near-dupe tiebreaker:** When two takes of the same moment tie, how should it break the tie? (e.g., prefer horizontal for scenery, vertical for portraits)

## 3. Your Caption Voice

5. **How should captions sound?** (e.g., dry and brief, warm and conversational, poetic and minimal, just location + date)
6. **What clichés or styles should be banned?** (e.g., no pun spam, no "vibes", no inspirational quotes, max 1 emoji, no hashtags)
7. **2–4 example captions you actually like** as calibration.

## 4. Inbox & Schedule

8. **Photo inbox folder** (default `~/oneshot-photos` — keep it outside Desktop/Documents/Downloads on macOS).
9. **Daily post hour** (default `21`, i.e. 9 PM local time).

---

## Next Steps After Generating `RUBRIC.md`

1. Save `RUBRIC.md` in the repo root (gitignored so your personal taste stays local).
2. Run `uv run oneshot init` to create the inbox folder and `.env`.
3. Dry-run for a week (`uv run oneshot prep --day latest` → rank → tune `RUBRIC.md` whenever it picks a frame you wouldn't).
