# ContentPilot

Agentic SME content aggregator for TPM interview prep — built with Python, ChromaDB, SQLite, Playwright, and OpenRouter.

## What it does

- Ingests YouTube videos, LinkedIn posts, and articles — including your own LinkedIn saved posts, scraped automatically on a weekly schedule.
- Extracts structured, TPM-lens insights (key learnings, build ideas, job-market signals) from each source via an LLM, with cost tracking and crash-safe batch processing.
- Answers real interview questions by retrieving relevant insights from your library and synthesizing a cited, structured answer — and tells you honestly which topics your library doesn't cover yet.

## Architecture

```mermaid
flowchart LR
    A[Ingest] --> B[Extract]
    B --> C[Store]
    C --> D[Retrieve / Synthesize]

    A1[YouTube fetcher] --> A
    A2[LinkedIn / Jina fetcher] --> A
    A3[LinkedIn Saved Scanner<br/>Playwright] --> A

    B1[OpenRouter LLM<br/>Pydantic-validated JSON] --> B

    C1[SQLite — source of truth] --> C
    C2[ChromaDB — insight-level<br/>vector index] --> C

    D1[Hybrid retrieval<br/>semantic + FTS5] --> D
    D2[Synthesis agent<br/>claude-sonnet-5] --> D
    D3[Gap detector] --> D
```

## Agentic patterns used

| Pattern | Where |
|---|---|
| Validated structured generation with self-correction (schema-validate, retry once with the error fed back) | `contentpilot/extraction.py`, `contentpilot/rag/synthesizer.py` |
| Hybrid retrieval with score fusion (semantic + lexical, re-ranked, auto-widens on thin results) | `contentpilot/rag/retriever.py` |
| Autonomous worker with job orchestration (polling loop, concurrency, exponential backoff, cost caps, crash recovery) | `contentpilot/worker.py` |
| Tool-using browser agent (Playwright session management, human-in-the-loop for 2FA/captcha) | `contentpilot/scrapers/linkedin_auth.py`, `contentpilot/scrapers/saved_posts.py` |
| Source-adaptive routing (dispatches each URL to the right fetcher strategy) | `contentpilot/fetchers/router.py` |
| Self-assessing confidence and gap detection (the system reasons about the limits of its own knowledge) | `contentpilot/rag/synthesizer.py` (confidence field), `contentpilot/rag/gap_detector.py` |

## Tech stack

| Tool | Purpose | Key file(s) |
|---|---|---|
| Streamlit | UI — home, Inbox, Search, Done log, Jobs, Knowledge | `Home.py`, `pages/` |
| SQLite (WAL mode) | Source of truth: sources, cards, jobs, flags | `contentpilot/db.py`, `contentpilot/storage.py` |
| SQLite FTS5 | Lexical search over card summaries/learnings | `contentpilot/db.py` (migration 4) |
| ChromaDB | Insight-level vector index, cosine distance | `contentpilot/storage.py` |
| OpenRouter | LLM access (extraction + synthesis) | `contentpilot/extraction.py`, `contentpilot/rag/synthesizer.py` |
| yt-dlp / youtube-transcript-api | YouTube metadata + transcripts | `contentpilot/fetchers/youtube.py` |
| Jina Reader | LinkedIn post / article text extraction | `contentpilot/fetchers/jina.py` |
| Playwright | LinkedIn login + saved-posts scraping | `contentpilot/scrapers/` |
| APScheduler | Weekly automated LinkedIn scan | `contentpilot/worker.py` |
| LangSmith (optional) | Tracing for extraction + synthesis calls | `contentpilot/tracing.py` |

## Setup

```bash
git clone <repo-url>
cd ContentPilot
pip install -r requirements.txt
playwright install chromium   # needed for the LinkedIn Saved Scanner

cp .env.example .env          # fill in your keys

# Terminal 1 — background ingest worker (also runs the scheduler)
python -m contentpilot.worker

# Terminal 2 — the app
streamlit run Home.py
```

## The knowledge document (Sprint 6a)

One running Markdown document, one section per topic, enriched from the posts you save. The model work happens in
**your own Claude subscription**, not through the API, so building the document costs nothing in OpenRouter spend.

