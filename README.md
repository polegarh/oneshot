# One Shot At A Time

Post **one photo a day** to an Instagram account, chosen for quality — not clicks —
and published automatically, so you never open the app. An AI (Claude Code, Codex,
OpenClaw, Grok, or any vision-capable agent running locally) ranks each batch of
photos against **your** taste, you approve the good ones once, and a nightly job
drips them out one at a time.

- **Read the backstory:** [One Shot at a Time (Substack)](https://olegpuchkov.substack.com/p/one-shot-at-a-time) — why I handed the choosing to a machine so I could stop curating a highlight reel and just take pictures.
- **See it running live:** [`@_life_on_fujifilm_`](https://www.instagram.com/_life_on_fujifilm_/) — 40+ posts picked, captioned, matted, and dripped automatically from a Fujifilm X100VI.

### A few real posts it picked & captioned

| [![Scaffolding car](./docs/examples/scaffolding-car.jpg)](https://www.instagram.com/p/DbuLeoHoPPS/) | [![Park Avenue](./docs/examples/park-ave.jpg)](https://www.instagram.com/p/DcHz9BPiVaZ/) | [![New Jersey skyline](./docs/examples/nj-skyline.jpg)](https://www.instagram.com/p/DdK1MtgmzzO/) |
|---|---|---|
| *"$150k and it still has to park under scaffolding like the rest of us."* ([post](https://www.instagram.com/p/DbuLeoHoPPS/)) | *"The one morning a year Park Avenue is open to people who don't live on it."* ([post](https://www.instagram.com/p/DcHz9BPiVaZ/)) | *"New Jersey catches a lot of hate for a place that gets to look at this every single night."* ([post](https://www.instagram.com/p/DdK1MtgmzzO/)) |

**No Anthropic API key, no cloud.** The judgment lives in `RUBRIC.md` (your taste
and caption voice, which you tune over time). This repo is the deterministic plumbing
around it: thumbnails, native-resolution sharpness crops, a white-matte image pipeline,
carousels, the queue, and the scheduler.

> Getting started on **your own** account takes ~10 minutes. Everything account-
> specific (photos folder, rubric, Instagram creds, schedule) is configurable.

---

## 1. Install (once)

Needs [`uv`](https://docs.astral.sh/uv/) and Python 3.12.

```bash
git clone https://github.com/polegarh/oneshot.git && cd oneshot
uv venv --python 3.12
uv pip install -e ".[dev]"
uv run pytest -q          # sanity check — all green, no network or creds needed
```

Every command below runs with `uv run …`.

## 2. Build your taste rubric & start your account

Two easy ways to set up your own `RUBRIC.md` (gitignored so your taste stays local):

- **With an AI agent (Claude Code, Codex, OpenClaw, Grok, Cursor):** open this repo and say:
  > *"Walk me through QUESTIONNAIRE.md to build my personal RUBRIC.md."*
- **From the terminal:**
  ```bash
  python3 scripts/setup_rubric.py
  ```

Then initialize your inbox folder (`~/oneshot-photos` by default) and `.env`:

```bash
uv run oneshot init
```

- **`.env`** — your Instagram credentials (see §5).
- **`RUBRIC.md`** — **your taste and caption voice.** This is the actual product.
  Rewrite the axes and caption examples to match how *you* see. Iterate on it
  forever; it's what makes the account yours.

> Put the inbox folder **outside** Desktop/Documents/Downloads — macOS blocks
> background/scheduled access to those. Change it any time with `ONESHOT_PHOTOS_DIR`
> in `.env` (or the environment).

## 3. The daily flow

```bash
# 1. drop a day's photos into your inbox folder, then make thumbnails for that day:
uv run oneshot prep --day latest

# 2. ask Claude Code (right here in the terminal) to rank them:
#    "Follow RUBRIC.md and rank the thumbnails in <inbox>/.thumbs,
#     then write the verdict to <inbox>/verdict.json"
#    (Claude views every frame, applies your rubric, writes the winner + captions.)

# 3. queue everything that cleared your bar (score >= 8), each with its caption:
uv run oneshot enqueue
```

`prep --day latest` scopes to just the most recent capture day, so your inbox can
hold many days at once. Ranking uses cheap thumbnails; the two-stage rubric checks
native-resolution crops of the finalists (`oneshot detail …`) before crowning a
winner.

> **Dry-run it for a week first.** Rank, read every verdict, and tune `RUBRIC.md`
> when it picks a frame you wouldn't. That week is the whole point.

## 4. Automate the posting

```bash
uv run oneshot setup-scheduler --hour 21    # macOS launchd; posts daily at 9pm
```

Every day the scheduler posts the **oldest un-posted** photo from your queue (one
per day, no doubles, skips when the queue is empty). Posted photos move to a
`posted/` folder so nothing is ever posted twice — even if state is lost. On a
laptop that's asleep at the scheduled hour, it posts on the next wake.

Manual controls if you'd rather not automate: `oneshot post-next` (post one now),
`oneshot post` (pick + confirm a single folder).

## 5. Instagram auth (one time)

The trick that saves weeks of App Review: **leave your Meta app in Development mode
forever** — you own the account and app, so review never applies.

1. Your IG account → **Creator** (Creator on Instagram Login needs no Facebook Page).
2. Meta developer app → **Instagram** use case, left in **Development**.
3. Add your account under **Instagram Tester**; accept from IG settings.
4. Use **Instagram API with Instagram Login** (`graph.instagram.com`).
5. Scopes: `instagram_business_basic`, `instagram_business_content_publish`.
6. Get a long-lived token + your IG user id, then put them in `.env` (plus a free
   [imgbb](https://api.imgbb.com) key so Meta can fetch the image by URL).

The token auto-refreshes past 30 days and caches in `~/.oneshot/ig_token.json`.

## How it works

- **Two image paths.** Ranking looks at small `.thumbs/`; publishing ignores those
  and re-processes the **original** at full quality. The verdict stores a
  *filename*, not pixels.
- **Quality pipeline** (`images.ig_resize`, applied at post time): full frame on a
  clean **white matte** (no crop), **1080px** wide, sRGB, gentle output sharpening,
  q90 — the settings that survive Instagram's recompression best.
- **The queue is originals.** Enqueue copies untouched originals + captions into
  `queue/`; the matte/quality transform happens at upload, so tweaking the look
  applies to everything automatically.
- **Related frames post together.** Frames the ranker flags `near_dupe_of:<file>`
  used to be thinned to the best one. They are now gathered into a single
  **carousel** post (the ranker's order, cover first, up to 10) with one caption in the
  ringmaster voice — see RUBRIC.md. A cluster of one is an ordinary single post,
  unchanged.
- **A carousel shares one canvas.** Instagram crops every item in a carousel to
  the first item's shape, so mixing a horizontal and a vertical frame would cut
  the border off one of them. Instead every frame is scaled to the same area, the
  canvas is sized to hold them all, and the leftover space is mat — nothing
  cropped, nothing enlarged past its native size, and no frame deciding the shape
  for the others. A carousel that is all one shape is never letterboxed; its mat
  is deeper than a single post's hairline, because a shared canvas gives the tight
  axis only the bare margin and a hairline there reads as the photo falling off
  the edge.
- **Carousels are prepared in advance.** `oneshot preflight` renders, uploads and
  creates every item's Instagram container hours before the post, so `post-next`
  only has to create the parent container and publish. `setup-scheduler` installs
  it alongside the drip. Instagram expires containers after 24h; the drip asks
  Instagram whether each one is still good and rebuilds any that aged out, so a
  stale container costs a slower post, never a broken one.
- **Uploaded copies are deleted after the post.** Instagram fetches the image by
  URL, so every post puts a full-resolution frame on a free public host first.
  Those copies are now taken down as soon as the attempt ends, on every path
  including the one where the outcome is unknown. Two caveats worth knowing:
  **catbox cannot be deleted anonymously** — its API takes an account userhash,
  not a per-file token, so without `CATBOX_USERHASH` a catbox upload is a public
  copy you cannot recall, kept until two years after its last view. And **0x0.st
  keeps files for 30 days** unless told otherwise, so oneshot sends an explicit
  expiry as a backstop for a delete that fails. uguu, tmpfiles and imgbb expire
  on their own within hours.
- **"May already be live" is remembered in memory, not on disk.** When a post
  fails at or after the publish call, the run records an `outcome_unknown` entry
  and stops rather than retrying. That protection lives in a flag on the running
  publisher: it is what stops a retry *within* a run, and it cannot survive the
  process. If oneshot is killed between Instagram accepting a post and the log
  line being written — `kill -9`, a panic, the machine losing power — nothing on
  disk records the attempt, and the next run will offer that photo again. The
  posted log is the durable half and it is written first for exactly this reason;
  the window is the gap between the publish call returning and that write.

## Configuration

| Setting | How | Default |
|---|---|---|
| Inbox folder | `ONESHOT_PHOTOS_DIR` env / `.env` | `~/oneshot-photos` |
| Post hour | `oneshot setup-scheduler --hour N` | 21 |
| Queue bar | `QUEUE_SCORE_MIN` in `oneshot/cli.py` | 8.0 |
| Your taste + captions | `RUBRIC.md` | (from template) |
| IG creds | `.env` | — |

## License

MIT ([`LICENSE`](LICENSE))
