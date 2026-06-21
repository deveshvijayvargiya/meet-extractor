"""
Soniox async Speech-to-Text REST client.

Flow (https://api.soniox.com):
  upload   POST   /v1/files                          -> {"id", "filename"}
  create   POST   /v1/transcriptions                 -> {"id", "status"}
  poll     GET    /v1/transcriptions/{id}            -> {"status", "error_message"}
  fetch    GET    /v1/transcriptions/{id}/transcript -> {"tokens": [...], "text"}
  cleanup  DELETE /v1/transcriptions/{id}
           DELETE /v1/files/{id}

API key is read from the SONIOX_API_KEY environment variable (never hardcoded).
"""

import os
import time

import requests

import config


class SonioxError(RuntimeError):
    pass


class SonioxClient:
    def __init__(self, api_key=None, base_url=None):
        self.api_key = api_key or os.environ.get("SONIOX_API_KEY")
        if not self.api_key:
            raise SonioxError("SONIOX_API_KEY environment variable is not set.")
        self.base_url = (base_url or config.SONIOX_BASE_URL).rstrip("/")
        self._auth = {"Authorization": f"Bearer {self.api_key}"}

    # ----- low level ------------------------------------------------------- #
    def _url(self, path):
        return f"{self.base_url}{path}"

    def _check(self, resp):
        if resp.status_code >= 400:
            raise SonioxError(f"{resp.request.method} {resp.url} -> "
                              f"{resp.status_code}: {resp.text[:500]}")
        return resp

    # ----- steps ----------------------------------------------------------- #
    def upload_file(self, path):
        """POST /v1/files (multipart). Returns the file id."""
        with open(path, "rb") as fh:
            resp = requests.post(
                self._url("/v1/files"),
                headers=self._auth,
                files={"file": (os.path.basename(path), fh)},
                timeout=600,
            )
        data = self._check(resp).json()
        return data["id"]

    def create_transcription(self, file_id, terms=None):
        """POST /v1/transcriptions. Returns the transcription id."""
        body = {
            "file_id": file_id,
            "model": config.SONIOX_MODEL,
            "language_hints": config.LANGUAGE_HINTS,
            "enable_speaker_diarization": config.ENABLE_SPEAKER_DIARIZATION,
            "enable_language_identification": config.ENABLE_LANGUAGE_IDENTIFICATION,
        }
        if terms:
            # context.terms is an array of strings (glossary / recurring names).
            body["context"] = {"terms": list(terms)}

        resp = requests.post(
            self._url("/v1/transcriptions"),
            headers={**self._auth, "Content-Type": "application/json"},
            json=body,
            timeout=60,
        )
        return self._check(resp).json()["id"]

    def get_transcription(self, transcription_id):
        """GET /v1/transcriptions/{id}."""
        resp = requests.get(
            self._url(f"/v1/transcriptions/{transcription_id}"),
            headers=self._auth,
            timeout=60,
        )
        return self._check(resp).json()

    def wait_until_done(self, transcription_id, on_poll=None):
        """Poll until status is 'completed'; raise on 'error' or timeout."""
        deadline = time.monotonic() + config.POLL_TIMEOUT_SECONDS
        while True:
            info = self.get_transcription(transcription_id)
            status = info.get("status")
            if on_poll:
                on_poll(status)
            if status == "completed":
                return info
            if status == "error":
                raise SonioxError(
                    f"Transcription failed: {info.get('error_message')}"
                )
            if time.monotonic() > deadline:
                raise SonioxError(
                    f"Timed out after {config.POLL_TIMEOUT_SECONDS}s "
                    f"(last status: {status})."
                )
            time.sleep(config.POLL_INTERVAL_SECONDS)

    def get_transcript(self, transcription_id):
        """GET /v1/transcriptions/{id}/transcript. Returns the full JSON."""
        resp = requests.get(
            self._url(f"/v1/transcriptions/{transcription_id}/transcript"),
            headers=self._auth,
            timeout=120,
        )
        return self._check(resp).json()

    def delete_transcription(self, transcription_id):
        try:
            requests.delete(
                self._url(f"/v1/transcriptions/{transcription_id}"),
                headers=self._auth, timeout=60,
            )
        except requests.RequestException:
            pass

    def delete_file(self, file_id):
        try:
            requests.delete(
                self._url(f"/v1/files/{file_id}"),
                headers=self._auth, timeout=60,
            )
        except requests.RequestException:
            pass