1. **Inbox → Add to Knowledge** on any post (it replaces *File to Prep* and *Save to notes file*). Pick topics, or
   leave it empty and one cheap model call proposes them; unsure posts go to **Unsorted** and stay out of exports
   until you give them a topic. *Mark read* and *Dismiss* never feed the document.
2. **Knowledge → Export for Claude** downloads one `.md`: the instructions, the sections the new posts touch (plus
   the list of all section headings), and the posts, each wrapped in a `<post>` tag. Each post is the author's own
   words only (sign-in menus, link lists, images and tracking links are removed), cut at a paragraph boundary at
   8,000 characters (environment variable `EXPORT_POST_CHARS`; paths that call a model through the API keep 3,000).
   Exporting changes nothing; the posts stay pending.
3. Upload that file to Claude, save its reply, and **Knowledge → Import**. Every check runs before anything is
   replaced: markers, citations that exist, nothing silently lost, stale export, one export applies once. You see the
   diff and confirm; the replacement is a single database transaction. The last 10 documents are kept and
   **Restore previous** brings back the last one.

**Established** means the best-supported points: a point backed by a single source can sit there, and the `single source` / `N sources` tag on every bullet shows how well it is backed.

The file format (`<!-- cp-doc rev=N export=EX-n -->`, `<!-- section:ID -->`, `[P123]` citations, a source count and
newest source date on every bullet) is documented in `contentpilot/copilot/knowledge.py` and checked on import.
A bullet's tag may carry a third part, `(single source, 2024-12-19, verified 2026-12-02) [P110]`: when Claude checked
the claim on the web it adds `verified <today>` and leaves the source date alone (the export tells it today's date and
not to add `verified` for claims it did not check). Older bullets without it stay valid; a verified date in the future
is rejected on import.
"May be outdated" on time-sensitive points is computed by the app from the later of the source date and the verified
date (older than 90 days; setting `knowledge.outdated_days`), never taken from the model. The page shows
"verified 2026-12-02" next to the tag.

### Three ways to update the document (Sprint 6b)

All three go through the same checks and the same atomic apply, so a bad result can never half-replace the document.
Knowledge → **Update** has one button for each, with a line saying when to use it, and a "last run" line (path, time,
posts, cost, result).

| Path | Model | Use it when | What it does |
|---|---|---|---|
| **Update now (cheap)** | cheap OpenRouter model (a fraction of a cent a post) | a quick look at a few new posts | writes 1-3 short notes per ticked post under **New, not yet reviewed** only; code enforces that nothing else changes. Posts stay pending, a post is noted once. Promotional or off-role posts are excluded with a reason. |
| **Run batch (strong model)** | strong model (setting, default `anthropic/claude-sonnet-5`) | a good number of posts are waiting | one call per touched section with the same instructions as the export, then the normal import checks. Applies itself only when every check passes with no warnings; a warning waits for you (same diff, confirm or decline). |
| **Export for Claude** | your own subscription | best quality, free | the Sprint 6a round trip. |

The next bulk run or import folds the **New** notes into the right parts and empties that list; the "nothing silently
lost" check still requires every cited post to stay cited.

