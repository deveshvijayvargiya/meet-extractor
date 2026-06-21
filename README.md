# Daily Meeting Notes (Drive → Soniox → Claude Code)

A small, self-contained Python automation that, once a day on a headless Ubuntu
VM:

1. Finds the **newest meeting recording** in a Google Drive folder (read-only).
2. Transcribes it with **Soniox** (`stt-async-v5`), tuned for **Hinglish**
   (Hindi + English mixed mid-sentence) with speaker diarization + language
   identification.
3. Uses **Claude Code** (`claude -p`) to write structured **English** notes.
4. Saves dated transcript / tokens / notes files.

It runs unattended via **cron** and exits gracefully (doing nothing, exit 0) on
days with no new recording. It **never modifies anything in Drive** (scope is
`drive.readonly` only).

---

## Files produced per run

```
output/transcript_<date>.md    # raw Soniox transcript ([mm:ss] Speaker N: ...), Hinglish
output/tokens_<date>.json       # raw Soniox token JSON
output/google_<date>.json       # Google segments [{name,text,start_ms,end_ms}] (when found)
output/reconciled_<date>.md     # merged, real-name-attributed transcript (when Google found)
output/notes_<date>.md          # structured English notes (from reconciled when available)
```

`<date>` is the **recording's creation date** (from Drive). `google_` and
`reconciled_` are produced only when a Google Meet transcript is found and
reconciliation is enabled (see below); notes are generated from `reconciled_`
when it exists, otherwise from the raw Soniox transcript.

## Project layout

```
config.py                all editable settings (no secrets); loads .env via python-dotenv
gdrive.py                read-only Drive OAuth (headless) + video lookup + Doc export
authorize.py             standalone one-time headless OAuth (also auto-triggered on first run)
audio.py                 ffmpeg detection + optional mono/16 kHz mp3 extraction
soniox_client.py         Soniox async REST client (upload/create/poll/fetch/delete)
transcript.py            render tokens -> [mm:ss] Speaker N: text
meet.py                  acquire Google Meet transcript (Meet API + Drive-Doc fallback)
reconcile.py             align Soniox vs Google speakers + Claude merge pass
glossary.py              load glossary.md (terms for Soniox, context for Claude)
notes.py                 pipe transcript into `claude -p` for English notes
main.py                  the pipeline (catch-up + flags + reconciliation)
run_daily.sh             cron entry point (cd, venv, .env, PATH, run, log)
requirements.txt         Python dependencies
.env.example             template -> copy to .env (git-ignored)
credentials.json.example template -> your OAuth client as credentials.json (git-ignored)
glossary.md.example      template -> copy to glossary.md (git-ignored)
skills/                  optional Claude Code skill for manual notes
LICENSE                  MIT
```

Git-ignored (never committed): `.env`, `credentials.json`, `token.json*`,
`glossary.md`, `state.json`, `processed.json`, and the `output/ work/ logs/
sample/ .venv/` directories.

---

## One-time setup

### 1. Python venv + dependencies

```bash
git clone <your-repo-url>
cd <repo-dir>
python3 -m venv .venv          # needs python3-venv; this repo bootstraps pip if missing
.venv/bin/pip install -r requirements.txt
```

### 2. Secrets

This repo ships **`.example`** templates; the real files are git-ignored and
never committed. Copy and fill them in:

```bash
cp .env.example .env                  # then put your real SONIOX_API_KEY in .env
# place your Google OAuth client JSON as credentials.json (see below)
```

- **`.env`** holds `SONIOX_API_KEY=...`. It is git-ignored and read from the
  environment only — never hardcoded in source.
- **`credentials.json`** is your Google OAuth *Desktop app* client.
  `credentials.json.example` shows the expected shape.

To create your own Google OAuth client:

1. In **Google Cloud Console**, create/reuse a project and **enable the Google
   Drive API** *and* the **Google Meet API** (the latter powers speaker
   reconciliation).
2. **APIs & Services → Credentials → Create credentials → OAuth client ID →
   Application type: Desktop app**. Download and save as `credentials.json`.
3. ⚠️ **In `Google Auth Platform → Audience`, set the publishing status to
   "In production".** If it stays in **"Testing"**, refresh tokens expire after
   **7 days** and this unattended job starts failing weekly with an
   `invalid_grant` auth error. "In production" avoids that. (For a personal
   account you can keep yourself as the sole user; the read-only Drive scope used
   here does not require Google verification.)

### 3. Authorize Drive (headless — this VM has no browser)

The OAuth redirect must reach the VM, so **forward port 8770 over SSH** from the
machine whose browser you'll use:

```bash
ssh -L 8770:localhost:8770 <user>@<this-vm>
```

