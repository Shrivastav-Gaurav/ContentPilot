# ContentPilot on the VM

ContentPilot runs on `postpilot-vm` (e2-micro, Debian 13) next to PostPilot and is reached only over
Tailscale. **The VM's database is the only ContentPilot database.** The laptop runs one job, the
LinkedIn saved-posts scan (it needs your logged-in browser), which pushes URLs to the VM.

It copies PostPilot's setup: a dedicated app user owns a git clone in its home folder, systemd runs
it (`Restart=always`, `RestartSec=10`, `NoNewPrivileges`, `PrivateTmp`), updates are `git pull` +
restart, logs are in journald. Shared VM setup (the 1 GB swap file, Tailscale, unattended-upgrades,
the `postpilot` services) is PostPilot's and is not repeated or changed here; see PostPilot's README.

```
Android phone ── Share ──▶ https://postpilot-vm.tail7aeda9.ts.net/share ──┐
Tablet / laptop browser ─▶ https://postpilot-vm.tail7aeda9.ts.net/        ├ tailscale serve :443 (tailnet only)
Laptop scan (every 6 h) ─▶ https://postpilot-vm.tail7aeda9.ts.net/api/ingest ┘
     /            -> contentpilot-web    Streamlit  127.0.0.1:8502
     /api /share /manifest.json /sw.js /pwa -> contentpilot-api  uvicorn  127.0.0.1:8601
                     contentpilot-worker (triage + embedding sweep, daily rules)
     data/contentpilot.sqlite3 ── nightly 03:30 ──▶ /home/contentpilot/contentpilot-backups (7 daily + 4 weekly, gzipped, 500 MB cap)

PostPilot (unchanged): postpilot + postpilot-web, http://100.78.225.111:4000
```

Both ContentPilot servers bind to 127.0.0.1. `tailscale serve` (never `funnel`) publishes them to the
tailnet only; no firewall ports are opened. Ports live in `deploy/contentpilot.env`
(`STREAMLIT_SERVER_PORT=8502`, `CP_API_PORT=8601`) and must match the serve commands below
(`tests/test_deploy_config.py` checks this).

## 1. First deploy (admin account with sudo)

```bash
sudo apt-get install -y python3-venv sqlite3
sudo useradd -m -s /bin/bash contentpilot
sudo -u contentpilot git clone https://github.com/Shrivastav-Gaurav/ContentPilot.git /home/contentpilot/ContentPilot
sudo bash /home/contentpilot/ContentPilot/deploy/install.sh --no-start   # venv, requirements-vm.txt, units
```

`requirements-vm.txt` has no chromadb, sentence-transformers or playwright. Search on the VM is stored
embeddings + SQLite FTS (`CONTENTPILOT_SEARCH=hybrid` in `deploy/contentpilot.env`).

Swap: PostPilot's setup already added a 1 GB `/swapfile`; ContentPilot adds none.

## 2. Private HTTPS with `tailscale serve`

Requires HTTPS certificates on for the tailnet (admin console → DNS → HTTPS Certificates).
PostPilot does not use `tailscale serve` (it is plain HTTP on :4000), so ContentPilot takes :443:

```bash
sudo tailscale serve --bg --https=443 http://127.0.0.1:8502
sudo tailscale serve --bg --https=443 --set-path=/api http://127.0.0.1:8601/api
sudo tailscale serve --bg --https=443 --set-path=/share http://127.0.0.1:8601/share
sudo tailscale serve --bg --https=443 --set-path=/manifest.json http://127.0.0.1:8601/manifest.json
sudo tailscale serve --bg --https=443 --set-path=/sw.js http://127.0.0.1:8601/sw.js
sudo tailscale serve --bg --https=443 --set-path=/pwa http://127.0.0.1:8601/pwa
tailscale serve status
```

Settings persist across reboots. Remove ContentPilot's serving entirely with
`sudo tailscale serve --https=443 off` (PostPilot is unaffected either way).

## 3. Everyday commands

