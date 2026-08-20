# 1. Local Mac MVP with Claude Code as the ranker

- **Status:** Accepted (2026-07-17). Partially superseded by [ADR-0002](0002-automated-cloud-pipeline.md).
- **Date:** 2026-07-17

## Context

The starting point was a full technical plan: a GCP + Frame.io distributed
system (Cloud Run service + job, Cloud Scheduler, GCS, Firestore, Secret
Manager, Pub/Sub, webhooks, two-stage ranking, token-refresh crons) to post one
photo a day to a personal Instagram account with a human approving each post.

That is a production distributed system for a hobby with a human in the loop.
The plan's own words — *"Everything else here is plumbing"* and Appendix A —
admit the ingest-automation and durability machinery is the only thing forcing
the complexity. Two constraints drove this decision: ship something **today**,
and two direct challenges from the owner — *"why do I need an Anthropic API
key"* and *"why can't I use the Claude Code terminal if it's local."*

Both challenges were correct. Claude Code, with vision, runs locally on the
owner's Mac on his subscription; "look at yesterday's frames, apply the rubric,
pick one, caption it" is a task it does directly. An API key would only be
needed for unattended ranking — but every post is approved by hand.

## Decision

Build a single local Python CLI on the Mac:

- **Ranking runs on Claude Code itself** (subscription), not the Anthropic API.
  No key, no per-call billing. The rubric lives in `RUBRIC.md`.
- Dependencies: **Pillow + requests only.** No `anthropic`, no cloud SDKs.
- Flow: `oneshot prep <folder>` downscales JPEGs → Claude Code ranks the
  thumbnails and writes `verdict.json` → `oneshot post <folder>` resizes the
  winner for Instagram, uploads for a public URL, runs the IG two-call publish,
  and auto-refreshes the long-lived token.
- 27 tests, all green.

## Consequences

- **Positive:** shipped same day, $0, no API key, no cloud, no Frame.io, no
  OAuth babysitting. The deterministic parts (image resize, IG publish, verdict
  parsing) are well-tested and reusable.
- **Negative / the gap that triggers ADR-0002:** ingest is **manual** — the
  owner must get yesterday's JPEGs into a dated folder — and nothing is
  scheduled or unattended. When the goal became "automate as much as possible:
  camera auto-uploads to cloud, a schedule triggers the pick+post," this manual
  ingest step became unacceptable, superseding the ingest and runner parts of
  this decision. The ranking-rubric and IG-publish decisions still stand.
