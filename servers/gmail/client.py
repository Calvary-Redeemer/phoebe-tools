"""Read-only Gmail client for Job C (info@ triage).

Auth: the token minted by mint_token.py for phoebe-bot@ with gmail.readonly only.

Guard rails, enforced here:
- The only data method is `get`. The single POST goes to Google's token endpoint.
- Requests go only to phoebe-bot@'s own message list, messages, and send-as addresses.
- A token that carries any scope beyond gmail.readonly is refused.
- Error messages never include mail content, addresses, or credentials.

Nothing here is an MCP tool: mail content is never handed to the AI model.
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any, Callable

import httpx

TOKEN_URL = "https://oauth2.googleapis.com/token"
MESSAGES_API = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
SEND_AS_API = "https://gmail.googleapis.com/gmail/v1/users/me/settings/sendAs"
ALLOWED_SCOPES = frozenset({"https://www.googleapis.com/auth/gmail.readonly"})
TOKEN_FILE_VAR = "GMAIL_TOKEN_FILE"
USER_AGENT = "phoebe-tools (Calvary Redeemer church admin agent)"
MAX_RETRIES = 3
# Google allows 6,000 quota units a minute for one user, and reading a whole message costs 60.
# A few reads go at once; after that they are spaced to stay near 75 a minute.
BURST_READS = 20
SECONDS_PER_READ = 0.8
RATE_WAITS = (15, 30, 60)          # long enough for the one-minute window to pass
RATE_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
REMINT = "Re-mint it with `python mint_token.py gmail` and copy it to the NAS."


class GmailError(RuntimeError):
    """A Gmail read failed. Message is safe to show in Slack (no secrets, no mail content)."""


def load_token_file(path: str | os.PathLike | None = None) -> dict[str, str]:
    path = path or os.environ.get(TOKEN_FILE_VAR)
    if not path:
        raise GmailError(f"{TOKEN_FILE_VAR} is not set, so there is no Gmail token to read.")
    try:
        data = json.loads(Path(path).read_text())
    except OSError as exc:
        raise GmailError(f"Could not read the Gmail token file ({type(exc).__name__}).") from exc
    except ValueError as exc:
        raise GmailError("The Gmail token file is not valid JSON. " + REMINT) from exc
    missing = [k for k in ("refresh_token", "client_id", "client_secret") if not data.get(k)]
    if missing:
        raise GmailError(f"The Gmail token file is missing {', '.join(missing)}. " + REMINT)
    return {k: data[k] for k in ("refresh_token", "client_id", "client_secret")}


def _rate_limited(resp: httpx.Response) -> bool:
    try:
        errors = resp.json()["error"]["errors"]
        return any(e.get("reason") in RATE_REASONS for e in errors)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


class GmailClient:
    def __init__(self, refresh_token: str, client_id: str, client_secret: str, *,
                 transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._refresh = {"grant_type": "refresh_token", "refresh_token": refresh_token,
                         "client_id": client_id, "client_secret": client_secret}
        self._http = httpx.Client(headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                                  timeout=30.0, transport=transport)
        self._sleep = sleep
        self._access_token: str | None = None
        self._reads = 0

    @classmethod
    def from_env(cls) -> "GmailClient":
        return cls(**load_token_file())

    def _token(self) -> str:
        if self._access_token:
            return self._access_token
        try:
            resp = self._http.post(TOKEN_URL, data=self._refresh)
        except httpx.HTTPError as exc:
            raise GmailError(f"Could not reach Google to sign in: {type(exc).__name__}") from exc
        if resp.status_code in (400, 401):
            raise GmailError("Google rejected Phoebe's Gmail token (revoked or expired). " + REMINT)
        if resp.status_code >= 400:
            raise GmailError(f"Google sign-in returned HTTP {resp.status_code}.")
        body = resp.json()
        if set(body.get("scope", "").split()) - ALLOWED_SCOPES:
            raise GmailError("Phoebe's Gmail token can do more than read. Refusing to use it. " + REMINT)
        self._access_token = body["access_token"]
        return self._access_token

    def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = self._http.get(url, params=params,
                                      headers={"Authorization": f"Bearer {self._token()}"})
            except httpx.HTTPError as exc:
                raise GmailError(f"Could not reach Gmail: {type(exc).__name__}") from exc
            limited = resp.status_code == 429 or (resp.status_code == 403 and _rate_limited(resp))
            if limited and attempt < MAX_RETRIES:
                self._sleep(float(resp.headers.get("Retry-After", RATE_WAITS[attempt])))
                continue
            if resp.status_code in (500, 502, 503) and attempt < MAX_RETRIES:
                self._sleep(float(resp.headers.get("Retry-After", 2 ** attempt)))
                continue
            if limited:
                raise GmailError("Gmail says Phoebe is reading too fast; the next run will try again.")
            if resp.status_code >= 400:
                raise GmailError(f"Gmail returned HTTP {resp.status_code}.")
            return resp.json()
        raise GmailError("Gmail is still busy after retries; the next run will try again.")

    def list_ids(self, query: str, *, max_pages: int = 10) -> list[str]:
        """IDs of messages matching `query`, spam included, newest first."""
        ids: list[str] = []
        page_token = None
        for _ in range(max_pages):
            params: dict[str, Any] = {"q": query, "maxResults": 100, "includeSpamTrash": "true"}
            if page_token:
                params["pageToken"] = page_token
            page = self._get(MESSAGES_API, params)
            ids.extend(m["id"] for m in page.get("messages") or [])
            page_token = page.get("nextPageToken")
            if not page_token:
                return ids
        raise GmailError("More new mail than one run can read; check the inbox by hand.")

    def message(self, message_id: str) -> dict[str, Any]:
        if not message_id.isalnum():
            raise GmailError("Gmail returned a message ID in an unexpected form.")
        self._reads += 1
        if self._reads > BURST_READS:
            self._sleep(SECONDS_PER_READ)
        return self._get(f"{MESSAGES_API}/{message_id}", {"format": "full"})

    def raw_message(self, message_id: str) -> bytes:
        """The whole message as it arrived, to attach to a forward."""
        if not message_id.isalnum():
            raise GmailError("Gmail returned a message ID in an unexpected form.")
        data = self._get(f"{MESSAGES_API}/{message_id}", {"format": "raw"}).get("raw", "")
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))

    def can_send_as(self, address: str) -> bool:
        """Whether Gmail lets this account send From `address`. Otherwise Gmail silently
        swaps in phoebe-bot@, so a reply must not be sent."""
        for entry in self._get(SEND_AS_API, {}).get("sendAs") or []:
            if str(entry.get("sendAsEmail", "")).lower() == address.lower():
                return entry.get("isPrimary") or entry.get("verificationStatus") == "accepted"
        return False

    def close(self) -> None:
        self._http.close()