| What | Command (on the VM, admin account) |
| --- | --- |
| Status | `systemctl status contentpilot-web contentpilot-api contentpilot-worker` |
| Logs (follow) | `sudo journalctl -u contentpilot-web -u contentpilot-api -u contentpilot-worker -f` |
| Logs, one unit, this boot | `sudo journalctl -u contentpilot-worker -b --no-pager` |
| Restart | `sudo systemctl restart contentpilot-web contentpilot-api contentpilot-worker` |
| Update after a push | `sudo -u contentpilot git -C /home/contentpilot/ContentPilot pull && sudo bash /home/contentpilot/ContentPilot/deploy/install.sh` |
| Health | `curl -s http://127.0.0.1:8601/api/health` |
| Memory | `free -m; systemctl status contentpilot-web contentpilot-api contentpilot-worker postpilot postpilot-web \| grep -E "●\|Memory"` |
| Spend today / all time | `sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -m scripts.v3_spend'` |
| Backup now | `sudo systemctl start contentpilot-backup && sudo ls -lh /home/contentpilot/contentpilot-backups` |
| Next backup | `systemctl list-timers contentpilot-backup.timer` |

Memory: each ContentPilot unit has `MemoryHigh`/`MemoryMax` (web 280/380 MB, api and worker 150/220 MB)
and `OOMScoreAdjust=500`, so under pressure the kernel throttles or kills ContentPilot, not PostPilot.

### Backups: policy, restore, and how to confirm one is good

