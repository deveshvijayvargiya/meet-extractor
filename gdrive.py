"""
Read-only Google Drive access: headless OAuth installed-app flow + newest-video
lookup.

Never writes/modifies/deletes anything in Drive. Scope is drive.readonly only.

Headless auth: this VM has no browser, so run_local_server is told NOT to open
one (open_browser=False). It prints the authorization URL and waits on
config.AUTH_PORT for the redirect. You must forward that port over SSH:
    ssh -L 8770:localhost:8770 user@this-vm
so the redirect from your laptop's browser reaches the VM.
"""

import io
import os

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload

import config


_AUTH_PROMPT = (
    "\n"
    "=========================== GOOGLE AUTHORIZATION ===========================\n"
    "This VM has no browser. Before continuing, forward port {port} over SSH so\n"
    "the OAuth redirect can reach this VM:\n"
    "\n"
    "    ssh -L {port}:localhost:{port} <user>@<this-vm>\n"
    "\n"
    "(VS Code's automatic port forwarding also works.) Then open this URL in a\n"
    "browser ON YOUR LAPTOP and approve the read-only Drive access:\n"
    "\n"
    "{{url}}\n"
    "\n"
    "Waiting for the redirect on http://localhost:{port} ...\n"
    "============================================================================\n"
).format(port=config.AUTH_PORT)


