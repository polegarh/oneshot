# One Shot At A Time

I take photos every day and used to never post any of them because picking one and staring at Instagram felt exhausting. So I built this: I dump my camera roll onto my laptop, an AI running locally picks the best frames using **my own taste rubric**, writes the captions in my voice, and a nightly job posts one photo a day to Instagram so I never have to open the app.

- **Read the full story:** [One Shot at a Time on Substack](https://olegpuchkov.substack.com/p/one-shot-at-a-time)
- **See it running live:** [`@_life_on_fujifilm_`](https://www.instagram.com/_life_on_fujifilm_/) (40+ posts picked, captioned, matted, and posted automatically from a Fujifilm X100VI)

### A few real posts it picked & captioned

| [![Scaffolding car](./docs/examples/scaffolding-car.jpg)](https://www.instagram.com/p/DbuLeoHoPPS/) | [![Park Avenue](./docs/examples/park-ave.jpg)](https://www.instagram.com/p/DcHz9BPiVaZ/) | [![New Jersey skyline](./docs/examples/nj-skyline.jpg)](https://www.instagram.com/p/DdK1MtgmzzO/) |
|---|---|---|
| *"$150k and it still has to park under scaffolding like the rest of us."* ([post](https://www.instagram.com/p/DbuLeoHoPPS/)) | *"The one morning a year Park Avenue is open to people who don't live on it."* ([post](https://www.instagram.com/p/DcHz9BPiVaZ/)) | *"New Jersey catches a lot of hate for a place that gets to look at this every single night."* ([post](https://www.instagram.com/p/DdK1MtgmzzO/)) |

There's no cloud server and no Anthropic API key needed. Everything runs on your laptop with Claude Code, Codex, OpenClaw, Grok, or Cursor. The whole secret sauce is `RUBRIC.md`: a plain markdown file where you describe what makes a photo good to *you* and how your captions should sound.

---

## Quick start (~10 minutes)

### 1. Install

Requires [`uv`](https://docs.astral.sh/uv/) and Python 3.12.

```bash
git clone https://github.com/polegarh/oneshot.git && cd oneshot
uv venv --python 3.12
uv pip install -e ".[dev]"
uv run pytest -q
```

### 2. Teach it your taste (`RUBRIC.md`)

You can set up your own rubric in two minutes (it's gitignored so your personal taste stays on your machine):

- **With an AI agent (easiest):** open this folder in Claude Code, Codex, OpenClaw, Grok, or Cursor and say:
  > *"Walk me through QUESTIONNAIRE.md to build my personal RUBRIC.md."*
- **In the terminal:**
  ```bash
  python3 scripts/setup_rubric.py
  ```

Then create your inbox folder (`~/oneshot-photos` by default) and `.env`:

```bash
uv run oneshot init
```

> Tip: keep your inbox folder outside `Desktop`, `Documents`, and `Downloads` on macOS, since macOS blocks scheduled background jobs from reading those folders. You can change the path anytime via `ONESHOT_PHOTOS_DIR` in `.env`.

### 3. Rank a day's photos

```bash
# 1. Drop photos into ~/oneshot-photos, then make thumbnails for the latest day:
uv run oneshot prep --day latest

# 2. Ask your AI agent to rank them:
#    "Follow RUBRIC.md and rank the thumbnails in ~/oneshot-photos/.thumbs,
#     then write the verdict to ~/oneshot-photos/verdict.json"

# 3. Queue everything that cleared your bar (score >= 8.0):
uv run oneshot enqueue
```

Ranking happens in two passes: first a quick look at small thumbnails to pick ~5 finalists, then `oneshot detail` pulls native-resolution crops so it can check real sharpness before crowning a winner.

> Spend a week dry-running it before turning on auto-post. Read the verdicts and edit `RUBRIC.md` whenever it picks a shot you wouldn't. That's what makes it feel like *your* eye.

### 4. Turn on the daily drip

```bash
uv run oneshot setup-scheduler --hour 21    # macOS launchd; posts daily at 9pm
```

Every night it posts the oldest un-posted photo in your queue and moves it to `posted/` so nothing ever goes out twice. If the queue is empty, it simply skips the day. If your laptop is asleep at 9pm, it posts next time it wakes up.

Prefer manual posting? Run `uv run oneshot post-next` (posts the next queued photo now) or `uv run oneshot post` (pick and confirm a specific folder).

---

## Instagram setup (one time)

The trick that skips weeks of Meta App Review: **leave your Meta app in Development mode forever.** Because you own both the app and the Instagram account, you never need to submit for review.

1. Switch your Instagram account to **Creator** (no Facebook Page needed).
2. Create a Meta developer app with the **Instagram** use case and leave it in **Development**.
3. Add your account under **Instagram Tester** and accept the invite in Instagram settings.
4. Use **Instagram API with Instagram Login** (`graph.instagram.com`) with scopes `instagram_business_basic` and `instagram_business_content_publish`.
5. Drop your long-lived token and IG user ID into `.env` (plus a free [imgbb](https://api.imgbb.com) API key so Meta can fetch your photo by URL).

Tokens auto-refresh after 30 days and cache locally in `~/.oneshot/ig_token.json`.

---

## Configuration

| Setting | How | Default |
|---|---|---|
| Inbox folder | `ONESHOT_PHOTOS_DIR` in `.env` | `~/oneshot-photos` |
| Daily post hour | `oneshot setup-scheduler --hour N` | `21` (9pm) |
| Minimum queue score | `QUEUE_SCORE_MIN` in `oneshot/cli.py` | `8.0` |
| Your taste & captions | `RUBRIC.md` (gitignored) | From questionnaire / template |
| Instagram credentials | `.env` (gitignored) | — |

<details>
<summary><strong>Under the hood: image quality, carousels, temp uploads &amp; safety</strong></summary>

- **Full-res originals only at post time:** Ranking uses small `.thumbs/` JPEGs, while `enqueue` keeps untouched originals. At upload time, `ImageService.for_instagram` renders each photo at 1080px wide, sRGB, gentle output sharpening, q90, on a clean white matte (no cropping) so it survives Instagram's compression.
- **Carousels share one matte canvas:** Frames tagged with the same `"set"` slug post together as a carousel (up to 10). Instead of letting Instagram crop mixed horizontal/vertical photos to the first frame's aspect ratio, every frame is scaled to equal visual area inside a shared white-matted canvas.
- **Preflighted carousels:** `oneshot preflight` prepares Instagram media containers ahead of time so the nightly drip publishes quickly, automatically rebuilding any container that expires after 24h.
- **Temporary uploads are cleaned up:** Because Instagram requires a public image URL, `oneshot` uploads the matted file to a temporary host and deletes it as soon as the publish attempt finishes. (`uguu`, `tmpfiles`, and `imgbb` also auto-expire within hours; `0x0.st` gets an explicit expiry; `catbox` needs `CATBOX_USERHASH` if you want deletion.)
- **No accidental double-posts:** If a failure happens after the publish call is sent, the run records `outcome_unknown` and stops rather than retrying.

</details>

## License

MIT ([`LICENSE`](LICENSE))