**Policy (Sprint 7a).** Every night at 03:30 the backup unit writes one gzipped, consistent copy of the database
(`contentpilot-YYYYMMDD-HHMMSS.sqlite3.gz`, SQLite's online backup API, checked with `PRAGMA integrity_check`)
to `/home/contentpilot/contentpilot-backups`. It keeps the newest copy of each of the last **7 days** plus the
newest copy of each of the last **4 Sundays**, and the folder is capped at **500 MB**: if the cap would be
exceeded the oldest weekly copies go first (then the oldest daily ones, never the newest) and the line says so.
Each run writes one line to the journal, for example `backup ok, 3.1 MB, 11 kept, folder 34 MB`; a failure exits
non-zero so `systemctl status contentpilot-backup` shows it as failed.

```bash
sudo journalctl -u contentpilot-backup -n 5 --no-pager      # the one line per night
```

Copies that live somewhere other than this VM, at no cost:

- **Sunday ~18:10 IST: the weekly backup email** to `DIGEST_TO`: the knowledge document (`.md`) and two small CSVs
  (knowledge items: post id, topics, state, revision; saved posts: id, URL, type, status). The database itself,
  resume text and keys are never attached. An attachment over 15 MB is skipped and the email says so. The email
  also states the free disk space.
- **Download backup** (Home page, and Knowledge, Settings): a fresh gzipped copy of the whole database, made when
  you press it. Save it to the phone or laptop whenever you like. Only reachable on the tailnet.
- Free disk: `/api/health` shows `free_disk_gb` and `low_disk`; the Home page warns under 2 GB.

Paid options, not set up and not needed: a disk snapshot from the VM provider, or a Cloud Storage bucket.

**How to confirm a backup is good** (opens it read-only, never touches the live database):

```bash
sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -m scripts.restore_check --file ~/contentpilot-backups/$(ls -1 ~/contentpilot-backups | tail -1)'
```

It prints `BACKUP GOOD` with the post count, knowledge items and document revision, or `BACKUP NOT GOOD` and the
reason (damaged gzip, not a database, failed integrity check). Run it on a downloaded copy the same way.

### Restore a backup (one line)

```bash
sudo systemctl stop contentpilot-web contentpilot-api contentpilot-worker && gunzip -c /home/contentpilot/contentpilot-backups/contentpilot-YYYYMMDD-HHMMSS.sqlite3.gz | sudo -u contentpilot tee /home/contentpilot/ContentPilot/data/contentpilot.sqlite3 > /dev/null && sudo rm -f /home/contentpilot/ContentPilot/data/contentpilot.sqlite3-wal /home/contentpilot/ContentPilot/data/contentpilot.sqlite3-shm && sudo systemctl start contentpilot-web contentpilot-api contentpilot-worker
```

Pick the file with `sudo ls /home/contentpilot/contentpilot-backups` and check it first with `restore_check`. Older
copies made before Sprint 7a end in `.sqlite3` (not gzipped): use `cp` for those instead of `gunzip -c`.

## 4. The API

```bash
curl -s https://postpilot-vm.tail7aeda9.ts.net/api/health                          # no token
curl -s -X POST https://postpilot-vm.tail7aeda9.ts.net/api/ingest \
     -H "X-Ingest-Token: $INGEST_TOKEN" -H "Content-Type: application/json" \
     -d '{"urls": ["https://www.linkedin.com/posts/..."], "intent": "optional"}'
```

Missing or wrong token: 401. Each URL comes back `added`, `duplicate` (already saved, not fetched
again), `blocked` (login wall) or `failed`. Up to 50 URLs per call.

## 5. Install on Android (share target)

1. Phone: Tailscale app installed, signed in to this tailnet, connected.
2. Chrome on the phone: open `https://postpilot-vm.tail7aeda9.ts.net/share`.
3. Chrome menu ⋮ → **Install app** (or **Add to Home screen** → **Install**). Open it once.
4. LinkedIn app: on a post, **Share** → **ContentPilot** (under "More" the first time). The page
   shows the link; optionally say what you want from it; tap **Add**, then **Added - open Inbox**.

If ContentPilot isn't in the Share menu yet: open the installed app once, then fully close and reopen
Chrome; Android registers share targets when the web app is installed (`chrome://webapks` lists it).

## 6. The laptop: scan and push

Laptop `.env`: `CONTENTPILOT_VM_URL=https://postpilot-vm.tail7aeda9.ts.net` and the same
`INGEST_TOKEN` as the VM.

```powershell
venv\Scripts\python -m scripts.scan_and_push --dry-run        # scan only, prints URLs
venv\Scripts\python -m scripts.scan_and_push                  # scan + push to the VM
powershell -ExecutionPolicy Bypass -File deploy\windows\register-scan-task.ps1   # at logon + every 6 h
Get-Content data\scan_and_push.log -Tail 20
```

`scan_and_push` cannot open a database (sqlite3 is disabled in that process). The laptop's old
database is renamed `data/contentpilot.sqlite3.moved-to-vm` so nothing writes to it.

## 7. One-time data move (done once, kept for reference)

Laptop: stop the local app, back up `data/contentpilot.sqlite3`, then copy the DB, `data/notes.md`,
the resume `data/*.docx` and a `.env` with only `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`,
`SYNTHESIS_MODEL`, `OPENAI_API_KEY`, `INGEST_TOKEN` to `/home/contentpilot/ContentPilot/` (owned by
`contentpilot`, `.env` mode 600). Then set the cap and start:

```bash
sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -c "from contentpilot.db import get_connection; from contentpilot.copilot import spend; c=get_connection(); spend.set_daily_cap(c, 0.25); c.commit(); print(spend.get_daily_cap(c))"'
sudo systemctl start contentpilot-web contentpilot-api contentpilot-worker
```

## 8. Daily email, Sunday summary, keep-or-dismiss (Sprint 5)

Built inside the worker (no new service), from the database only: no model call, spend stays $0.
Times are Asia/Kolkata even though the VM clock is UTC: the daily email goes out from **07:30**, the
Sunday summary from **18:00 Sunday**. The worker checks every 5 minutes, so a restart or a late start
still sends that day, and `digest_log` (one row per kind and local day) makes it at most once.

Add these to `/home/contentpilot/ContentPilot/.env` (nano, mode stays 600; the same Gmail account PostPilot uses):

```
GMAIL_USER=...
GMAIL_APP_PASSWORD=...
DIGEST_TO=...
APP_BASE_URL=https://postpilot-vm.tail7aeda9.ts.net
```

If any is missing the worker logs one line per day (`digest not sent: missing ...`) and carries on.

```bash
# print today's email from a copy of the DB; sends nothing (laptop or VM)
sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -m scripts.send_digest --dry-run'
# send it now (still once per day; add --again to send a second one); --kind weekly for the summary
sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -m scripts.send_digest --send-now'
sudo journalctl -u contentpilot-worker -b --no-pager | grep -i digest
```

**What goes in the daily email** (a section is left out when empty; nothing at all is sent if all are empty, see also
the Sprint 7a paragraph below):
due today / overdue posts (max 10, most overdue first, grouped by type); the top 3 jobs to apply to (existing
fit scores, posted in the last 60 days, not applied / deferred / not a fit; nothing is re-scored); and
"Decide". The Sunday summary has the week's numbers (added, filed/done, archived, dismissed, jobs applied and
deferred, open by type), the top 3 jobs and "Decide".

