"""Slack for the info@ desk: post one message, and read a post's thread and reactions.

Uses Phoebe's own bot token. It can't edit, react, or delete.
"""
from __future__ import annotations

from typing import Any

import httpx

from shared.secrets import require
from shared.slack_read import SlackError, USER_AGENT


class DeskSlack:
    def __init__(self, token: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(base_url="https://slack.com/api/", timeout=20.0, transport=transport,
                                  headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT})

    @classmethod
    def from_env(cls) -> "DeskSlack":
        return cls(require(["SLACK_BOT_TOKEN"], file_var="SLACK_ENV_FILE")["SLACK_BOT_TOKEN"])

    def _call(self, call: str, **kwargs: Any) -> dict[str, Any]:
        try:
            resp = self._http.request(kwargs.pop("method"), call, **kwargs)
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SlackError(f"Could not reach Slack for {call} ({type(exc).__name__}).") from exc
        if not data.get("ok"):
            raise SlackError(f"Slack refused {call}: {data.get('error', 'no reason given')}")
        return data

    def post(self, channel: str, text: str, thread_ts: str = "") -> str:
        """Post and return the message's ts, which is what a ✅ is checked against."""
        body = {"channel": channel, "text": text, "unfurl_links": False, "unfurl_media": False}
        if thread_ts:
            body["thread_ts"] = thread_ts
        return str(self._call("chat.postMessage", method="POST", json=body)["ts"])

    def thread(self, channel: str, ts: str) -> list[dict]:
        """The post (first) and its replies, each with its reactions."""
        return self._call("conversations.replies", method="GET",
                          params={"channel": channel, "ts": ts, "limit": 100}).get("messages") or []
