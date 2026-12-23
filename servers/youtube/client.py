"""YouTube client: reads of the church channel, and two narrow edits.

Auth: the token minted by mint_token.py for the church's channel (youtube.force-ssl). That
scope can also delete videos; nothing here can. The only writes are `update_video_text`
(title and description) and `set_thumbnail`, and both refuse a video on another channel.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import httpx

TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3/"
THUMBNAIL_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
ALLOWED_SCOPES = frozenset({"https://www.googleapis.com/auth/youtube.force-ssl"})
TOKEN_FILE_VAR = "YOUTUBE_TOKEN_FILE"
READS = ("channels", "playlistItems", "videos")
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
REMINT = "Re-mint it with `python mint_token.py youtube` and copy it to the NAS."


class YouTubeError(RuntimeError):
    """A YouTube request failed. Message is safe to show in Slack (no secrets)."""


class YouTubeClient:
    def __init__(self, refresh_token: str, client_id: str, client_secret: str, channel_id: str, *,
                 transport: httpx.BaseTransport | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if not channel_id:
            raise YouTubeError("youtube.channel_id isn't set in conventions.yaml.")
        self.channel_id = channel_id
        self._refresh = {"grant_type": "refresh_token", "refresh_token": refresh_token,
                         "client_id": client_id, "client_secret": client_secret}
        self._http = httpx.Client(timeout=60.0, transport=transport,
                                  headers={"User-Agent": "phoebe-tools (Calvary Redeemer church admin agent)"})
        self._sleep = sleep
        self._access_token: str | None = None

    @classmethod
    def from_env(cls, channel_id: str) -> "YouTubeClient":
        path = os.environ.get(TOKEN_FILE_VAR)
        if not path:
            raise YouTubeError(f"{TOKEN_FILE_VAR} is not set, so there is no YouTube token to read.")
        try:
            data = json.loads(Path(path).read_text())
            keys = {k: data[k] for k in ("refresh_token", "client_id", "client_secret")}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise YouTubeError(f"The YouTube token file couldn't be read ({type(exc).__name__}). " + REMINT) from exc
        return cls(channel_id=channel_id, **keys)

    def _token(self) -> str:
        if self._access_token:
            return self._access_token
        try:
            resp = self._http.post(TOKEN_URL, data=self._refresh)
        except httpx.HTTPError as exc:
            raise YouTubeError(f"Could not reach Google to sign in: {type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise YouTubeError(f"Google rejected Phoebe's YouTube token ({resp.status_code}). " + REMINT)
        body = resp.json()
        if set(body.get("scope", "").split()) - ALLOWED_SCOPES:
            raise YouTubeError("Phoebe's YouTube token carries a permission it should never hold. " + REMINT)
        self._access_token = body["access_token"]
        return self._access_token

    def _send(self, method: str, url: str, *, retry: bool, **kwargs) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._token()}", **kwargs.pop("headers", {})}
        for attempt in range(4):
            try:
                resp = self._http.request(method, url, headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                raise YouTubeError(f"Could not reach YouTube: {type(exc).__name__}") from exc
            if retry and resp.status_code in (429, 500, 502, 503) and attempt < 3:
                self._sleep(2 ** attempt)
                continue
            if resp.status_code >= 400:
                try:
                    reason = resp.json()["error"]["errors"][0]["reason"]
                except (ValueError, KeyError, IndexError, TypeError):
                    reason = "no reason given"
                raise YouTubeError(f"YouTube returned HTTP {resp.status_code} ({reason}).")
            return resp.json()
        raise YouTubeError("YouTube is still busy after retries.")

    def get(self, resource: str, params: dict[str, Any]) -> dict[str, Any]:
        if resource not in READS:
            raise YouTubeError(f"Phoebe may not read {resource}.")
        return self._send("GET", API + resource, retry=True, params=params)

    def recent_videos(self, count: int = 8) -> list[dict]:
        """The channel's newest uploads, with their stream times."""
        mine = self.get("channels", {"part": "contentDetails", "mine": "true"}).get("items") or []
        own = next((c for c in mine if c.get("id") == self.channel_id), None)
        if own is None:
            raise YouTubeError("Phoebe's YouTube token doesn't act as the church's channel. " + REMINT)
        uploads = own["contentDetails"]["relatedPlaylists"]["uploads"]
        page = self.get("playlistItems", {"part": "contentDetails", "playlistId": uploads, "maxResults": count})
        ids = [i["contentDetails"]["videoId"] for i in page.get("items") or []]
        if not ids:
            return []
        return self.get("videos", {"part": "snippet,liveStreamingDetails,status", "id": ",".join(ids)}).get("items") or []

    def video(self, video_id: str) -> dict:
        """One of the church's videos; any other channel's is refused."""
        if not _VIDEO_ID.match(video_id):
            raise YouTubeError("That doesn't look like a YouTube video ID.")
        items = self.get("videos", {"part": "snippet", "id": video_id}).get("items") or []
        if not items:
            raise YouTubeError("YouTube has no such video.")
        if items[0]["snippet"].get("channelId") != self.channel_id:
            raise YouTubeError("That video is on a different channel, so Phoebe won't touch it.")
        return items[0]

    def update_video_text(self, video_id: str, title: str, description: str) -> None:
        check_text(title, description)
        snippet = self.video(video_id)["snippet"]
        # An update replaces the whole snippet, so everything editable is sent back as it was.
        kept = {k: snippet[k] for k in ("categoryId", "tags", "defaultLanguage", "defaultAudioLanguage")
                if k in snippet}
        self._send("PUT", API + "videos", retry=False, params={"part": "snippet"},
                   json={"id": video_id, "snippet": {**kept, "title": title, "description": description}})

    def set_thumbnail(self, video_id: str, png: bytes) -> None:
        self.video(video_id)
        if not png.startswith(b"\x89PNG") or len(png) >= 2_000_000:
            raise YouTubeError("The thumbnail isn't a PNG under 2 MB.")
        self._send("POST", THUMBNAIL_URL, retry=False, params={"videoId": video_id},
                   content=png, headers={"Content-Type": "image/png"})


def check_text(title: str, description: str) -> None:
    """YouTube's limits, checked before anything is proposed or sent."""
    if not title.strip() or len(title) > 100 or "\n" in title:
        raise YouTubeError("The title is empty, over 100 characters, or more than one line.")
    if len(description.encode()) > 5000:
        raise YouTubeError("The description is over YouTube's 5,000 limit.")
    if any(c in title + description for c in "<>"):
        raise YouTubeError("YouTube doesn't allow < or > in a title or description.")
