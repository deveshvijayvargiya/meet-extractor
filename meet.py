"""
Acquire Google's transcript for a recording, to reconcile against Soniox.

Two sources (config.GOOGLE_SOURCE):
  "api"  -> Meet REST API (https://meet.googleapis.com/v2), Doc fallback
  "doc"  -> only the Meet transcript Google Doc in Drive

Read-only throughout. Produces Google segments: [{name, text, start_ms, end_ms}]
where start_ms/end_ms are milliseconds relative to the conferenceRecord start
(None for the Doc fallback, which has no usable timestamps).

`locate()` does the cheap matching only (used by --dry-run); `fetch_segments()`
does the heavier entry/export retrieval. `acquire()` = locate + fetch.
"""

import re
from datetime import datetime, timedelta

from googleapiclient.discovery import build

import config
import gdrive


# --------------------------------------------------------------------------- #
# Time parsing
# --------------------------------------------------------------------------- #
def _parse(ts):
    """Parse an RFC-3339 timestamp (handles 'Z' and >6-digit fractions)."""
    if not ts:
        return None
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)  # trim nanoseconds to microseconds
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Meet API client + queries
# --------------------------------------------------------------------------- #
def get_meet_service(creds):
    return build("meet", "v2", credentials=creds, cache_discovery=False)


def _paged(request_fn, key, max_pages=10):
    """Yield items across pages. request_fn(page_token) -> request."""
    page_token = None
    pages = 0
    while True:
        resp = request_fn(page_token).execute()
        for item in resp.get(key, []):
            yield item
        page_token = resp.get("nextPageToken")
        pages += 1
        if not page_token or pages >= max_pages:
            break


def find_conference_record(meet_service, created_iso, window_hours):
    """Pick the conferenceRecord whose start/end time is closest to the
    recording's createdTime, within window_hours. Returns the record or None."""
    created = _parse(created_iso)
    if not created:
        return None
    window_s = window_hours * 3600
    best, best_d = None, None

    def req(token):
        return meet_service.conferenceRecords().list(pageSize=50, pageToken=token) \
            if token else meet_service.conferenceRecords().list(pageSize=50)

    for rec in _paged(req, "conferenceRecords"):
        ref = _parse(rec.get("startTime")) or _parse(rec.get("endTime"))
        if not ref:
            continue
        d = abs((ref - created).total_seconds())
        if d <= window_s and (best_d is None or d < best_d):
            best, best_d = rec, d
    return best


def _display_name(participant):
    for key in ("signedinUser", "anonymousUser", "phoneUser"):
        block = participant.get(key) or {}
        if block.get("displayName"):
            return block["displayName"]
    return (participant.get("name") or "Unknown").split("/")[-1]


def participants_map(meet_service, record_name):
    """{participant resource name -> display name} for a conferenceRecord."""
    out = {}

    def req(token):
        api = meet_service.conferenceRecords().participants()
        return api.list(parent=record_name, pageSize=100, pageToken=token) \
            if token else api.list(parent=record_name, pageSize=100)

    for p in _paged(req, "participants"):
        out[p.get("name")] = _display_name(p)
    return out


def api_segments(meet_service, record):
    """Build Google segments for a conferenceRecord from its transcript entries."""
    record_name = record["name"]
    pmap = participants_map(meet_service, record_name)
    rec_start = _parse(record.get("startTime"))

    def tr_req(token):
        api = meet_service.conferenceRecords().transcripts()
        return api.list(parent=record_name, pageToken=token) \
            if token else api.list(parent=record_name)

    segments = []
    for tr in _paged(tr_req, "transcripts"):
        tr_name = tr["name"]

        def en_req(token, _tr_name=tr_name):
            api = meet_service.conferenceRecords().transcripts().entries()
            return api.list(parent=_tr_name, pageSize=100, pageToken=token) \
                if token else api.list(parent=_tr_name, pageSize=100)

        for e in _paged(en_req, "transcriptEntries"):
            text = (e.get("text") or "").strip()
            if not text:
                continue
            st, et = _parse(e.get("startTime")), _parse(e.get("endTime"))
            start_ms = int((st - rec_start).total_seconds() * 1000) if (st and rec_start) else None
            end_ms = int((et - rec_start).total_seconds() * 1000) if (et and rec_start) else None
            name = pmap.get(e.get("participant")) \
                or (e.get("participant") or "Unknown").split("/")[-1]
            segments.append({"name": name, "text": text,
                             "start_ms": start_ms, "end_ms": end_ms})

    segments.sort(key=lambda s: s["start_ms"] if s["start_ms"] is not None else 0)
    return segments


