# 2. Automated cloud pipeline: Frame.io C2C ingest + one scheduled job

- **Status:** Proposed (2026-07-17)
- **Date:** 2026-07-17
- **Supersedes:** the *ingest* and *runner* parts of [ADR-0001](0001-local-mvp-claude-code-ranker.md). The ranking rubric and Instagram-publish code from 0001 are retained.

## Context

The owner clarified the actual goal: **maximize automation.** The camera should
upload to the cloud on its own, and a schedule should trigger the pick-and-post.
The manual dated-folder ingest from ADR-0001 is unacceptable.

Two facts, verified 2026-07-17, constrain the design:

1. **The X100VI uploads wirelessly only via Frame.io Camera to Cloud, over TLS —
   it has no FTP mode.** ([Fujifilm C2C](https://shopusa.fujifilm-x.com/camera-to-cloud),
   [Frame.io Fujifilm quickstart](https://support.frame.io/en/articles/7156603-c2c-fujifilm-quickstart-guide),
   firmware ≥1.10 adds C2C; current 1.31.) There is therefore **no local-network
   auto-ingest option**. Wireless-to-cloud means Frame.io, full stop.
2. **Frame.io C2C is included on the free plan**, but V4 API access (to pull and
   delete files) requires registering as a C2C developer for a `client_secret`.
   ([C2C FAQs](https://help.frame.io/en/articles/4887091-c2c-frame-io-camera-to-cloud-faqs),
   [Setting up](https://next.developer.frame.io/camera-to-cloud/implementing-c2c-setting-up).)
   This is the one unvalidated gate.

There is also a real tension with ADR-0001's "no API key" decision: **a
scheduled, unattended ranker cannot be interactive Claude Code.** Headless
ranking needs either an Anthropic API key or a scheduled Claude agent. This ADR
resolves that tension explicitly rather than pretending it away.

## Decision

1. **Ingest — Frame.io free-tier C2C as the cloud buffer.** The camera marks
   every JPEG for upload (RAW off); frames land in one Frame.io project. Frame.io
   is the source of truth between shutter and post.

2. **Collapse the pipeline to ONE scheduled daily job**, `rank-and-post`, at
   09:00 America/New_York, that does:

   ```
   pull yesterday's frames from Frame.io (by EXIF capture date, not upload time)
     → rank against RUBRIC.md
     → resize winner for Instagram
     → publish (IG two-call)
     → delete the pulled frames from Frame.io   [stay under the 2 GB free cap]
   ```

   This **supersedes the original plan's always-on webhook Cloud Run service,
   Firestore, and GCS staging.** A pull model on a schedule needs no inbound
   webhook, so there is no signature verification, no replay window, no
   "return 200 fast" race, and no dedupe store. The job is stateless; a tiny
   local/state-file marker gives idempotency. Empty batch → exit 0 quietly.

3. **Reuse ADR-0001 code.** `images.ig_resize`, the Instagram two-call +
   token-refresh in `publish.py`, and `verdict.py` carry over unchanged. Only
   ingest (Frame.io pull replaces `prep`/SD card) and the runner (scheduled vs.
   interactive) are new. The earlier work is not thrown away.

4. **Ranking has two modes behind one rubric:**
   - **Mode A — approval-in-loop, no API key (recommended first).** The
     scheduled job pulls + stages + sends a push notification. The owner opens
     Claude Code to run the pick on his subscription and taps approve; it posts.
     This is "as automated as possible" minus the daily judgment tap he wanted
     anyway — and it keeps the "no API key" property of ADR-0001.
   - **Mode B — fully unattended.** An Anthropic API key inside the job does the
     ranking headless; auto-post or push-to-approve. The key earns its place
     here precisely because there is no human. A one-flag switch (`AUTO_RANK`)
     flips A→B once the rubric has earned trust.

5. **Keep human approval initially** (the account's ethos is "have an opinion
   about the shot"). Push notification carries the pick, caption, and runner-up;
   tap to publish; expires end of day. No post is better than a bad post.

## Consequences

**Positive**
- Fully automatic ingest and a hands-off daily trigger: camera → post with at
  most one approval tap.
- Dramatically simpler than the original plan: one job instead of a webhook
  service + scheduled job; no Firestore, no GCS, no Pub/Sub, no signature/replay
  handling.
- ADR-0001's tested image and publish code is retained.

**Negative / costs**
- Reintroduces the cloud + Frame.io dependency and the OAuth-refresh babysitting
  the local MVP avoided.
- Mode B reintroduces an Anthropic API key. Kept isolated to the job's
  environment — **never** in a shell profile (it would override the Claude Code
  subscription with pay-as-you-go billing).
- Frame.io V4 API access is an unvalidated gate (see below).

## Validation before committing (timebox: one evening)

- **V1:** Free Frame.io account exposes the C2C toggle; pair the X100VI; a JPEG
  lands in the project.
- **V2:** The free account can obtain V4 API credentials and list/download/delete
  files. **If this fails**, fall back to Frame.io Pro (~$15/mo) or a minimal
  webhook-to-storage receiver.
- **V3:** Deleting files actually frees the 2 GB quota (else empty trash via API).

## Amendment (2026-09-22): carousel posts

Decision 3 above says the Instagram publish code in `publish.py` carries over
**unchanged**. That is no longer true, and this ADR would be silently wrong
without saying so. Carousel support adds a per-item container seam, a parent
`media_type=CAROUSEL` container and a preflight stage to `publish.py`, and
`ImageService` gains a shared-canvas render. The publish *flow* — public image
URL, container, poll to FINISHED, `media_publish` — is unchanged, and single
posts are byte-for-byte what they were; what changed is that a post can now be
more than one frame. Nothing in this ADR's ingest or scheduling design is
affected, but the "carries over unchanged" claim should be read as "carries over,
extended".

## Open decisions to confirm

- **D1 — Approval model:** Mode A (approve daily) or Mode B (fully auto-post)?
  *Recommendation: start A, flip to B once the rubric earns trust.*
- **D2 — Runner host:** Cloud Run Job + Cloud Scheduler, or the always-on Mac via
  `launchd`? *Recommendation: Cloud Run, so it fires even when the Mac is asleep;
  launchd only if $0 and Mode A are the priority.*
- **D3 — Cleanup:** plain delete vs. empty-trash after pulling (pending V3).