**Sprint 7a: the email as a reading nudge.** Still no model and no API call. The daily email also has, each only
when true: **Waiting for you** (posts in the Knowledge batch, posts in the Inbox with the age of the oldest and a
link to Triage mode, time-sensitive points that may be outdated); **What the document gained** since the last email
(posts incorporated, and each topic that changed as a link to the Knowledge Read tab); and **Learn: interview
question of the day**, taken from the Interview angle points and rotated so none repeats until every one was shown
(shown ones are kept in `digest_questions`; a question counts only once the email was actually sent). Jobs show
"Fit rank #n". The subject stays short and carries the counts ("Fri 27 Nov: 2 jobs, 37 in Inbox, question"). The
Sunday summary adds "This week: N posts added to Knowledge, N incorporated, topics that grew, topics still empty"
and a low-disk line. A **weekly backup email** (Sunday 18:10) follows the summary (see Backups above), with the same
once-a-day guard and 30-minute retry. All links use `APP_BASE_URL`.

```bash
# validate the four settings and send ONE clearly labelled test email; prints exactly what is missing
sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -m scripts.send_digest --check'
# same checks, sends nothing
sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -m scripts.send_digest --check --no-send'
# what the weekly backup email would carry
sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -m scripts.send_digest --dry-run --kind backup'
```

**Two ignored reminders.** Each time a post is listed in the *due* section, `post_state.reminders_sent` goes up
by one; any action you take on it sets it back to 0. At 2 it leaves the due list and shows up under "Decide" in
the email and in a **Keep or dismiss?** strip at the top of the Inbox. **Keep** resets the counter and moves the
due date 7 days on (from today if it was overdue); **Dismiss** sets it dismissed (still found by Search).
Nothing is dismissed automatically. The jobs list is not counted, so a good job can stay in the email.

`data/notes.md` lives on the VM: the Done log has a **Download notes.md** button. "Save to notes file" is
idempotent (a post already saved is not appended twice).

**PostPilot hand-off (post ideas).** "Send to PostPilot" records the hand-off once (a second click says
already sent). **Open PostPilot ↗** is also on every post idea (Inbox, Triage mode, the Done log entry for a sent
post and Search results); one helper builds the link and the original post's text rides in the `#src=` fragment,
which never reaches a server. `python -m scripts.v3_postpilot_link_check` prints each link's parts and flags any
over 8,000 characters. It opens `http://100.78.225.111:4000/?tab=approvals&idea=<text>` in a new
tab. PostPilot pre-fills "What to post about?" and does nothing until you press Generate; the text is the post's
title plus its suggested angle, URL-encoded and cut to 500 characters (PostPilot caps at 600) with a visible note
when shortened. It needs the one-line `server/public/app.js` change in the PostPilot repo (branch
`contentpilot-idea-prefill`) to be live; it is a static file, so no restart. Change the address with
`POSTPILOT_UI_URL` in `.env`. "Save to notes file" is separate: both can be done on one post, each is recorded
once.

**Try Keep / Dismiss on the phone.** After a database backup, `python -m scripts.v3_sprint5_test_post --create`
makes one throw-away post at 2 ignored reminders (re-run it to reset it); `--remove` deletes it.


## 9. Knowledge document (Sprint 6a)

New page **Knowledge** (replaces the Prep Notebook, which retires itself after your first successful import; its
notes stay in the database). It needs no new service, no new environment variable and no extra memory beyond the
Streamlit page. The migration is automatic (`schema_migrations` version 10 on the first start after `git pull`).

**One-time, after deploying:** bring your Prep posts and `notes.md` across. This backs the database up first and
can be re-run safely.

```bash
sudo -u contentpilot -H bash -c 'cd ~/ContentPilot && venv/bin/python -m scripts.v3_knowledge_migrate'
```

**The round trip** (all on the Knowledge page, from any device on the tailnet):

1. Inbox → **Add to Knowledge** on posts you want in the document (pick topics, or leave it for one cheap suggestion
   call; unsure posts land in Unsorted and are not exported).
