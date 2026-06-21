"""
Editable settings for the daily meeting-notes pipeline.

NO SECRETS go in this file. Secrets are loaded from the environment / OAuth cache:
  - SONIOX_API_KEY  -> read from the environment. The .env file (git-ignored) is
                       loaded here via python-dotenv so it is available to every
                       module that imports `config`.
  - Google OAuth    -> credentials.json (you provide it) + token.json (auto-cached).
"""

import os

from dotenv import load_dotenv

# --------------------------------------------------------------------------- #
# Paths (all relative to this project directory)
# --------------------------------------------------------------------------- #
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Load .env (KEY=VALUE) into the process environment. Does nothing if absent;
# never overrides a variable that is already set in the real environment.
load_dotenv(os.path.join(BASE_DIR, ".env"))

CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json")   # you provide this
TOKEN_FILE       = os.path.join(BASE_DIR, "token.json")         # auto-created/refreshed
PROCESSED_FILE   = os.path.join(BASE_DIR, "processed.json")     # processed Drive file IDs
STATE_FILE       = os.path.join(BASE_DIR, "state.json")         # high-water mark (newest processed createdTime)
GLOSSARY_FILE    = os.path.join(BASE_DIR, "glossary.md")        # recurring names + jargon
OUTPUT_DIR       = os.path.join(BASE_DIR, "output")             # transcript/notes/tokens
WORK_DIR         = os.path.join(BASE_DIR, "work")               # temp downloads / audio

# --------------------------------------------------------------------------- #
# Google Drive (READ-ONLY)
# --------------------------------------------------------------------------- #
# Read-only scopes ONLY. Never modify anything in Drive or Meet.
# Single source of truth: authorize.py and gdrive.py both import this list.
MEET_SCOPE = "https://www.googleapis.com/auth/meetings.space.readonly"
DRIVE_SCOPES = [
    "https://www.googleapis.com/auth/drive.readonly",
    MEET_SCOPE,
]

# If you know the exact folder, paste its ID here (from the folder URL) and it
# wins over DRIVE_FOLDER_NAME. Leave as None to auto-find by name.
DRIVE_FOLDER_ID = None

# Auto-find a folder with this name when DRIVE_FOLDER_ID is None.
DRIVE_FOLDER_NAME = "Meet Recordings"

# Catch-up behaviour: each run processes EVERY unprocessed recording newer than
# the high-water mark (newest createdTime processed so far, stored in state.json),
# oldest-first. So if the VM is off for days, the next run catches up on all
# recordings it missed. On the very FIRST run (no high-water mark yet), this is
# the floor — only recordings from the last CATCHUP_DAYS days are considered, so
# it doesn't pull ancient history. Override per-run with `--lookback-days N`;
# ignore the window entirely with `--all` (backfill).
CATCHUP_DAYS = 7

# Search shared drives / shared-with-me items too.
INCLUDE_SHARED = True

# --------------------------------------------------------------------------- #
# Headless OAuth (this VM has no browser)
# --------------------------------------------------------------------------- #
# InstalledAppFlow.run_local_server listens on this port and prints the auth URL
# instead of opening a browser. You must forward this port over SSH so the
# redirect from your laptop's browser reaches the VM:
#     ssh -L 8770:localhost:8770 user@vm
# (VS Code's automatic port forwarding works too.)
# NOTE: 8765 was occupied by an existing tunnel on this VM, so we use 8770.
AUTH_PORT = 8770

# --------------------------------------------------------------------------- #
# Audio
# --------------------------------------------------------------------------- #
# If ffmpeg is found on PATH and this is True, extract a mono 16 kHz mp3 before
# upload (smaller, faster). Otherwise the original video is uploaded directly
# (Soniox accepts mp4 / webm). ffmpeg presence is auto-detected at run time;
# set this to False to force uploading the original even when ffmpeg exists.
USE_FFMPEG = True
FFMPEG_AUDIO_BITRATE = "64k"

# --------------------------------------------------------------------------- #
# Soniox (async transcription)  -- https://api.soniox.com
# --------------------------------------------------------------------------- #
SONIOX_BASE_URL = "https://api.soniox.com"
SONIOX_MODEL = "stt-async-v5"
LANGUAGE_HINTS = ["en", "hi"]          # Hinglish: English + Hindi
ENABLE_SPEAKER_DIARIZATION = True
ENABLE_LANGUAGE_IDENTIFICATION = True

# Polling for async job completion.
POLL_INTERVAL_SECONDS = 10
POLL_TIMEOUT_SECONDS = 3600            # give up after 1 hour

# --------------------------------------------------------------------------- #
# Notes (via Claude Code CLI)
# --------------------------------------------------------------------------- #
# The claude binary. Default resolves `claude` from PATH (run_daily.sh adds
# $HOME/.local/bin to PATH so cron's minimal PATH still finds it). To pin an
# absolute path, set CLAUDE_CMD in .env (e.g. CLAUDE_CMD=/opt/claude/bin/claude).
# notes.py resolves a bare name via PATH and falls back gracefully.
CLAUDE_CMD = os.environ.get("CLAUDE_CMD", "claude")
# Optional model override passed as `--model`. None = use Claude Code's default.
CLAUDE_MODEL = None
# Max seconds to wait for note generation.
CLAUDE_TIMEOUT_SECONDS = 900

# --------------------------------------------------------------------------- #
# Google Meet reconciliation
# --------------------------------------------------------------------------- #
# Soniox gives the best Hinglish words but only guessed speaker numbers; Google
# Meet knows the real speakers. When enabled, the pipeline acquires Google's
# transcript and reconciles the two so words are attributed to real names.
#
# Master switch. False -> behave exactly like the old raw-Soniox pipeline.
# The --no-google CLI flag disables this for a single run.
GOOGLE_RECONCILE = True

# Where to get Google's transcript:
#   "api" -> Meet REST API first (https://meet.googleapis.com/v2), Doc fallback
#   "doc" -> skip the API; only look for the Meet transcript Google Doc in Drive
GOOGLE_SOURCE = "api"

# Run the Claude reconciliation/merge pass (step 2.2). If False, only the
# deterministic timestamp-based speaker relabel is used (when timestamps exist).
RECONCILE_WITH_CLAUDE = True

# Match a conferenceRecord / transcript Doc whose time is within this many hours
# of the recording's createdTime.
MEET_MATCH_WINDOW_HOURS = 3

# Deterministic alignment: search this many seconds (+/-) for the time offset
# between Soniox token timestamps and Google segment timestamps.
RECONCILE_OFFSET_SEARCH_S = 90

# Informational: the Meet REST API base (the client uses the discovery service).
MEET_API_BASE = "https://meet.googleapis.com/v2"
