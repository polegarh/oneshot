#!/usr/bin/env python3
"""
setup_rubric.py — Interactive taste & caption voice questionnaire for oneshot.

Asks about your account style, lets you rank the photography axes (1-5), and
captures your caption voice + banned clichés, then writes `RUBRIC.md` while
preserving the verdict.json schema from `RUBRIC.template.md`.

Usage: python3 scripts/setup_rubric.py [--output RUBRIC.md]
"""

from __future__ import annotations

import argparse
from pathlib import Path

AXES = [
    ("Sense of place & story", "Does the frame put you somewhere and show what's happening?", 5),
    ("People & life", "A real human moment — a portrait, a crowd, someone moving through the scene.", 4),
    ("Character & color", "Vivid, characterful detail — murals, signs, a bold subject, strong color.", 4),
    ("Depth & composition", "Foreground -> subject -> background; real use of the frame.", 4),
    ("Light & tone", "The quality of light and color you love.", 5),
    ("Feeling & mood", "Atmosphere, energy, or humor in service of the scene.", 3),
]


def prompt_str(question: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    val = input(f"{question}{suffix}: ").strip()
    return val if val else default


def prompt_int(question: str, default: int, min_val: int = 1, max_val: int = 5) -> int:
    while True:
        raw = prompt_str(question, str(default))
        try:
            n = int(raw)
            if min_val <= n <= max_val:
                return n
        except ValueError:
            pass
        print(f"  Please enter a number between {min_val} and {max_val}.")


def extract_schema_tail(template_path: Path) -> str:
    if not template_path.exists():
        return ""
    text = template_path.read_text(encoding="utf-8")
    for marker in ("## The queue", "## Sets", "## Output"):
        idx = text.find(marker)
        if idx != -1:
            return "\n" + text[idx:].strip() + "\n"
    return ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Interactive taste questionnaire for oneshot")
    parser.add_argument("--output", default="RUBRIC.md", help="Output rubric path (default: RUBRIC.md)")
    args = parser.parse_args()

    print("\n" + "=" * 60)
    print("  One Shot At A Time — Taste & Caption Setup")
    print("=" * 60)

    handle = prompt_str("\n1. Instagram handle (or project name)", "@my_photo_log")
    house_style = prompt_str(
        "2. In 1-2 sentences, what is this account for?",
        "A daily photo journal — the best frame puts you somewhere and feels alive.",
    )

    print("\n3. Rate how important each photo axis is to you (1 = low, 5 = top priority):")
    scored = [(name, desc, prompt_int(f"   {name} (1-5)", default, 1, 5)) for name, desc, default in AXES]
    ranked = sorted(scored, key=lambda x: -x[2])

    light_pref = prompt_str("\n4. Light & tone you gravitate toward", "Warm, natural light with real shadows")
    tiebreaker = prompt_str("5. Near-duplicate tiebreaker", "Prefer horizontal for scenery, vertical for portraits")

    print("\n6. Caption voice:")
    caption_voice = prompt_str("   Describe your caption style", "Short, dry, one specific real detail")
    banned = prompt_str("   Clichés to ban", "No pun spam, no 'vibes', no inspirational quotes, max 1 emoji")
    ex_raw = prompt_str("   1-3 example captions separated by | (optional)", "")
    examples = [x.strip() for x in ex_raw.split("|") if x.strip()]

    root = Path(__file__).resolve().parent.parent
    tail = extract_schema_tail(root / "RUBRIC.template.md")

    lines = [
        f"# Ranking Rubric — {handle}",
        "",
        "## Task",
        "",
        "You're given a folder of downscaled JPEG thumbnails (from `oneshot prep`), one per frame.",
        f"Look at every frame, pick the single best one for **{handle}**, write a caption, and explain the pick.",
        "Write the result to `verdict.json` (schema below).",
        "",
        "## House style — the lens for everything",
        "",
        f"> {house_style}",
        "",
        "## The axes (ordered by your priority)",
        "",
    ]
    for i, (name, desc, rating) in enumerate(ranked, 1):
        extra = f" Preference: {light_pref}" if name == "Light & tone" and light_pref else ""
        lines.append(f"{i}. **{name}** *(priority {rating}/5)* — {desc}{extra}")

    lines += [
        "",
        "**Flatter the people.** These are real friends and family who see what's posted.",
        "Demote any frame where a recognizable person looks unflattering. When unsure, don't post it.",
        "",
        "## The pick is two stages",
        "",
        "1. **Stage 1 — coarse pass (all frames, thumbnails):** Score every frame on the axes above and pick the ~5 strongest finalists.",
        "2. **Stage 2 — sharpness gate (finalists only):** Run `oneshot detail <folder> <files>` and inspect each finalist's full frame AND native-resolution `.crop.jpg`.",
        "",
        "## The gate",
        "",
        "Where sharpness is the point (scenery, architecture, static portraits, detail shots), the shot must be tack-sharp on the subject.",
        "Exceptions: intentional motion blur, shallow depth of field, or candid emotional moments where slight softness reads as alive.",
        "",
        "## Rules",
        "",
        f"- **Near-duplicate suppression:** Keep only the best frame of a burst and flag the rest `near_dupe_of:<file>`. Tiebreaker: {tiebreaker}",
        "- **Have an opinion:** If nothing clears the bar (>= 8.0), say so. A skip day is a valid outcome.",
        f"- **Caption voice:** {caption_voice}",
        f"- **Banned clichés:** {banned}",
    ]
    if examples:
        lines.append("- **Example captions to match:**")
        for ex in examples:
            lines.append(f"  - *\"{ex}\"*")
    lines.append("- **Explain the winner in one honest sentence** — name the deciding axis and why it beat the runner-up.")
    lines.append(tail)

    out_path = Path(args.output)
    out_path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    print(f"\nSaved your personal rubric -> {out_path}")
    print("Next: `uv run oneshot init` then `uv run oneshot prep --day latest`\n")


if __name__ == "__main__":
    main()
