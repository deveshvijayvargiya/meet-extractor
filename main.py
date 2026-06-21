"""
Daily meeting-notes pipeline (with catch-up).

Each run processes EVERY unprocessed recording in the Drive folder that is newer
than the high-water mark (the newest createdTime processed so far, tracked in
state.json), oldest-first. So if the VM is off for days, the next run catches up
on everything it missed. processed.json guarantees nothing is ever reprocessed.

On the first run (no high-water mark yet) a floor of CATCHUP_DAYS days is used so
it doesn't pull ancient history.

Per recording it: downloads (read-only), optionally extracts audio (ffmpeg),
uploads to Soniox, transcribes (async), renders a speaker-grouped Hinglish
transcript, cleans up Soniox-side, then — when enabled — RECONCILES with Google
Meet's transcript (real speaker names + turn boundaries) before generating
structured English notes via the Claude Code CLI.

Artifacts per recording (output/<kind>_<recording-date>.*):
  transcript_  raw Soniox transcript (Hinglish, "Speaker N")
  tokens_      raw Soniox token JSON
  google_      Google segments [{name,text,start_ms,end_ms}] (when found)
  reconciled_  merged, name-attributed transcript (when Google found)
  notes_       structured English notes (from reconciled_ when available, else raw)

CLI flags:
  --dry-run            list which recording(s) WOULD be processed (and, when
                       reconciliation is on, which conferenceRecord/Doc each
                       matches), then exit — no downloads, no Soniox credits
  --all                ignore the window/high-water mark; process every
                       unprocessed video in the folder (backfill)
  --lookback-days N    override the floor for this run (consider videos created
                       in the last N days), instead of the high-water mark
  --file-id ID         process one specific Drive file id regardless of state
  --no-google          disable Google Meet reconciliation for this run (raw
                       Soniox behavior — no names added)

Designed to run unattended on a schedule. Exits 0 with no work on quiet days.
"""

import argparse
import json
import mimetypes
import os
import sys
from datetime import datetime, timedelta, timezone

import config


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def ensure_dirs():
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    os.makedirs(config.WORK_DIR, exist_ok=True)