2. Knowledge → **Export for Claude** → download the `.md`. (Not kept by the app; export again if you lose it.)
3. Give the file to Claude in your subscription, save the reply, Knowledge → **Import** → read the diff → tick the
   confirmation → **Apply update**.
4. Wrong update? Knowledge → **Restore previous** (the posts it added become pending again). The nightly backup also
   holds the whole database.

Checks that block an import (nothing is changed): malformed or missing markers; a `[P...]` that is not in your
library; a citation that was in the document and is now neither cited nor in a `removed` note; a post of the export
that is neither cited nor `excluded` with a reason; a changed header; an export that was already imported; a stale
export (the document moved on) unless only untouched sections changed since, in which case you may apply just those
sections. Warnings (shown, not blocking): a section that became much shorter, a heading changed, a section with no
new posts that was edited (the edit is ignored).

In the document, **Established** means the best-supported points (single-source points are allowed; the source-count
tag on each bullet shows how many sources back it).

Optional setting: `knowledge.outdated_days` in the `settings` table (default 90) for the "May be outdated" flag.

**Try it on a scratch copy first** (laptop, empty database): `python -m scripts.v3_knowledge_sample --load --tag`
loads 14 sample posts (a conflict, an outdated tool claim, a promotion, a thin hot take, engineering internals, the
same post twice, and a post that tries to instruct the model). Remove them with `--remove`.

### Sprint 6b: Update now (cheap) and Run batch (strong model)

Deploy as usual (`git pull`, restart the app and the worker). Migration 12 runs by itself on the first start (a
`noted_in_rev` column, a `kind` column on exports, and a `knowledge_runs` table). No new environment variable.
The **worker must be running**: it picks up bulk runs (`journalctl -u contentpilot-worker -f` shows
`knowledge bulk run N: applied`). A bulk run holds the worker for its few minutes, so ingest waits; PostPilot is not
affected. Memory use is unchanged (one section at a time).

Settings are on Knowledge → Settings: per-run cap (default $1.00), strong model id, cheap model for quick notes. The
daily cap is still `api.daily_cap_usd`. Spend per call is in `python -m scripts.v3_spend` under `knowledge_quick` and
`knowledge_bulk`. A run that the worker never finished is marked failed after 3 hours so it cannot block the next one.

**Manual test** (laptop, scratch database or the VM after a backup): add 3 to 6 posts to Knowledge with topics, then
(1) Update now (cheap): check the notes under *New, not yet reviewed*, that the posts are still pending, and press it
again (nothing is noted twice); (2) Run batch: read the estimate, press Run, watch the status, check the revision went
up by one and only the sent posts moved; (3) Restore previous twice in a row. To check a real model against the test
set: `python -m scripts.v3_knowledge_eval --run` on an empty scratch database (it spends a few cents).

## 10. Phone and tablet (Sprint 7a)

One page for the phone steps: `docs/PHONE_SETUP.md` (install from Chrome, test a share, what to do if ContentPilot
is missing from the Share menu). There is no new service, no new environment variable and no new dependency.
Migration 13 applies by itself on the first start (it adds the `backup` mail kind to `digest_log` and the
`digest_questions` table; existing rows are kept).

- **Share from the phone** (`/share`): after a share you get the title, "Added to Inbox" and three big buttons:
  Add to Knowledge now (topic chips from the cheap tagger, one tap to confirm, same `add_to_knowledge` call as the
  Inbox), Open in ContentPilot, Share another. Sharing a link twice says "Already saved". A post behind a login is
  kept as a link (fetch status `blocked`, not yet in the Inbox) and the screen offers **Paste the text**.
  `GET /api/health` now includes `share_target`, `free_disk_gb` and `low_disk`.
- **Triage mode:** Inbox, switch on *Triage mode* or open `/Inbox?mode=triage`. One post at a time with
  Add to Knowledge, Dismiss, Mark read, Later (this session only, writes nothing) and the type button.
- **Read tab:** Knowledge opens on **Read**: pick a topic (or open `/Knowledge?topic=<id>`, the link in the email),
  For a TPM and Interview angle are open, the rest collapsed, `[P12]` links to the original post, and the search box
  filters across topics.
- **Jobs:** a compact ranked list at the top (Fit rank, role, company, your status, reason and Apply link on tap).
- **Restore check and backups:** see section 3.

