"""Publishing a video's title, description and thumbnail after a person's ✅.

    python -m servers.youtube.approved      prints what was done; silent when nothing is approved

The approved file is checked again here: one video, only those three fields, the video still
holding the old title and description, and the thumbnail file still the one proposed.
"""
from __future__ import annotations

import hashlib
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from servers.youtube.client import YouTubeClient, YouTubeError
from shared import approvals

SYSTEM, KIND = "youtube", "youtube_video"


def apply_one(proposal: dict, client: YouTubeClient, now: datetime, state: Path) -> str:
    code, by = proposal["code"], (proposal.get("approved") or {}).get("by")
    applied: list[dict] = []
    problems: list[str] = []
    try:
        changes = {c.get("field"): c for c in proposal.get("changes") or []}
        ids = {str(c.get("video_id") or "") for c in changes.values()}
        if proposal.get("kind") != KIND or len(ids) != 1 or set(changes) - {"title", "description", "thumbnail"}:
            raise YouTubeError("The approved change isn't one video's title, description, and thumbnail.")
        video_id = ids.pop()
        snippet = client.video(video_id)["snippet"]
        text = {f: changes[f] for f in ("title", "description") if f in changes}
        if any(snippet.get(f, "") not in (c["old"], c["new"]) for f, c in text.items()):
            raise YouTubeError("Someone has edited the title or description since I proposed this, so I left it.")
        if any(snippet.get(f, "") != c["new"] for f, c in text.items()):
            client.update_video_text(video_id, *(changes[f]["new"] if f in changes else snippet.get(f, "")
                                                 for f in ("title", "description")))
            after = client.video(video_id)["snippet"]
            if any(after.get(f, "") != c["new"] for f, c in text.items()):
                raise YouTubeError("YouTube didn't keep the new title or description; check the video.")
        applied += list(text.values())
        if "thumbnail" in changes:
            png = (state / "youtube" / f"{video_id}.png").read_bytes()
            if hashlib.sha256(png).hexdigest() != changes["thumbnail"]["new"]:
                raise YouTubeError("The thumbnail file changed since I proposed it, so I didn't upload it.")
            client.set_thumbnail(video_id, png)
            applied.append(changes["thumbnail"])
    except (YouTubeError, OSError, KeyError) as exc:
        problems.append(str(exc) if isinstance(exc, YouTubeError) else f"Something was missing ({type(exc).__name__}).")
    approvals.finish(proposal, {"applied": applied, "skipped": [], "problems": problems}, now)
    done = ", ".join(c["field"] for c in applied)
    if problems:
        return f"*{'Partly done' if applied else 'Not done'}* ({code}): {done + ' updated. ' if done else ''}{' '.join(problems)}"
    return f"*Done* ({code}, ✅ from <@{by}>): the video's {done} are published."


def apply_approved(client_factory, now: datetime, config: approvals.Config, state: Path) -> list[str]:
    if not config.enabled:
        return []
    ready = [p for p in approvals.approved_for(SYSTEM, now) if config.allows(p.get("kind"))]
    if not ready:
        return []
    approvals.read_ledger()
    client = client_factory()
    return [apply_one(p, client, now, state) for p in ready]


def main() -> int:
    from servers.youtube.stream_job import load_settings
    try:
        lines = apply_approved(lambda: YouTubeClient.from_env(str(load_settings().get("channel_id") or "")),
                               datetime.now(timezone.utc), approvals.load_config(),
                               Path(os.environ["PHOEBE_STATE_DIR"]))
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
