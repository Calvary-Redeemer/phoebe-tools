"""Mailchimp, only as far as making a draft campaign. There is no send or schedule call here:
a person opens the draft in Mailchimp and sends it.

The key opens the whole account (Mailchimp has no narrower kind), so this module is the limit.
"""
from __future__ import annotations

import re
from typing import Any

import httpx

from shared.secrets import require
from shared.slack_read import USER_AGENT

_KEY = re.compile(r"^[0-9a-f]{32}-([a-z]{2}\d{1,3})$")
_ID = re.compile(r"^[0-9a-z]{6,20}$")
# Mailchimp requires an unsubscribe link and the organization's address in custom HTML.
FOOTER = ('<p style="font-size:9pt;color:#666">*|LIST:ADDRESSLINE|*<br>'
          '<a href="*|UNSUB|*">Unsubscribe</a></p>')


class MailchimpError(RuntimeError):
    """Message is safe to show in Slack (no key, no member data)."""


class Mailchimp:
    def __init__(self, key: str, *, transport: httpx.BaseTransport | None = None) -> None:
        match = _KEY.match(key.strip())
        if not match:
            raise MailchimpError("The Mailchimp key doesn't look right (it ends in -us and a number).")
        self._server = match.group(1)
        self._http = httpx.Client(base_url=f"https://{self._server}.api.mailchimp.com/3.0/",
                                  auth=("phoebe", key.strip()), timeout=30.0, transport=transport,
                                  headers={"User-Agent": USER_AGENT})

    @classmethod
    def from_env(cls) -> "Mailchimp":
        return cls(require(["MAILCHIMP_API_KEY"], file_var="MAILCHIMP_ENV_FILE")["MAILCHIMP_API_KEY"])

    def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            resp = self._http.request(method, path, **kwargs)
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise MailchimpError(f"Could not reach Mailchimp ({type(exc).__name__}).") from exc
        if resp.status_code >= 400:
            raise MailchimpError(f"Mailchimp returned HTTP {resp.status_code}: {str(data.get('title') or '')[:80]}.")
        return data

    def audiences(self) -> list[dict]:
        return self._call("GET", "lists", params={"fields": "lists.id,lists.name,lists.campaign_defaults",
                                                  "count": 20}).get("lists") or []

    def make_draft(self, list_id: str, subject: str, from_name: str, reply_to: str, html: str) -> str:
        """Create a campaign, fill it, and return the address a person edits and sends it from."""
        if not _ID.match(list_id):
            raise MailchimpError("The Mailchimp audience ID doesn't look right.")
        made = self._call("POST", "campaigns", json={
            "type": "regular", "recipients": {"list_id": list_id},
            "settings": {"subject_line": subject, "title": subject, "from_name": from_name, "reply_to": reply_to}})
        campaign = str(made.get("id") or "")
        if not _ID.match(campaign):
            raise MailchimpError("Mailchimp didn't say which campaign it made.")
        body, closed = re.subn(r"(?i)</body>", lambda m: FOOTER + m.group(0), html, count=1)
        self._call("PUT", f"campaigns/{campaign}/content", json={"html": body if closed else html + FOOTER})
        return f"https://{self._server}.admin.mailchimp.com/campaigns/edit?id={int(made.get('web_id') or 0)}"