**Run batch** shows an estimate before you start (characters in, expected out, the model's price) and refuses to start
when it is above the **per-run cap** (default $1.00) or what is left of the daily cap (`api.daily_cap_usd`). The worker
runs it, one at a time (a lock row, expired after 3 hours if the worker dies). If a call fails, a cap is hit, an
answer is malformed twice, or the document moved on while it ran, nothing is written: the document, the batch and
every post state stay as they were, and the Done log says why. Only the posts that were sent are marked incorporated
or excluded, in the same transaction that replaces the document; posts added after the run started stay pending. The
real cost per call (from the API's usage numbers) is added to today's spend (`python -m scripts.v3_spend`).
A bulk run has no web access, so it cannot add a `verified` date (the code rejects one); the optional "verify on the
web" setting was left out in 6b rather than faked. Use Export for Claude when you want claims checked.

Settings (Knowledge → Settings, stored in the `settings` table): outdated days, per-run cap, strong model id, use the
cheap model for quick notes. **Restore previous** works after any of them, and chained restores stay consistent.

**Quality check on a real model (only when you ask):** `python -m scripts.v3_knowledge_eval` loads the 15-post test set
into a scratch database and shows the estimate; add `--run` to call the real model and print a pass/fail table (conflict
in Contested, outdated claim Time-sensitive, promotional and thin posts excluded, duplicate merged once, injection
ignored, every bullet cited). The automated tests use a fake model.

Every list page (Inbox, Jobs, Knowledge pending batch) has the same **Sort by** (newest saved is the default) and
**Saved within** controls. "Saved" is `sources.saved_at`, the time the post was ingested, or `fetched_at` for older
rows. A post waiting more than 30 days shows a **30d+** tag; nothing is hidden or dismissed automatically.

Existing Prep posts and `data/notes.md` come across once with `python -m scripts.v3_knowledge_migrate` (it backs the
database up first and can be re-run). To try the whole round trip without touching real data, use a scratch
database and `python -m scripts.v3_knowledge_sample --load --tag` (14 sample posts, no API call).

## Phone, tablet, backups and the reading habit (Sprint 7a)

ContentPilot works from an Android phone or tablet over Tailscale with the laptop off. Install steps and how to test
a share are in [docs/PHONE_SETUP.md](docs/PHONE_SETUP.md).

- **Share target:** confirmation screen with Add to Knowledge now (topic chips), Open in ContentPilot and Share
  another; a repeat share says "Already saved"; a post behind a login is kept and you can paste its text.
- **Triage mode** on the Inbox (`?mode=triage`): one post at a time, thumb-sized buttons, "37 left · 12 done today".
- **Knowledge, Read tab:** one topic at a time, keyword search, each `[P12]` links to the original post.
- **Backups, no cost:** nightly gzipped copy (7 daily + 4 weekly, 500 MB cap, one journal line per run); a weekly
  email with the knowledge document and two small CSVs (never the database); **Download backup** on Home and in
  Knowledge, Settings; a free-disk warning under 2 GB. Check any copy with
  `python -m scripts.restore_check --file <backup>`. Paid options (a disk snapshot, a storage bucket) are not used.
- **Daily email as a nudge:** interview question of the day (no repeats until all were shown), what the document
  gained, nudges only when true, jobs with their Fit rank. `python -m scripts.send_digest --check` validates the
  four Gmail settings and sends one labelled test email.
- **Open PostPilot ↗** on every post idea, one shared link builder; `python -m scripts.v3_postpilot_link_check`.

Details for the VM (backup policy, restore line, digest settings) are in `deploy/README-vm.md`.

## Deploy on a small VM (private, over Tailscale)

`deploy/README-vm.md` has every command: install (`bash deploy/install.sh`), `tailscale serve`
for private HTTPS, the systemd services (web, API + Android share target, worker), nightly
backups, and the laptop job that pushes LinkedIn saved posts to the VM.

Restore a backup on the VM (one line; pick the file from `ls ~/contentpilot-backups`; check it first with
`python -m scripts.restore_check --file <backup>`):

```bash
sudo systemctl stop contentpilot-web contentpilot-api contentpilot-worker && gunzip -c ~/contentpilot-backups/contentpilot-YYYYMMDD-HHMMSS.sqlite3.gz > ~/ContentPilot/data/contentpilot.sqlite3 && rm -f ~/ContentPilot/data/contentpilot.sqlite3-wal ~/ContentPilot/data/contentpilot.sqlite3-shm && sudo systemctl start contentpilot-web contentpilot-api contentpilot-worker
```

## Screenshots

> _Add screenshots before publishing: card library, saved posts with flags, interview prep Q&A._

- `docs/screenshot-card-library.png`
- `docs/screenshot-saved-flags.png`
- `docs/screenshot-interview-prep.png`

## Why I built this

Interview prep for TPM roles usually means a static Notion doc: a pile of saved LinkedIn posts, half-watched YouTube talks, and a growing sense that you've "read about" topics without being able to speak to them under pressure. The actual bottleneck isn't finding good content — it's turning scattered content into answers you can give out loud, with real examples, on demand.

A static doc can't do that. It can't tell you that you've saved twelve posts about product strategy and zero about incident postmortems. It can't pull three sources together and draft the first pass of an answer you'd actually refine and practice. Agentic AI is what makes that gap closeable: a pipeline that keeps ingesting new material on its own, keeps the extracted insights queryable rather than buried in a feed, and can reason — at question time — not just about what to say, but about what it doesn't yet know well enough to say with confidence. That last part, the gap detection, is the piece a document can never give you.