# --------------------------------------------------------------------------- #
# Doc fallback parsing
# --------------------------------------------------------------------------- #
_TURN_RE = re.compile(r"^([A-Za-z0-9][\w .'\-]{0,38}?):\s+(.*\S)\s*$")


def doc_segments(text):
    """Parse a Meet transcript Doc (plain text) into 'Name: text' turns.
    Timestamps are absent (None) — acceptable per spec."""
    segments = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _TURN_RE.match(line)
        if m:
            segments.append({"name": m.group(1).strip(), "text": m.group(2).strip(),
                             "start_ms": None, "end_ms": None})
        elif segments:
            segments[-1]["text"] += " " + line  # continuation of the prior turn
    return segments


# --------------------------------------------------------------------------- #
# Orchestration: locate (cheap) then fetch (heavier)
# --------------------------------------------------------------------------- #
def locate(creds, drive_service, file_meta):
    """Identify the Google transcript source for this recording WITHOUT fetching
    the full transcript. Returns (kind, handle, descriptor).

    kind in {"api","doc","none"}; descriptor is a dict for logging.
    """
    created = file_meta.get("createdTime")
    name = file_meta.get("name", "")
    window = config.MEET_MATCH_WINDOW_HOURS

    if config.GOOGLE_SOURCE == "api":
        api_err = None
        rec = None
        meet_service = None
        try:
            meet_service = get_meet_service(creds)
            rec = find_conference_record(meet_service, created, window)
        except Exception as exc:  # noqa: BLE001 - report honestly, then try Doc
            api_err = f"Meet API error: {exc}"
        if rec:
            return ("api", {"service": meet_service, "record": rec}, {
                "kind": "api",
                "label": rec.get("name"),
                "time": rec.get("startTime"),
                "detail": f"matched conferenceRecord within {window}h of recording",
            })
        if api_err is None:
            api_err = f"no conferenceRecord within {window}h"
        doc = gdrive.find_transcript_doc(drive_service, name, created, window)
        if doc:
            return ("doc", {"doc": doc}, {
                "kind": "doc",
                "label": doc.get("name"),
                "time": doc.get("createdTime"),
                "detail": f"Drive transcript Doc within {window}h (API fallback: {api_err})",
            })
        return ("none", None, {"kind": "none",
                               "detail": f"{api_err}; no transcript Doc found"})

    # doc-only
    doc = gdrive.find_transcript_doc(drive_service, name, created, window)
    if doc:
        return ("doc", {"doc": doc}, {
            "kind": "doc", "label": doc.get("name"),
            "time": doc.get("createdTime"),
            "detail": f"doc-only: transcript Doc within {window}h",
        })
    return ("none", None, {"kind": "none", "detail": "doc-only: no transcript Doc found"})


def fetch_segments(drive_service, kind, handle):
    """Retrieve the Google segments for a located source."""
    if kind == "api":
        return api_segments(handle["service"], handle["record"])
    if kind == "doc":
        text = gdrive.export_doc_text(drive_service, handle["doc"]["id"])
        return doc_segments(text)
    return []


def acquire(creds, drive_service, file_meta):
    """Locate + fetch. Returns (segments_or_None, descriptor)."""
    kind, handle, descriptor = locate(creds, drive_service, file_meta)
    if kind == "none":
        return None, descriptor
    segments = fetch_segments(drive_service, kind, handle)
    return (segments or None), descriptor
