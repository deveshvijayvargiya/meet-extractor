#!/usr/bin/env python3
"""
One-time (and headless) Google Drive authorization.

Run this once to grant read-only Drive access and cache the refresh token to
token.json. The main pipeline (main.py) also triggers this automatically on its
first run, so you only need this script if you want to authorize ahead of time
or re-authorize after deleting token.json.

Because this VM has no browser, you MUST forward the auth port over SSH first:

    ssh -L 8770:localhost:8770 <user>@<this-vm>

(VS Code automatic port forwarding works too.) Then run:

    .venv/bin/python authorize.py

A URL is printed; open it in a browser on your laptop and approve. The redirect
comes back through the forwarded port and token.json is written.
"""

import sys

import config
import gdrive


def main():
    force = "--force" in sys.argv
    if force:
        print("Re-authorizing (ignoring any cached token.json)...")
    try:
        creds = gdrive.authorize(force=force)
    except Exception as exc:  # noqa: BLE001
        print(f"Authorization failed: {exc}", file=sys.stderr)
        return 1

    # Sanity check: a refresh token is required for unattended runs.
    if not getattr(creds, "refresh_token", None):
        print(
            "WARNING: no refresh token was returned. Delete token.json and "
            "re-run; if it recurs, revoke prior access at "
            "https://myaccount.google.com/permissions and try again.",
            file=sys.stderr,
        )

    print(f"\nAuthorization OK. Token cached at: {config.TOKEN_FILE}")
    print("Scope granted (read-only):", " ".join(config.DRIVE_SCOPES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