# --------------------------------------------------------------------------- #
# State: processed file IDs (processed.json) + high-water mark (state.json)
# --------------------------------------------------------------------------- #
def load_processed():
    if os.path.exists(config.PROCESSED_FILE):
        try:
            with open(config.PROCESSED_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return set(data.get("processed_ids", []))
        except (json.JSONDecodeError, OSError):
            log("WARNING: processed.json unreadable; treating as empty.")
    return set()


def save_processed(ids):
    with open(config.PROCESSED_FILE, "w", encoding="utf-8") as f:
        json.dump({"processed_ids": sorted(ids)}, f, indent=2)


def load_state():
    if os.path.exists(config.STATE_FILE):
        try:
            with open(config.STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            log("WARNING: state.json unreadable; treating as empty.")
    return {}


def save_state(state):
    with open(config.STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def bump_high_water(state, file_meta):
    """Advance the high-water mark if this file's createdTime is the newest yet."""
    created = file_meta.get("createdTime", "")
    if created and created > state.get("high_water_mark", ""):
        state["high_water_mark"] = created
        state["high_water_file"] = file_meta.get("name")
        state["high_water_id"] = file_meta.get("id")
        state["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def recording_date(file_meta):
    """YYYY-MM-DD from the Drive file's createdTime (local tz)."""
    created = file_meta.get("createdTime")
    if created:
        try:
            dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
            return dt.astimezone().strftime("%Y-%m-%d")
        except ValueError:
            pass
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def safe_local_name(file_meta):
    """A filesystem-safe local filename for a Drive file.

    Google Meet recordings are named like "Daily Sync - 2026/06/17 11:03 IST –
    Recording" — the slashes would be read as path separators, so replace them.
    Ensure an extension (derived from mimeType) so Soniox/ffmpeg detect the
    container.
    """
    name = (file_meta.get("name") or file_meta["id"]).strip()
    name = name.replace("/", "_").replace("\\", "_").replace("\0", "_")
    root, ext = os.path.splitext(name)
    if not ext:
        mt = file_meta.get("mimeType", "") or ""
        guessed = mimetypes.guess_extension(mt) if mt else None
        if not guessed and "/" in mt:
            guessed = "." + mt.split("/", 1)[1]
        name = name + (guessed or ".mp4")
    return name


def dated_output_paths(date_str):
    """Return a dict of output paths for date_str (keys: transcript, tokens,
    notes, google, reconciled), all sharing one numeric suffix so that multiple
    recordings on the same date never overwrite each other."""
    for suffix in [""] + [f"_{i}" for i in range(2, 100)]:
        paths = {
            "transcript": os.path.join(config.OUTPUT_DIR, f"transcript_{date_str}{suffix}.md"),
            "tokens":     os.path.join(config.OUTPUT_DIR, f"tokens_{date_str}{suffix}.json"),
            "notes":      os.path.join(config.OUTPUT_DIR, f"notes_{date_str}{suffix}.md"),
            "google":     os.path.join(config.OUTPUT_DIR, f"google_{date_str}{suffix}.json"),
            "reconciled": os.path.join(config.OUTPUT_DIR, f"reconciled_{date_str}{suffix}.md"),
        }
        if not any(os.path.exists(p) for p in paths.values()):
            return paths
    raise RuntimeError(f"Too many outputs already exist for date {date_str}.")


def _reconciled_header(file_meta, date_str, desc):
    return (f"# Reconciled transcript — {file_meta['name']}\n"
            f"Recording date: {date_str}\n"
            f"Google source: {desc.get('kind')} — {desc.get('label')}\n\n")


def _utc_floor_iso(days):
    dt = datetime.now(timezone.utc) - timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def select_recordings(service, folder_id, args, processed, state):
    """Decide which recordings to process this run, oldest-first.

    Returns (selected, mode_description).
    """
    import gdrive

    if args.file_id:
        meta = gdrive.get_file_meta(service, args.file_id)
        return [meta], f"--file-id {args.file_id} (forced, ignores state)"

    if args.all:
        vids = gdrive.list_videos(service, folder_id, created_after=None)
        mode = "--all (every unprocessed video in folder)"
    elif args.lookback_days is not None:
        floor = _utc_floor_iso(args.lookback_days)
        vids = gdrive.list_videos(service, folder_id, created_after=floor)
        mode = f"--lookback-days {args.lookback_days} (since {floor})"
    elif state.get("high_water_mark"):
        hwm = state["high_water_mark"]
        vids = gdrive.list_videos(service, folder_id, created_after=hwm)
        mode = f"catch-up since high-water mark {hwm}"
    else:
        floor = _utc_floor_iso(config.CATCHUP_DAYS)
        vids = gdrive.list_videos(service, folder_id, created_after=floor)
        mode = f"first run: last {config.CATCHUP_DAYS} day(s) (since {floor})"

    selected = [v for v in vids if v["id"] not in processed]
    return selected, mode


def list_all_videos(service, folder_id):
    """Every video in the folder, oldest-first (for diagnostics)."""
    import gdrive
    return gdrive.list_videos(service, folder_id, created_after=None)


# --------------------------------------------------------------------------- #
# Per-recording processing
# --------------------------------------------------------------------------- #
def process_one(service, file_meta, args, creds, google_enabled):
    """Run the full pipeline for one recording. Returns the notes path on success."""
    import audio
    import gdrive
    import glossary
    import transcript as transcript_mod
    import notes
    from soniox_client import SonioxClient

    file_id = file_meta["id"]
    date_str = recording_date(file_meta)
    paths = dated_output_paths(date_str)

    # --- download -------------------------------------------------------- #
    local_video = os.path.join(config.WORK_DIR, safe_local_name(file_meta))
    log(f"  Downloading: {file_meta['name']} ...")
    gdrive.download_file(service, file_id, local_video)

    # --- audio prep ------------------------------------------------------ #
    upload_path, converted = audio.prepare_audio(local_video, config.WORK_DIR)
    log(f"  Uploading {'extracted audio' if converted else 'original video'}: "
        f"{os.path.basename(upload_path)}")

    # --- transcribe ------------------------------------------------------ #
    terms = glossary.load_terms()
    if terms:
        log(f"  Loaded {len(terms)} glossary term(s) for Soniox context.")

    client = SonioxClient()
    soniox_file_id = None
    transcription_id = None
    try:
        soniox_file_id = client.upload_file(upload_path)
        log(f"  Soniox file id: {soniox_file_id}")
        transcription_id = client.create_transcription(soniox_file_id, terms=terms)
        log(f"  Transcription id: {transcription_id}; polling...")
        client.wait_until_done(
            transcription_id,
            on_poll=lambda s: log(f"    status: {s}"),
        )
        result = client.get_transcript(transcription_id)
    finally:
        if transcription_id:
            client.delete_transcription(transcription_id)
        if soniox_file_id:
            client.delete_file(soniox_file_id)
        log("  Cleaned up Soniox file + transcription.")

    tokens = result.get("tokens", [])
    with open(paths["tokens"], "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    log(f"  Saved tokens -> {paths['tokens']}")

    rendered = transcript_mod.render(tokens)
    header = (f"# Transcript — {file_meta['name']}\n"
              f"Recording date: {date_str}\n\n")
    with open(paths["transcript"], "w", encoding="utf-8") as f:
        f.write(header + rendered)
    log(f"  Saved transcript -> {paths['transcript']}")

    # --- empty/silent recording: placeholder, skip everything else ------- #
    if not rendered.strip():
        log("  Transcript is empty (no speech detected); skipping Claude notes.")
        placeholder = (
            "# Meeting Notes\n\n"
            "_No speech was detected in this recording, so there is nothing to "
            "summarize. (Soniox returned an empty transcript.)_\n"
        )
        with open(paths["notes"], "w", encoding="utf-8") as f:
            f.write(placeholder)
        log(f"  Saved placeholder notes -> {paths['notes']}")
        return paths["notes"]

    # --- Google reconciliation (runs AFTER Soniox, BEFORE notes) --------- #
    notes_source = rendered  # default: raw Soniox (also the --no-google path)
    if google_enabled:
        import meet
        import reconcile

        log(f"  Acquiring Google transcript (source={config.GOOGLE_SOURCE})...")
        try:
            segments, desc = meet.acquire(creds, service, file_meta)
        except Exception as exc:  # noqa: BLE001 - never let Google break the pipeline
            segments, desc = None, {"kind": "none", "detail": f"error: {exc}"}
            log(f"  WARNING: Google acquisition failed: {exc}")

        if segments:
            log(f"  Google source: {desc['kind']} — {desc.get('label')} "
                f"({desc.get('time')}); {len(segments)} segment(s).")
            with open(paths["google"], "w", encoding="utf-8") as f:
                json.dump({"source": desc, "segments": segments}, f,
                          ensure_ascii=False, indent=2)
            log(f"  Saved Google segments -> {paths['google']}")

            # Step 1: deterministic timestamp-based speaker mapping.
            mapping, used_ts, off = reconcile.deterministic_speaker_map(tokens, segments)
            if used_ts and mapping:
                pretty = ", ".join(f"Speaker {k}->{v}"
                                   for k, v in sorted(mapping.items(), key=lambda x: str(x[0])))
                log(f"  Deterministic map (offset {off/1000:+.1f}s): {pretty}")
            elif not used_ts:
                log("  No usable timestamps (Doc fallback); skipping to Claude pass.")
            else:
                log("  Deterministic map: no confident speaker assignment.")

            soniox_for_merge = reconcile.render_relabeled(tokens, mapping) if mapping else rendered

            # Draft reconciled = (name-mapped) Soniox transcript.
            with open(paths["reconciled"], "w", encoding="utf-8") as f:
                f.write(_reconciled_header(file_meta, date_str, desc) + soniox_for_merge)
            log(f"  Saved draft reconciled -> {paths['reconciled']}")

            # Step 2: Claude reconciliation/merge pass.
            if config.RECONCILE_WITH_CLAUDE:
                log("  Running Claude reconciliation pass (Soniox words + Google speakers)...")
                google_text = reconcile.render_google(segments)
                merged = reconcile.claude_merge(soniox_for_merge, google_text)
                with open(paths["reconciled"], "w", encoding="utf-8") as f:
                    f.write(_reconciled_header(file_meta, date_str, desc) + merged)
                log(f"  Overwrote reconciled (Claude merge) -> {paths['reconciled']}")
                notes_source = merged
            else:
                notes_source = soniox_for_merge
        else:
            log(f"  No Google transcript ({desc.get('detail')}); "
                "falling back to raw Soniox transcript.")
    else:
        log("  Google reconciliation disabled (--no-google / config); using raw Soniox.")

    # --- notes via Claude Code (from reconciled when available) ---------- #
    log("  Generating English notes via Claude Code...")
    notes_text = notes.generate(notes_source, glossary_text=glossary.raw_text())
    with open(paths["notes"], "w", encoding="utf-8") as f:
        f.write(notes_text)
    log(f"  Saved notes -> {paths['notes']}")

    return paths["notes"]


# --------------------------------------------------------------------------- #
# Orchestration
# --------------------------------------------------------------------------- #
def run(args):
    ensure_dirs()

    import gdrive

    log("Authenticating with Google (read-only)...")
    creds = gdrive.get_credentials()
    service = gdrive.drive_from_creds(creds)
    folder_id = gdrive.resolve_folder_id(service)
    log(f"Target folder: {folder_id}")

    # Decide whether Google Meet reconciliation is active this run.
    google_enabled = config.GOOGLE_RECONCILE and not args.no_google
    if args.no_google:
        log("--no-google: Google reconciliation disabled for this run (raw Soniox).")
    elif not config.GOOGLE_RECONCILE:
        log("config.GOOGLE_RECONCILE is False: reconciliation disabled (raw Soniox).")
    if google_enabled and not gdrive.has_scope(creds, config.MEET_SCOPE):
        log("WARNING: token.json is missing the Google Meet scope "
            f"({config.MEET_SCOPE}). Re-run `./.venv/bin/python authorize.py` "
            "to re-consent over the 8770 tunnel and grant it. Proceeding WITHOUT "
            "reconciliation (raw Soniox) for now.")
        google_enabled = False
    if google_enabled:
        log(f"Google reconciliation: ON (source={config.GOOGLE_SOURCE}, "
            f"claude_pass={config.RECONCILE_WITH_CLAUDE}).")

    processed = load_processed()
    state = load_state()

    selected, mode = select_recordings(service, folder_id, args, processed, state)
    log(f"Selection mode: {mode}")

    if not selected:
        log("Nothing to process.")
        allv = list_all_videos(service, folder_id)
        log(f"Folder currently contains {len(allv)} video(s):")
        for v in allv:
            done = " [already processed]" if v["id"] in processed else ""
            log(f"  - {v['createdTime']}  {v['name']}  ({v['id']}){done}")
        return 0

    log(f"{len(selected)} recording(s) to process (oldest-first):")
    for v in selected:
        log(f"  - {v['createdTime']}  {v['name']}  ({v['id']})")

    if args.dry_run:
        if google_enabled:
            import meet
            log("--dry-run: locating the Google transcript source for each "
                "recording (no Soniox, no downloads):")
            for v in selected:
                try:
                    _kind, _handle, desc = meet.locate(creds, service, v)
                except Exception as exc:  # noqa: BLE001
                    desc = {"kind": "error", "detail": str(exc)}
                when = f" @ {desc.get('time')}" if desc.get("time") else ""
                log(f"  - {v['name']}: [{desc.get('kind')}] "
                    f"{desc.get('label') or ''}{when} :: {desc.get('detail')}")
        log("--dry-run: not downloading or transcribing anything. Exiting.")
        return 0

    failures = 0
    for i, file_meta in enumerate(selected, 1):
        log(f"[{i}/{len(selected)}] Processing {file_meta['name']} "
            f"({file_meta.get('createdTime')})")
        try:
            process_one(service, file_meta, args, creds, google_enabled)
        except Exception as exc:  # noqa: BLE001 - keep going through the batch
            failures += 1
            log(f"  ERROR processing {file_meta['name']}: {exc}")
            import traceback
            traceback.print_exc()
            continue

        # Persist progress after each success so a later failure can't undo it.
        processed.add(file_meta["id"])
        save_processed(processed)
        bump_high_water(state, file_meta)
        save_state(state)
        log(f"  Marked processed. High-water mark now: "
            f"{state.get('high_water_mark')}")

    log(f"Done. Processed {len(selected) - failures}/{len(selected)} "
        f"recording(s); {failures} failure(s).")
    return 1 if failures else 0


def parse_args(argv):
    p = argparse.ArgumentParser(
        description="Daily meeting-notes pipeline with catch-up.",
    )
    p.add_argument("--dry-run", action="store_true",
                   help="List which recording(s) would be processed, then exit. "
                        "No downloads, no Soniox credits spent.")
    p.add_argument("--all", action="store_true",
                   help="Ignore the window/high-water mark; process every "
                        "unprocessed video in the folder (backfill).")
    p.add_argument("--lookback-days", type=int, default=None, metavar="N",
                   help="Override the floor for this run: consider videos created "
                        "in the last N days (instead of the high-water mark).")
    p.add_argument("--file-id", default=None, metavar="ID",
                   help="Process one specific Drive file id, regardless of state.")
    p.add_argument("--no-google", action="store_true",
                   help="Disable Google Meet reconciliation for this run; use the "
                        "raw Soniox transcript only (no real names added).")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv if argv is not None else sys.argv[1:])
    try:
        return run(args)
    except Exception as exc:  # noqa: BLE001 - top-level guard for scheduled runs
        log(f"ERROR: {exc}")
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
