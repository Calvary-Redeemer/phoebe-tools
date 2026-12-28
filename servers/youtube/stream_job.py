"""Step 3 of Job E: find Sunday's stream, write its title, description, thumbnail and
chapters, and ask for a ✅. Reads YouTube; changes nothing (approved.py does, after a ✅).

    python -m servers.youtube.stream_job [--last]

Silent while there is nothing to say. --last is the day's final run: it stops waiting for a
recording, and says so if there is no finished stream.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from servers.youtube import chapters as ch
from servers.youtube import slides, thumbnail
from servers.youtube.client import YouTubeClient, check_text
from shared import approvals
from shared.cache import cache_path, read_json
from shared.safe_text import scrub

ZONE = ZoneInfo("America/Denver")
WAIT_FOR_RECORDING_UNTIL = 15          # hour of the day
MAX_DRIFT = 45 * 60                    # recording and stream starts further apart than this can't be lined up


def state_dir() -> Path:
    return Path(os.environ["PHOEBE_STATE_DIR"])


def load_settings() -> dict:
    path = os.environ.get("APPROVALS_CONFIG_FILE") or str(state_dir() / "conventions.yaml")
    return (yaml.safe_load(Path(path).read_text()) or {}).get("youtube") or {}


def _time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text.replace("Z", "+00:00")) if text else None


def sunday_stream(videos: list[dict], sunday: date) -> dict | None:
    """The finished stream that started on that Sunday (the longest, if there were two)."""
    found = []
    for video in videos:
        live = video.get("liveStreamingDetails") or {}
        start, end = _time(live.get("actualStartTime")), _time(live.get("actualEndTime"))
        if start and end and start.astimezone(ZONE).date() == sunday:
            found.append((end - start, video.get("id"), video))
    return max(found, key=lambda f: f[:2])[2] if found else None


def read_transcript(sunday: date) -> dict | None:
    try:
        data = json.loads(cache_path("youtube_transcript.json").read_text())
    except (OSError, ValueError):
        return None
    return data if data.get("sunday") == sunday.isoformat() else None


def line_up(video: dict, transcript: dict) -> tuple[list[tuple[int, str]] | list, list[tuple[int, int]], str | None]:
    live = video["liveStreamingDetails"]
    start, end = _time(live["actualStartTime"]), _time(live["actualEndTime"])
    offset = (_time(transcript["started"]) - start).total_seconds()
    if abs(offset) > MAX_DRIFT:
        return [], [], "the recording's time doesn't line up with the stream's, so there are no chapters"
    length = (end - start).total_seconds()
    facts = transcript["facts"]
    found = ch.in_video(ch.chapters(transcript["segments"], facts), offset, length)
    picks = [(int(a + offset), int(b + offset)) for a, b in ch.clips(transcript["segments"])
             if 0 <= a + offset and b + offset <= length]
    return found, picks, None if found else "I couldn't pick out the sermon in the recording, so there are no chapters"


def description(facts: dict, marks: list[tuple[int, str]], settings: dict) -> str:
    parts = [f"{facts['passage']} | {facts['title']}", f"Preacher: {facts['preacher']}"]
    if facts.get("series"):
        parts[-1] += f"\nSeries: {facts['series']}"
    if settings.get("link"):
        parts.append(f"Sermon page and application questions: {settings['link']}")
    if marks:
        parts.append("\n".join(f"{ch.clock(at)} {label}" for at, label in marks))
    if settings.get("footer"):
        parts.append(str(settings["footer"]).strip())
    return "\n\n".join(parts).replace("<", "(").replace(">", ")")


def sunday_title(facts: dict) -> str:
    title = f"{facts['passage']} | {facts['title']} | {facts['preacher']}".replace("<", "(").replace(">", ")")
    return title if len(title) <= 100 else f"{facts['passage']} | {facts['title']}"[:100]


def _thumbnail(deck: dict | None, facts: dict, settings: dict) -> tuple[bytes, str]:
    """(the PNG, what to call it in the post): page one of the slides, or a plain title card."""
    why = "I had no slides for this Sunday"
    if deck:
        try:
            return slides.render(deck["path"]), f"the first slide of {slides.link(deck)}."
        except Exception as exc:
            print(f"thumbnail: {type(exc).__name__}: {exc}", file=sys.stderr)
            why = "I couldn't draw the first slide"
    png = thumbnail.render(facts, church=str(settings.get("church") or "Calvary Redeemer"),
                           background=state_dir() / "youtube" / "background.png", font=settings.get("font"))
    return png, f"a plain title card (passage, title, preacher), because {why}."


def _state() -> dict:
    try:
        return json.loads((state_dir() / "youtube" / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    os.replace(part, path)


def run(client: YouTubeClient, now: datetime, settings: dict, *, last: bool) -> str | None:
    local = now.astimezone(ZONE)
    sunday = local.date() - timedelta(days=(local.weekday() + 1) % 7)
    state = _state()
    done = state.get(sunday.isoformat())
    deck = slides.find(state_dir(), sunday)
    new_slides = bool(deck) and (not done or done.get("slides") != deck["sha256"])
    transcript = read_transcript(sunday)
    if done and not new_slides and (done.get("chapters") or transcript is None
                                    or done.get("recording") == transcript["recording"]):
        return None
    video = sunday_stream(client.recent_videos(), sunday)
    if video is None:
        return (f"⚠️ I found no finished YouTube stream for {sunday:%b} {sunday.day}."
                if last and not done else None)
    if transcript is None and not last and local.date() == sunday and local.hour < WAIT_FOR_RECORDING_UNTIL:
        return None

    facts, reason = read_json("sunday_facts.json", what="Sunday's plan", rerun="sunday_facts", now=now)
    if facts is None or facts.get("sunday") != sunday.isoformat():
        raise RuntimeError(reason or "Sunday's plan details are for another week")
    if facts.get("problem"):
        return (f"⚠️ I haven't written up the {sunday:%b} {sunday.day} video: {facts['problem']}. "
                "Fix the plan and I'll try again.") if last else None

    marks, picks, note = [], [], "there's no recording, so there are no chapters or clips"
    if transcript:
        marks, picks, note = line_up(video, {**transcript, "facts": facts})
    title = sunday_title(facts)
    text = description(facts, marks, settings)
    check_text(title, text)
    png, picture = _thumbnail(deck, facts, settings)
    video_id = video["id"]
    _save(state_dir() / "youtube" / f"{video_id}.png", png)

    snippet = video["snippet"]
    wanted = [("title", snippet.get("title", ""), title), ("description", snippet.get("description", ""), text),
              ("thumbnail", "", hashlib.sha256(png).hexdigest())]
    changes = [{"system": "youtube", "video_id": video_id, "field": f, "old": old, "new": new}
               for f, old, new in wanted if old != new]
    code = approvals.propose("youtube_video", f"video:{video_id}", changes, "job-e", now,
                             approvals.load_config())
    state = {sunday.isoformat(): {"video": video_id, "chapters": bool(marks),
                                  "slides": deck["sha256"] if deck else (done or {}).get("slides"),
                                  "recording": transcript["recording"] if transcript else None}}
    _save(state_dir() / "youtube" / "state.json", json.dumps(state).encode())

    lines = [f"*YouTube · {sunday:%b} {sunday.day}*  <https://youtu.be/{video_id}|the stream>",
             f"*Title:* {title}", "*Description:*", text,
             f"*Thumbnail:* {picture}",
             "The exact picture is attached. If you don't see it, check the slides before you ✅."]
    if picks:
        links = ", ".join(f"<https://youtu.be/{video_id}?t={a}|{ch.clock(a)}–{ch.clock(b)}>" for a, b in picks)
        lines.append(f"*Clip ideas for Cassie* (rough picks): {links}")
    if note:
        lines.append(f"Note: {note}.")
    if done:
        lines.append("This replaces my earlier post for this video.")
    if code:
        lines.append(f"✅ this post and I'll publish the title, description, and thumbnail.  ({code})")
    # Hermes uploads the file a "MEDIA:/path" line names, and takes the line out of the post.
    # Only the last line may do that: text from the plan or a file name must not attach files.
    lines = [scrub(re.sub(r"(?i)media:", "media -", line)) for line in lines]
    lines.append(f"MEDIA:{state_dir() / 'youtube' / f'{video_id}.png'}")
    return "\n".join(lines)


def check(client: YouTubeClient) -> str:
    lines = ["Finished streams:"]
    for video in client.recent_videos():
        start = _time((video.get("liveStreamingDetails") or {}).get("actualStartTime"))
        if start:
            lines.append(f"  {start.astimezone(ZONE):%a %b %d %H:%M}  {video['snippet'].get('title', '')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        settings = load_settings()
        client = YouTubeClient.from_env(str(settings.get("channel_id") or ""))
        if "--check" in argv:                       # install check: public titles only, saves nothing
            print(check(client))
            return 0
        text = run(client, datetime.now(timezone.utc), settings, last="--last" in argv)
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
