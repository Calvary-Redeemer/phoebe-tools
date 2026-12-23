"""Read the Sermon Website Uploads folder with a service account that can only view it.

The folder sits in a shared drive, so every listing and download says so (supportsAllDrives,
includeItemsFromAllDrives); without those Drive answers as if the folder were empty. Three
GETs and the token request are all this module sends: it cannot change anything in Drive.
"""
from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree
from xml.parsers import expat

import httpx
import jwt

from shared import website

API = "https://www.googleapis.com/drive/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
FOLDER_NAME = "Sermon Website Uploads"
FOLDER_TYPE = "application/vnd.google-apps.folder"
ALL_DRIVES = {"supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DriveError(RuntimeError):
    """Drive couldn't be read. Message is safe to show in Slack."""


class Drive:
    def __init__(self, key_file: str | Path, folder_id: str = "", *, transport: httpx.BaseTransport | None = None):
        self._key = json.loads(Path(key_file).read_text())
        self.folder_id = folder_id
        self._http = httpx.Client(timeout=60.0, transport=transport)
        self._token, self._until = "", 0.0

    def _headers(self) -> dict[str, str]:
        now = int(time.time())
        if now > self._until:
            assertion = jwt.encode({"iss": self._key["client_email"], "scope": SCOPE, "aud": TOKEN_URL,
                                    "iat": now, "exp": now + 3600}, self._key["private_key"], algorithm="RS256")
            resp = self._http.post(TOKEN_URL, data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
            if resp.status_code != 200:
                raise DriveError(f"Google refused the service account's sign-in (HTTP {resp.status_code}).")
            self._token, self._until = resp.json()["access_token"], now + 3000
        return {"Authorization": f"Bearer {self._token}"}

    def _get(self, path: str, params: dict) -> httpx.Response:
        try:
            resp = self._http.get(f"{API}{path}", params=params, headers=self._headers())
        except httpx.HTTPError as exc:
            raise DriveError(f"Could not reach Google Drive: {type(exc).__name__}.") from exc
        if resp.status_code != 200:
            raise DriveError(f"Google Drive returned HTTP {resp.status_code}.")
        return resp

    def _list(self, query: str) -> list[dict]:
        found, page = [], None
        while True:
            params = {**ALL_DRIVES, "q": query, "pageSize": 100,
                      "fields": "nextPageToken,files(id,name,mimeType,createdTime,modifiedTime,size)"}
            if page:
                params["pageToken"] = page
            data = self._get("/files", params).json()
            found.extend(data.get("files") or [])
            page = data.get("nextPageToken")
            if not page:
                return found

    def folder(self) -> str:
        """The configured folder, or the one folder of that name shared with this account."""
        if not self.folder_id:
            folders = self._list(f"mimeType='{FOLDER_TYPE}' and name='{FOLDER_NAME}' and trashed=false")
            if len(folders) != 1:
                raise DriveError(f"Expected one folder named {FOLDER_NAME} shared with the service account, "
                                 f"found {len(folders)}. Set WEBSITE_FOLDER_ID.")
            self.folder_id = folders[0]["id"]
        return self.folder_id

    def files(self) -> list[dict]:
        return self._list(f"'{self.folder()}' in parents and trashed=false")

    def download(self, record: dict) -> bytes:
        """A file's bytes; a Google Doc comes as plain text."""
        if int(record.get("size") or 0) > website.MAX_SLIDES_BYTES:
            raise DriveError(f"{record.get('name')} is larger than {website.MAX_SLIDES_BYTES // 1024 // 1024} MB.")
        if record.get("mimeType") == website.GOOGLE_DOC:
            return self._get(f"/files/{record['id']}/export", {"mimeType": "text/plain"}).content
        return self._get(f"/files/{record['id']}", {"alt": "media", "supportsAllDrives": "true"}).content


def _parse_without_dtd(data: bytes) -> ElementTree.Element:
    """Parse a Word file's XML, refusing any that declares a DTD. Word never writes one, and a
    DTD's entities are how a small file balloons in memory. The parser itself is asked, so a
    different text encoding can't hide the declaration."""
    def refuse(*_):
        raise ValueError("the Word file declares a DTD, which Word never does")

    check = expat.ParserCreate()
    check.StartDoctypeDeclHandler = refuse
    check.Parse(data, True)
    return ElementTree.fromstring(data)


def question_lines(record: dict, data: bytes) -> list[tuple[str, bool]]:
    """(text, is a list item) for each line of a questions file."""
    name = str(record.get("name") or "").casefold()
    if record.get("mimeType") != website.GOOGLE_DOC and name.endswith(".docx"):
        with zipfile.ZipFile(io.BytesIO(data)) as docx:
            if docx.getinfo("word/document.xml").file_size > 5_000_000:
                raise ValueError("the Word file is unexpectedly large")
            root = _parse_without_dtd(docx.read("word/document.xml"))
        return [("".join(t.text or "" for t in p.iter(f"{_W}t")), p.find(f"{_W}pPr/{_W}numPr") is not None)
                for p in root.iter(f"{_W}p")]
    if record.get("mimeType") != website.GOOGLE_DOC and name.endswith(".pdf"):
        from pypdf import PdfReader
        text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)
    else:
        text = data.decode("utf-8-sig")
    return [(line, False) for line in text.splitlines()]


def pdf_pages(data: bytes) -> int | None:
    try:
        from pypdf import PdfReader
        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception:
        return None
