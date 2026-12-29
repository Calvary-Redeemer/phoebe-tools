"""Job B, step 2: make Sunday's scripture reading doc and print the Slack post.

    python -m servers.workspace.reading_doc

Reads cache/scripture_reading.json (servers/pco/reading.py). In a Drive folder of Phoebe's own,
shared with one church address, it makes a large-print doc and keeps a log doc. Her token has
the drive.file scope, so she can only see and change files she made herself.

The writes are: create a folder, share that folder, create a doc, rewrite the log doc. Nothing
deletes, moves, or edits a reading doc once made, so pasted text is never overwritten.
The post names the passage, never the reader.

Needs WORKSPACE_TOKEN_FILE, PHOEBE_STATE_DIR, SCRIPTURE_SHARE_WITH.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx

from servers.workspace.client import GoogleClient, WorkspaceError
from shared import reading_doc_text as text
from shared.cache import STATE_DIR_VAR, read_json
from shared.safe_text import scrub

FILES = "https://www.googleapis.com/drive/v3/files"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
DOC = "application/vnd.google-apps.document"
FOLDER_NAME = "Scripture Readings (Phoebe)"
LOG_NAME = "Scripture readings log"
SHARE_VAR = "SCRIPTURE_SHARE_WITH"
CHURCH_DOMAINS = ("@redeemercolorado.com", "@redeemer.faith")
READING_FILE = "scripture_reading.json"
LOG_STATE = "scripture_log.json"


def _property(value: str) -> str:
    """Drive allows 124 bytes for an app property's key and value together."""
    return value.encode()[:100].decode(errors="ignore")


class Drive:
    def __init__(self, google: GoogleClient, *, transport: httpx.BaseTransport | None = None) -> None:
        self._google = google
        self._http = httpx.Client(timeout=30.0, transport=transport)

    def _send(self, method: str, url: str, what: str, **kwargs) -> dict:
        if not (url == FILES or url.startswith((FILES + "/", UPLOAD + "/")) or url == UPLOAD):
            raise WorkspaceError("This writer only talks to Google Drive's files API.")
        headers = {"Authorization": f"Bearer {self._google._token()}", **kwargs.pop("headers", {})}
        try:
            resp = self._http.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise WorkspaceError(f"Could not reach Google Drive while {what}: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise WorkspaceError(f"Google Drive returned HTTP {resp.status_code} while {what}.")
        return resp.json()

    def find(self, **properties: str) -> list[dict]:
        clauses = ["trashed = false"] + [
            f"appProperties has {{ key='{k}' and value='{v}' }}" for k, v in properties.items()]
        found = self._send("GET", FILES, "looking for Phoebe's files", params={
            "q": " and ".join(clauses), "orderBy": "createdTime desc",
            "fields": "files(id,webViewLink,appProperties)"})
        return found.get("files") or []

    def create_folder(self) -> dict:
        return self._send("POST", FILES, "making the folder", params={"fields": "id,webViewLink"}, json={
            "name": FOLDER_NAME, "mimeType": FOLDER, "appProperties": {"role": "scripture_folder"}})

    def ensure_shared(self, folder_id: str, address: str) -> None:
        url = f"{FILES}/{folder_id}/permissions"
        held = self._send("GET", url, "checking who can open the folder",
                          params={"fields": "permissions(emailAddress)"})
        if any((p.get("emailAddress") or "").casefold() == address.casefold()
               for p in held.get("permissions") or []):
            return
        self._send("POST", url, f"sharing the folder with {address}",
                   params={"sendNotificationEmail": "false"},
                   json={"type": "group", "role": "writer", "emailAddress": address})

    def create_doc(self, name: str, folder_id: str, html: str, properties: dict[str, str]) -> dict:
        boundary = uuid.uuid4().hex
        metadata = {"name": name, "mimeType": DOC, "parents": [folder_id], "appProperties": properties}
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n"
                f"--{boundary}\r\nContent-Type: text/html; charset=UTF-8\r\n\r\n{html}\r\n--{boundary}--\r\n")
        return self._send("POST", UPLOAD, "making the doc",
                          params={"uploadType": "multipart", "fields": "id,webViewLink"},
                          headers={"Content-Type": f"multipart/related; boundary={boundary}"},
                          content=body.encode())

    def export_html(self, file_id: str) -> str:
        """One of Phoebe's own docs as it reads now."""
        try:
            resp = self._http.get(f"{FILES}/{quote(file_id, safe='')}/export", params={"mimeType": "text/html"},
                                  headers={"Authorization": f"Bearer {self._google._token()}"})
        except httpx.HTTPError as exc:
            raise WorkspaceError(f"Could not reach Google Drive while reading the doc: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise WorkspaceError(f"Google Drive returned HTTP {resp.status_code} while reading the doc.")
        return resp.text

    def rewrite_log(self, file_id: str, html: str) -> None:
        self._send("PATCH", f"{UPLOAD}/{file_id}", "updating the log", params={"uploadType": "media"},
                   headers={"Content-Type": "text/html; charset=UTF-8"}, content=html.encode())


def _log_entries(sunday: str, passage: str) -> list[dict]:
    """Add this Sunday to the saved log (one entry a Sunday) and return all of it."""
    state = os.environ.get(STATE_DIR_VAR)
    if not state:
        raise WorkspaceError(f"{STATE_DIR_VAR} is not set, so there is nowhere to keep the log.")
    path = Path(state) / LOG_STATE
    try:
        entries = json.loads(path.read_text()) if path.exists() else []
        entries = [e for e in entries if e["sunday"] != sunday] + [{"sunday": sunday, "passage": passage}]
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".scripture_log-", suffix=".tmp")
        with os.fdopen(fd, "w") as handle:
            json.dump(entries, handle, indent=1)
        os.replace(tmp, path)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise WorkspaceError(f"Could not update the saved log ({type(exc).__name__}).") from exc
    return entries


