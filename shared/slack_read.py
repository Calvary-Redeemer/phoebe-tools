"""Read-only Slack client for the ✅ gate.

The gate needs one thing from Slack: who put a ✅ on which of Phoebe's posts. This class can
send two requests and no others, both of them reads:

  conversations.history   the channel's recent messages, which come with their reactions
  reactions.get           the full list of who reacted to one message, for when Slack
                          shortens that list in the history

It cannot post, edit, react, or delete. Tests fail if any other request can leave it.

Auth: Hermes's own Slack bot token, read from the file named by SLACK_ENV_FILE (on the NAS:
/opt/data/.env, key SLACK_BOT_TOKEN). Only the step that looks for approvals is given that
file; the steps that change Planning Center or SermonAudio never see it.
"""
from __future__ import annotations

import time
from typing import Any, Callable

import httpx

from shared.secrets import require

BASE_URL = "https://slack.com/api/"
READ_CALLS = ("conversations.history", "reactions.get")
USER_AGENT = "phoebe-tools (Calvary Redeemer church admin agent)"
MAX_RETRIES = 2


class SlackError(RuntimeError):
    """A Slack read failed. Message is safe to show in Slack (no secrets, no message text)."""


class SlackReader:
    def __init__(self, token: str, *, transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self._http = httpx.Client(
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {token}", "User-Agent": USER_AGENT},
            timeout=20.0,
            transport=transport,
        )
        self._sleep = sleep

    @classmethod
    def from_env(cls) -> "SlackReader":
        creds = require(["SLACK_BOT_TOKEN"], file_var="SLACK_ENV_FILE")
        return cls(creds["SLACK_BOT_TOKEN"])

    def _read(self, call: str, params: dict[str, Any]) -> dict[str, Any]:
        if call not in READ_CALLS:
            raise SlackError(f"Phoebe's Slack reader may not call {call}.")
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = self._http.get(call, params=params)
            except httpx.HTTPError as exc:
                raise SlackError(f"Could not reach Slack: {type(exc).__name__}") from exc
            if resp.status_code == 429 and attempt < MAX_RETRIES:
                self._sleep(min(float(resp.headers.get("Retry-After", "5")), 30.0))
                continue
            if resp.status_code >= 400:
                raise SlackError(f"Slack returned HTTP {resp.status_code} for {call}")
            try:
                data = resp.json()
            except ValueError as exc:
                raise SlackError(f"Slack's answer to {call} couldn't be read") from exc
            if not isinstance(data, dict) or not data.get("ok"):
                reason = (data or {}).get("error", "no reason given") if isinstance(data, dict) else "no reason given"
                needed = (data or {}).get("needed") if isinstance(data, dict) else None
                raise SlackError(f"Slack refused {call}: {reason}"
                                 + (f" (the bot token needs the permission {needed})" if needed else ""))
            return data
        raise SlackError("Slack is still busy after retries; the next run will try again.")

    def history(self, channel: str, oldest: float, *, max_pages: int = 5) -> list[dict]:
        """The channel's messages since `oldest` (seconds since 1970), newest first."""
        messages: list[dict] = []
        cursor = None
        for _ in range(max_pages):
            params: dict[str, Any] = {"channel": channel, "oldest": f"{oldest:.6f}", "limit": 200}
            if cursor:
                params["cursor"] = cursor
            page = self._read("conversations.history", params)
            messages.extend(page.get("messages") or [])
            cursor = (page.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        return messages

    def reactions(self, channel: str, ts: str) -> list[dict]:
        """Every reaction on one message, each with the full list of who reacted."""
        data = self._read("reactions.get", {"channel": channel, "timestamp": ts, "full": "true"})
        return list((data.get("message") or {}).get("reactions") or [])

    def close(self) -> None:
        self._http.close()