def authorize(force=False):
    """
    Run the headless OAuth flow and cache credentials to token.json.

    Returns valid Credentials. Reuses/refreshes the cached token unless force=True.
    Safe to call from both authorize.py and the main pipeline (first-run trigger).
    """
    creds = None
    if not force and os.path.exists(config.TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(config.TOKEN_FILE, config.DRIVE_SCOPES)

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        # Silent refresh — no browser needed.
        creds.refresh(Request())
    else:
        if not os.path.exists(config.CREDENTIALS_FILE):
            raise FileNotFoundError(
                f"Missing {config.CREDENTIALS_FILE}. Download an OAuth 'Desktop app' "
                "client from Google Cloud Console and save it as credentials.json."
            )
        flow = InstalledAppFlow.from_client_secrets_file(
            config.CREDENTIALS_FILE, config.DRIVE_SCOPES
        )
        # Headless: do NOT open a browser; print the URL and wait on AUTH_PORT.
        creds = flow.run_local_server(
            host="localhost",
            port=config.AUTH_PORT,
            open_browser=False,
            authorization_prompt_message=_AUTH_PROMPT,
            success_message=(
                "Authorization complete. You may close this browser tab and "
                "return to the VM."
            ),
        )

    with open(config.TOKEN_FILE, "w", encoding="utf-8") as f:
        f.write(creds.to_json())
    return creds


def get_credentials():
    """Authenticate (cached token, auto-refresh, headless first-run) and return
    the raw Credentials (so the same creds can build both Drive and Meet)."""
    return authorize()


def drive_from_creds(creds):
    """Build a Drive v3 client from existing credentials."""
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def get_service():
    """Authenticate and return a Drive API client (back-compat convenience)."""
    return drive_from_creds(get_credentials())


def has_scope(creds, scope):
    """True if the credentials were granted `scope`."""
    return scope in (getattr(creds, "scopes", None) or [])


def _list_kwargs(query, **extra):
    """Common list() kwargs, including shared-drive support when configured."""
    kwargs = {
        "q": query,
        "fields": "files(id, name, mimeType, createdTime, size)",
        "orderBy": "createdTime desc",
        "pageSize": 25,
    }
    if config.INCLUDE_SHARED:
        kwargs.update(
            supportsAllDrives=True,
            includeItemsFromAllDrives=True,
            corpora="allDrives",
        )
    kwargs.update(extra)
    return kwargs


def resolve_folder_id(service):
    """Return the target folder ID: explicit config wins, else find by name."""
    if config.DRIVE_FOLDER_ID:
        return config.DRIVE_FOLDER_ID

    query = (
        "mimeType = 'application/vnd.google-apps.folder' "
        f"and name = '{config.DRIVE_FOLDER_NAME}' and trashed = false"
    )
    resp = service.files().list(**_list_kwargs(query)).execute()
    folders = resp.get("files", [])
    if not folders:
        raise RuntimeError(
            f"No Drive folder named '{config.DRIVE_FOLDER_NAME}' found. "
            "Set config.DRIVE_FOLDER_ID to the exact folder ID instead."
        )
    return folders[0]["id"]


def list_videos(service, folder_id, created_after=None):
    """
    Return ALL video files in `folder_id`, oldest-first by createdTime.

    If `created_after` (an RFC-3339 / Drive ISO string, e.g. "2026-06-19T05:30:00Z")
    is given, only files created strictly after it are returned. Paginates so
    large backfills aren't truncated. Read-only.
    """
    query = (
        f"'{folder_id}' in parents and trashed = false "
        "and mimeType contains 'video/'"
    )
    if created_after:
        query += f" and createdTime > '{created_after}'"

    videos = []
    page_token = None
    while True:
        kwargs = _list_kwargs(query, pageToken=page_token) if page_token else _list_kwargs(query)
        # Ask for the nextPageToken too.
        kwargs["fields"] = "nextPageToken, files(id, name, mimeType, createdTime, size)"
        kwargs["pageSize"] = 100
        resp = service.files().list(**kwargs).execute()
        videos.extend(resp.get("files", []))
        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    # Defensive: keep only true video/* and sort oldest-first by createdTime.
    videos = [f for f in videos if (f.get("mimeType") or "").startswith("video/")]
    videos.sort(key=lambda f: f.get("createdTime", ""))
    return videos


def get_file_meta(service, file_id):
    """Fetch a single file's metadata by id (read-only). Used by --file-id."""
    return service.files().get(
        fileId=file_id,
        fields="id, name, mimeType, createdTime, size",
        supportsAllDrives=True,
    ).execute()


def download_file(service, file_id, dest_path):
    """Download a Drive file to dest_path (read-only get_media)."""
    request = service.files().get_media(fileId=file_id, supportsAllDrives=True)
    with io.FileIO(dest_path, "wb") as fh:
        downloader = MediaIoBaseDownload(fh, request, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            _status, done = downloader.next_chunk()
    return dest_path


def _abs_seconds_apart(iso_a, iso_b):
    from datetime import datetime
    def _p(s):
        return datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    try:
        return abs((_p(iso_a) - _p(iso_b)).total_seconds())
    except (ValueError, TypeError):
        return float("inf")


def find_transcript_doc(service, meeting_name, created_iso, window_hours):
    """Fallback source: find the Meet transcript Google Doc in Drive.

    Meet saves transcripts to the host's Drive as a Google Doc, usually named
    after the meeting with "Transcript" in the title. Picks the Doc whose
    createdTime is closest to the recording's createdTime within window_hours,
    preferring titles that share words with the meeting name. Read-only.

    Returns the Doc's file metadata dict, or None.
    """
    query = (
        "mimeType = 'application/vnd.google-apps.document' and trashed = false "
        "and name contains 'Transcript'"
    )
    kwargs = _list_kwargs(query)
    kwargs["fields"] = "files(id, name, createdTime)"
    kwargs["orderBy"] = "createdTime desc"
    resp = service.files().list(**kwargs).execute()
    docs = resp.get("files", [])

    window_s = window_hours * 3600
    # core words from the meeting name (drop the trailing "Recording")
    core = {w.lower() for w in (meeting_name or "").replace("/", " ").split()
            if len(w) > 3 and w.lower() not in ("recording", "transcript")}

    def score(doc):
        apart = _abs_seconds_apart(doc.get("createdTime"), created_iso)
        name_words = {w.lower() for w in (doc.get("name") or "").split()}
        overlap = len(core & name_words)
        return (apart, -overlap)

    candidates = [d for d in docs
                  if _abs_seconds_apart(d.get("createdTime"), created_iso) <= window_s]
    if not candidates:
        return None
    candidates.sort(key=score)
    return candidates[0]


def export_doc_text(service, doc_id):
    """Export a Google Doc as plain text (read-only files.export)."""
    data = service.files().export(fileId=doc_id, mimeType="text/plain").execute()
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data
