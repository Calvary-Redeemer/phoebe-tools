"""Send one email as Phoebe. The only caller is servers/gmail/desk.py, after a person's ✅.

Its own token, separate from the one that reads mail:
- The scope is gmail.send, plus openid/email to check whose token it is. It can't read, label,
  or delete anything. A token with any other scope, or another account's, is refused.
- The only requests are Google's token endpoint and messages/send.
- Error messages never include mail content, addresses, or credentials.
"""
from __future__ import annotations

import base64
import json
import os
from email.message import EmailMessage

import httpx

from servers.gmail.client import TOKEN_URL, USER_AGENT, GmailError, load_token_file

SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
ALLOWED_SCOPES = frozenset({SEND_SCOPE, "openid", "email", "https://www.googleapis.com/auth/userinfo.email"})
ACCOUNT = "phoebe-bot@redeemercolorado.com"


class NotSent(GmailError):
    """Gmail certainly did not take the message."""


def _email_in(id_token: str) -> str:
    """The account named in Google's ID token. It came straight from Google over TLS."""
    try:
        part = id_token.split(".")[1]
        return str(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["email"]).lower()
    except (IndexError, KeyError, ValueError, TypeError):
        return ""


class GmailSender:
    def __init__(self, refresh_token: str, client_id: str, client_secret: str, *,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._refresh = {"grant_type": "refresh_token", "refresh_token": refresh_token,
                         "client_id": client_id, "client_secret": client_secret}
        self._http = httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=30.0, transport=transport)

    @classmethod
    def from_env(cls) -> "GmailSender":
        return cls(**load_token_file(os.environ.get("GMAIL_SEND_TOKEN_FILE") or "/opt/secrets/gmail-send.token"))

    def _token(self) -> str:
        try:
            resp = self._http.post(TOKEN_URL, data=self._refresh)
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise NotSent(f"Could not sign in to send ({type(exc).__name__}).") from exc
        if resp.status_code >= 400:
            raise NotSent("Google rejected Phoebe's sending token.")
        scopes = set(body.get("scope", "").split())
        if SEND_SCOPE not in scopes or scopes - ALLOWED_SCOPES:
            raise NotSent("The sending token doesn't have exactly the send-only permission.")
        if _email_in(body.get("id_token", "")) != ACCOUNT:
            raise NotSent(f"The sending token isn't for {ACCOUNT}.")
        return body["access_token"]

    def send(self, message: EmailMessage, thread_id: str = "") -> None:
        payload = {"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()}
        if thread_id:
            payload["threadId"] = thread_id
        token = self._token()
        try:
            resp = self._http.post(SEND_URL, json=payload, headers={"Authorization": f"Bearer {token}"})
        except httpx.ConnectError as exc:
            raise NotSent("Could not reach Gmail.") from exc
        except httpx.HTTPError as exc:          # it may or may not have gone
            raise GmailError(f"Gmail didn't answer ({type(exc).__name__}).") from exc
        if 400 <= resp.status_code < 500:
            raise NotSent(f"Gmail refused the message (HTTP {resp.status_code}).")
        if resp.status_code >= 500:
            raise GmailError(f"Gmail returned HTTP {resp.status_code}.")
