# Ranking rubric — TEMPLATE

Copy this to `RUBRIC.md` and make it yours. This is the product: it encodes YOUR
taste and YOUR caption voice, and it's what Claude Code follows to pick the daily
photo. The framework below is generic; the parts in **{{curly braces}}** are for
you to fill in, and you should rewrite the axes and examples to match how you see.

## Task

You're given a folder of downscaled JPEG thumbnails (from `oneshot prep`), one per
frame. Look at every frame, pick the single best one for the account
**{{@your_handle}}**, write a caption, and explain the pick. Write the result to
`verdict.json` (schema at the bottom).

## House style — the lens for everything

Describe your account in a sentence or two. What is it *for*? What should a viewer
feel or learn from a post? Everything below is judged through this.

> {{e.g. "A daily travelogue — the best frame puts you somewhere and tells you
> what's happening." Or "raw, unstaged everyday life." Or "minimalist urban
> geometry." Rewrite this to be yours.}}

## The axes (weigh in roughly this priority)

Tune these to your taste — reorder them, cut them, add your own. A starting set:

1. **Sense of place & story.** Does the frame put you somewhere and show what's
   happening? An establishing/documentary frame that captures a whole scene.
2. **People & life.** A real human moment — a portrait, a crowd, someone moving
   through the scene — usually beats an empty frame. *(Decide how much you weight
   people vs. pure scenery — this is a core taste call.)*
3. **Character & color.** Vivid, characterful detail — murals, signs, a bold
   subject, strong color. A striking subject can carry a frame on its own.
4. **Depth & composition.** Foreground → subject → background; real use of the
   frame; the place framed by the scene.
5. **Light & tone.** The quality of light and color you like. Define it: warm and
   filmic? Cool and clean? Grain as character, or clinical sharpness?
6. **Feeling.** Mood or fun, in service of the scene.

**Flatter the people.** These are real friends and family who see what's posted.
Demote any frame where a recognizable person looks unflattering. When a person is
the subject, prefer the most flattering take; when unsure, don't post it.

## The pick is two stages

You're looking at small ~768px thumbnails — big enough to judge feeling and
composition, **too small to judge sharpness.**

**Stage 1 — coarse pass (all frames, thumbnails).** Score every frame on the axes
and pick the ~5 strongest finalists. Don't try to judge fine focus yet.

**Stage 2 — quality gate (finalists only).** Run `oneshot detail <folder> <files>`
and inspect each finalist's full frame AND its native-resolution `.crop.jpg`. The
winner is the best-feeling frame that *passes the gate below.*

## The gate

**Where sharpness is the point, the shot must be tack-sharp on the subject** —
scenery, architecture, static portraits, detail shots. Soft where it should be
sharp = out. Two exceptions: **intentional blur** (deliberate motion, shallow
depth of field), and **candid emotional moments** (a hug, a laugh) where slight
softness reads as alive, not a defect.

## Rules

- **Near-duplicate suppression.** Bursts happen. If several frames are the same
  moment, keep only the best one and flag the rest `near_dupe_of:<file>`. When
  near-dupes tie, {{state your tiebreaker — e.g. prefer horizontal for no-people
  frames}}.
- **Have an opinion.** If nothing clears the bar, say so — a low-confidence day is
  a valid outcome. The human still decides.
- **Caption — define your voice.** This is half the product. Pick a register and
  commit to it. Write 2–4 example captions you love as calibration, and list the
  clichés you never want to see.
  > {{e.g. "Dry, sarcastic, one specific real detail, no inspirational nonsense.
  > Banned: pun spam, 'vibes', 'main character energy', >2 emoji." Then paste a
  > few of YOUR best lines here as the bar to hit.}}
- **Explain the winner in one honest sentence** — name the deciding axis and why
  it beat the runner-up.

## The queue (drip pipeline)

The account posts one photo/day automatically. On the day you dump photos you rate
everything and fill the **`queue`** array with every frame scoring **≥ 8.0**, each
with **its own caption in your voice**. Captions are written HERE (the scheduler
can't write them). Then `oneshot enqueue` moves them into the queue; the scheduler
drips the oldest one each day.

Frames of the same moment do **not** get killed any more — they get posted
together. Flag them `near_dupe_of:<best file>` exactly as before; enqueue now
gathers each flagged cluster into one **carousel** post (best frame first, up to
10 frames) instead of throwing the rest away. One frame in a cluster is still a
plain single post, unchanged.

## Carousel captions — the ringmaster voice

A cluster needs one caption for the whole post, and it is written in a different
voice from the single-photo captions. Put it on the cluster's best frame as
**`carousel_caption`**.

You are the ringmaster of the orchestra, teasing the crowd about what is coming.
Playful, silly, funny. A short paragraph — two or three sentences.

- **Tease the sequence, do not narrate it.** Set up what the viewer is about to
  swipe through. Never list or describe the individual frames; they can see them.
- Build a little anticipation, then get out of the way.
- Silly is the point. A single-photo caption can be quiet and serious. This one
  should not be.
- One paragraph. Instagram collapses line breaks anyway, and anything past 2200
  characters is cut off.

Good: *"Four attempts at the same pigeon. The pigeon won three of them. Swipe
responsibly."*

Bad: *"A series of photos of a pigeon on a railing, taken in the afternoon light."*
That is a caption describing frames, not a ringmaster selling a show.

If a cluster has no `carousel_caption`, the post falls back to the cover frame's
own caption and `oneshot enqueue` prints a warning. It will not fail — it will
just be less fun than it should be.

## Output — write this exact JSON to `verdict.json`

```json
{
  "ranked": [
    {"file": "DSCF0453.JPG", "score": 8.4, "one_line": "why it works or doesn't", "flags": ["near_dupe_of:DSCF0454.JPG"]}
  ],
  "winner": "DSCF0453.JPG",
  "caption": "the caption text",
  "reasoning": "one sentence on why the winner beat the runner-up",
  "queue": [
    {"file": "DSCF0453.JPG", "score": 8.4, "caption": "its own caption",
     "carousel_caption": "ringmaster paragraph, only on the best frame of a cluster"},
    {"file": "DSCF0454.JPG", "score": 8.1, "caption": "its own caption",
     "near_dupe_of": "DSCF0453.JPG"}
  ]
}
```

- `file` is the JPEG filename (matches the original, not the thumb path).
- `near_dupe_of` (or a `near_dupe_of:<file>` entry in `flags`) groups frames into
  one carousel post. `carousel_caption` goes on the cluster's best frame only.
- JSON only, no markdown fences, no preamble.
- **Iterate on this file whenever a pick disagrees with you. That's the whole game.**
