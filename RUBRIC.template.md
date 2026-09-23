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

Near-dupes still get killed. Several frames of one moment make a boring carousel,
so flag them `near_dupe_of:<best file>` exactly as before and only the best one
survives.

## Sets — the carousel

A **set** is several photos that look unrelated but share one idea, posted
together with a caption that ties them up. That is the whole point of the format:
not more frames, *better* frames that add up to something a single photo cannot say.

Put a `"set": "<short-slug>"` on each frame that belongs to one. Same slug, same
post. Up to 10 frames.

**Good sets** are one idea running through different subjects, places and light:
- Five different hats on five different people. *Vail decided Oktoberfest is a hat contest.*
- The same dog turning up all day in other people's photos.
- Everyone who fully committed to the costume, shot hours and miles apart.

**A set can also be a sequence** when the frames earn it: a setup and a payoff.
Two steins held up, then two steins to the face. That works because the second
frame *changes* something. Four takes of the same toast do not — that is a
near-dupe cluster wearing a carousel as a disguise.

**Bad sets, and these are the trap:**
- Four frames of one moment. Repetitive. Flag them `near_dupe_of` instead.
- A set made to use up good frames. A set needs an idea, not a leftovers bin.
- Anything you would describe as "more photos from the same thing".

**The test:** if you cannot write the tying caption, it is not a set. Post the
best frame on its own and move on. A strong single beats a weak carousel every time.

**Order matters and you control it.** List a set's frames in the order they should
be swiped. The first one is the cover — the only frame that shows in the feed, so
it has to earn the tap. For a sequence, list them in the order they happened.

## Carousel captions — the ringmaster voice

A set gets one caption for the whole post, written in a different voice from the
single-photo captions. Put it on the set's **first** frame as `carousel_caption`.

You are the ringmaster, teasing the crowd about what is coming. Playful, silly,
funny. A short paragraph — two or three sentences.

- **Tie the frames together.** Name the thread, do not narrate the pictures. The
  caption is the reason these particular photos are one post.
- **Tease the swipe.** Build a little anticipation, then get out of the way.
- Never list or describe the individual frames. The viewer can see them.
- Silly is the point. A single-photo caption can be quiet and serious. This one
  should not be.
- One paragraph. Instagram collapses line breaks, and anything past 2200
  characters is cut off.

Good: *"Vail has decided Oktoberfest is a hat contest and nobody told the judges.
Five entrants, no rules, one clear loser. Swipe and pick a side."*

Bad: *"A series of photos of people wearing hats at Oktoberfest in Vail."* That
describes the frames instead of giving them a reason to be together.

If a set has no `carousel_caption` the post falls back to the cover frame's own
caption and `oneshot enqueue` prints a warning. It will not fail, it will just be
less fun than it should be.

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
    {"file": "DSCF0453.JPG", "score": 8.4, "caption": "its own caption"},
    {"file": "DSCF0460.JPG", "score": 8.6, "caption": "its own caption", "set": "hats",
     "carousel_caption": "ringmaster paragraph, on the set's FIRST frame only"},
    {"file": "DSCF0471.JPG", "score": 8.3, "caption": "its own caption", "set": "hats"},
    {"file": "DSCF0488.JPG", "score": 8.5, "caption": "its own caption", "set": "hats"}
  ]
}
```

- `file` is the JPEG filename (matches the original, not the thumb path).
- `set` groups frames into one carousel post, in the order you list them; the
  first is the cover. `carousel_caption` goes on that first frame only.
- `near_dupe_of` (or a `near_dupe_of:<file>` entry in `flags`) still means
  redundant — keep the best, drop the rest. It is not a set.
- JSON only, no markdown fences, no preamble.
- **Iterate on this file whenever a pick disagrees with you. That's the whole game.**