(VS Code's automatic port forwarding works too — forward port `8770`.) Then, in
that SSH session:

```bash
.venv/bin/python authorize.py
```

It prints an authorization URL. Open it in your **laptop** browser, approve the
read-only access, and the redirect comes back through the forwarded port. The
refresh token is cached to `token.json` and reused/refreshed automatically.

> You don't strictly have to run `authorize.py` — `main.py` triggers the same
> headless flow automatically on its first run. Running it explicitly just lets
> you do the one-time consent ahead of scheduling.

### 4. Fill in `glossary.md`

```bash
cp glossary.md.example glossary.md    # then edit with your names/jargon/context
```

`glossary.md` is git-ignored (it tends to hold private names + context); the
committed `glossary.md.example` documents the format. Two kinds of lines
(`#` lines and blanks are ignored):

- **Terms** — one recurring name or jargon term per plain line (people,
  products, project names). These are passed to Soniox as `context.terms` to
  improve recognition, and are also shown to Claude. Keep them short and
  specific.
- **Context** — lines starting with `>` are shown **only to Claude** (roles and
  relationships that help speaker attribution + notes); they are **not** sent to
  Soniox. e.g. `> Sasank Amavarapu — CTO and co-founder of AICV.`

### 5. ffmpeg (optional)

If `ffmpeg` is on PATH, the pipeline extracts a small mono 16 kHz mp3 before
upload (faster/cheaper). If not (the default on this VM), the original video is
uploaded directly — Soniox accepts mp4/webm. Toggle with `USE_FFMPEG` in
`config.py`.

### 6. First manual run

```bash
.venv/bin/python main.py
```

It authenticates (headless, on first run), finds the newest recording,
transcribes, and writes files into `output/`. If there is no recording in the
last `RECENT_HOURS` (default 18), it logs a message and exits 0 — that's
expected.

---

## Scheduling with cron

Run it **~45 minutes after your meeting ends** — recordings take a few minutes
to appear in Drive and transcription takes a while. `run_daily.sh` handles `cd`,
venv activation, `.env` loading, putting the `claude` binary on PATH, logging to
`logs/pipeline.log`, and two robustness measures:

- **`flock -n` single-instance lock** (`.run.lock`) — the daily run and the
  `@reboot` run can never execute at the same time; whichever loses the race
  exits 0 doing nothing.
- **Network wait** — on a cold boot the `@reboot` run polls
  `oauth2.googleapis.com` for up to ~2 minutes so it doesn't fail before DNS/
  network is ready.

Add two crontab entries (`crontab -e`) — a daily run and a catch-up-on-boot run.
Use the **absolute path** to your checkout and 45 minutes after your meeting
ends. If your VM clock isn't your local time, pin the job's timezone with
`CRON_TZ` (`@reboot` fires at boot regardless of timezone):

```cron
# meeting-notes-daily
CRON_TZ=Asia/Kolkata
45 12 * * * /ABSOLUTE/PATH/TO/REPO/run_daily.sh
@reboot /ABSOLUTE/PATH/TO/REPO/run_daily.sh
```

`MIN HOUR * * *` = every day at that time (the example runs 12:45 in the pinned
timezone). Confirm with `crontab -l`. Each run appends to `logs/pipeline.log`.
The `@reboot` entry means that if the VM was off when a meeting happened, it
catches up as soon as it powers back on.

To change the time, edit the `45 12` (minute hour) fields. Drop the `CRON_TZ`
line to schedule in the VM's own clock instead.

---

## How it decides what to process (catch-up)

- Looks in the configured folder (`DRIVE_FOLDER_ID`, else auto-find by
  `DRIVE_FOLDER_NAME = "Meet Recordings"`), including shared drives.
- Each run processes **every unprocessed `video/*` file newer than the
  high-water mark**, **oldest-first** — not just the single newest one. The
  high-water mark (the `createdTime` of the newest recording successfully
  processed) is stored in **`state.json`**.
- On the **first run** (no high-water mark yet) it only looks back
  `CATCHUP_DAYS` days (default 7) so it doesn't pull ancient history.
- `processed.json` records every file ID ever processed, so nothing is **ever
  reprocessed**, even across catch-up batches.
- **Net effect:** if the VM is off for days, the next run (daily *or* the
  `@reboot` run) catches up on all recordings missed while it was off.
- Multiple recordings on the same date get a numeric suffix
  (`transcript_<date>_2.md`, …) so a catch-up batch never overwrites earlier
  outputs.

### CLI flags

```bash
.venv/bin/python main.py                    # normal catch-up run
.venv/bin/python main.py --dry-run          # list what WOULD be processed (+ Google match), then exit (no Soniox spend)
.venv/bin/python main.py --all              # process every unprocessed video in the folder (backfill)
.venv/bin/python main.py --lookback-days 14 # override the floor: consider the last 14 days this run
.venv/bin/python main.py --file-id <ID>     # process one specific Drive file id, regardless of state
.venv/bin/python main.py --no-google        # disable Meet reconciliation this run (raw Soniox, no names)
```

`run_daily.sh` forwards args, so `./run_daily.sh --all` works too. When there's
nothing to process, the run logs every video currently in the folder (with
`createdTime` and whether it's already processed) to help you see why.

## Speaker reconciliation (Google Meet)

Soniox produces the best Hinglish wording but only guesses speaker numbers;
Google Meet knows the real speakers. After Soniox transcribes and **before**
notes are generated, the pipeline reconciles the two so words get attributed to
real names:

1. **Acquire Google's transcript** (`config.GOOGLE_SOURCE`):
   - `"api"` — the **Meet REST API** (`meet.googleapis.com/v2`): find the
     `conferenceRecord` whose start/end time is closest to the recording's
     `createdTime` (within `MEET_MATCH_WINDOW_HOURS`), pull its transcript
     entries, and resolve each entry's participant to a display name
     (`signedinUser` → `anonymousUser` → `phoneUser`). Falls back to the Doc
     method if the API has no record/transcript.
   - `"doc"` — skip the API; find the Meet **transcript Google Doc** in Drive,
     export it as text (`files.export`), and parse `Name: text` turns
     (timestamps may be coarse/absent — acceptable).
   - If **neither** yields a transcript, it logs that and uses the raw Soniox
     transcript (no names added).
   Google segments are saved to `google_<date>.json`.
2. **Deterministic speaker mapping** (only when timestamps exist): estimate one
   time offset between Soniox token times and Google segments (searching
   ±`RECONCILE_OFFSET_SEARCH_S`) that maximizes overlap, then assign each Soniox
   speaker the Google name it overlaps most. Relabels turns, keeping Soniox's
   words. Saved as a draft `reconciled_<date>.md`.
3. **Claude merge pass** (`config.RECONCILE_WITH_CLAUDE`): pipes BOTH transcripts
   to `claude -p` to produce one clean transcript — Google for who/turns, Soniox
   for exact Hinglish wording, `[unclear]` for genuine ambiguity — overwriting
   `reconciled_<date>.md`. Notes are then generated from it.

**Requires** the `meetings.space.readonly` scope in `token.json` and the **Google
Meet API enabled** in the GCP project. If the scope is missing, the run logs a
warning telling you to re-run `authorize.py`, and proceeds with raw Soniox.
Disable per-run with `--no-google`, or globally with `GOOGLE_RECONCILE = False`.

## Tuning (`config.py`)

| Setting | Purpose |
| --- | --- |
| `DRIVE_FOLDER_ID` / `DRIVE_FOLDER_NAME` | which folder to scan |
| `CATCHUP_DAYS` | first-run lookback floor (default 7) before any high-water mark exists |
| `INCLUDE_SHARED` | search shared drives / shared items |
| `AUTH_PORT` | headless OAuth redirect port (default 8770) |
| `USE_FFMPEG`, `FFMPEG_AUDIO_BITRATE` | audio extraction |
| `SONIOX_MODEL`, `LANGUAGE_HINTS` | transcription model + language hints |
| `POLL_INTERVAL_SECONDS`, `POLL_TIMEOUT_SECONDS` | async polling |
| `CLAUDE_CMD`, `CLAUDE_MODEL`, `CLAUDE_TIMEOUT_SECONDS` | note generation |
| `GOOGLE_RECONCILE` | master on/off for Meet reconciliation (`--no-google` overrides per run) |
| `GOOGLE_SOURCE` | `"api"` (Meet API first, Doc fallback) or `"doc"` (Doc only) |
| `RECONCILE_WITH_CLAUDE` | run the Claude merge pass (else only deterministic relabel) |
| `MEET_MATCH_WINDOW_HOURS` | match a conferenceRecord/Doc within ± this of the recording time |
| `RECONCILE_OFFSET_SEARCH_S` | ± seconds searched to align Soniox vs Google timestamps |

## Troubleshooting

- **`invalid_grant` / weekly auth failures** → your OAuth app is in "Testing".
  Set Audience to "In production", delete `token.json`, re-run `authorize.py`.
- **No URL appears / redirect hangs** → port 8770 isn't forwarded. Re-SSH with
  `-L 8770:localhost:8770` (or forward 8770 in VS Code) before authorizing.
- **`SONIOX_API_KEY ... not set`** → ensure `.env` exists with the key; cron runs
  via `run_daily.sh` which loads it. For manual runs, `config.py` also loads
  `.env`.
- **`No Drive folder named 'Meet Recordings'`** → set `DRIVE_FOLDER_ID` to the
  exact folder ID (from the folder's URL) in `config.py`.
- **`claude` not found in cron** → by default the pipeline runs `claude` from
  `PATH`, and `run_daily.sh` adds `$HOME/.local/bin` to `PATH`. If your `claude`
  lives elsewhere, set `CLAUDE_CMD` to its absolute path in `.env` (e.g.
  `CLAUDE_CMD=/opt/claude/bin/claude`), or export `CLAUDE_BIN_DIR` for
  `run_daily.sh`. Find it with `which claude`.