def make(drive: Drive, reading: dict, share_with: str) -> str:
    """Make (or find) the doc for the Sunday in `reading`, update the log, and return the post."""
    sunday, passages, readers = reading["sunday"], reading["passages"], reading["readers"]
    if reading.get("problem"):
        day = text.long_day(sunday).rsplit(",", 1)[0]
        return f"⚠️ No scripture reading doc for {day}: {reading['problem']}."
    if not share_with.casefold().endswith(CHURCH_DOMAINS):
        raise WorkspaceError(f"{SHARE_VAR} must be a church address.")

    folders = drive.find(role="scripture_folder")
    folder = folders[-1] if folders else drive.create_folder()          # the oldest, if there are two
    drive.ensure_shared(folder["id"], share_with)

    passage = _property("; ".join(passages))
    made = drive.find(role="scripture_reading", sunday=sunday)
    current = next((f for f in made if f.get("appProperties", {}).get("passage") == passage), None)
    old = None
    if current is None:
        if made:
            old = made[0].get("appProperties", {}).get("passage")
        current = drive.create_doc(f"Scripture Reading {sunday}: {'; '.join(passages)}", folder["id"],
                                   text.reading_html(sunday, passages, readers),
                                   {"role": "scripture_reading", "sunday": sunday, "passage": passage})
        already = False
    else:
        already = True
    post = text.post(sunday, passages, current["webViewLink"], already=already, readers=readers, old_passage=old)

    try:                                    # the doc matters most: a log problem is one more line
        html = text.log_html(_log_entries(sunday, "; ".join(passages)))
        logs = drive.find(role="scripture_log")
        if logs:
            drive.rewrite_log(logs[-1]["id"], html)
        else:
            drive.create_doc(LOG_NAME, folder["id"], html, {"role": "scripture_log"})
    except WorkspaceError as exc:
        post += f"\n⚠️ The readings log wasn't updated: {exc}"
    return post


def main() -> int:
    try:
        reading, reason = read_json(READING_FILE, what="Sunday's readings", rerun="servers.pco.reading")
        if reading is None:
            raise WorkspaceError(reason)
        share_with = os.environ.get(SHARE_VAR, "").strip()
        print(scrub(make(Drive(GoogleClient.from_env()), reading, share_with)))
    except Exception as exc:
        safe = isinstance(exc, RuntimeError)
        print(f"⚠️ The scripture reading doc wasn't made: {exc if safe else type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
