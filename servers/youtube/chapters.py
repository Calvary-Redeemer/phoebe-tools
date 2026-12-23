"""Chapters and clip suggestions from a transcript, with fixed rules and no AI.

A segment is [start seconds, end seconds, text]. The sermon is taken to be the longest run
of steady talking. The other chapters are found by words said aloud. A person sees the list
in the preview before anything is published.
"""
from __future__ import annotations

import re

MIN_SERMON = 15 * 60
MAX_PAUSE = 30
TALKING = 1.2            # words a second; singing transcribes far more thinly
KEY_WORDS = ("jesus", "christ", "gospel", "grace", "cross", "hope", "mercy", "love", "faith",
             "promise", "forgive", "rest")


def sermon_span(segments: list[list]) -> tuple[float, float] | None:
    blocks: list[list[float]] = []
    for start, end, text in segments:
        if end <= start or len(text.split()) / (end - start) < TALKING:
            continue
        if blocks and start - blocks[-1][1] <= MAX_PAUSE:
            blocks[-1][1] = end
        else:
            blocks.append([start, end])
    best = max(blocks, key=lambda b: b[1] - b[0], default=None)
    return (best[0], best[1]) if best and best[1] - best[0] >= MIN_SERMON else None


def _first(segments, pattern, after=0.0, before=float("inf")) -> float | None:
    wanted = re.compile(pattern, re.I)
    return next((s for s, _, text in segments if after <= s < before and wanted.search(text)), None)


def _book(passage: str | None) -> str | None:
    match = re.match(r"\s*((?:[123]\s*)?[A-Za-z]+)", passage or "")
    return match.group(1).split()[-1] if match else None


def chapters(segments: list[list], facts: dict) -> list[tuple[float, str]]:
    """(seconds into the recording, label), in order. Empty when the sermon can't be found."""
    span = sermon_span(segments)
    if span is None:
        return []
    start, end = span
    found = [(0.0, "Welcome")]
    book = _book(facts.get("reading"))
    if book:
        at = _first(segments, rf"\b(reading|read)\b.*\b{book}\b|\b{book}\b.*\bchapter\b", before=start)
        if at is not None:
            found.append((at, f"Scripture Reading: {facts['reading']}"))
    found.append((start, f"Sermon: {facts['title']}"))
    found.append((end, "Response"))
    if facts.get("communion"):
        at = _first(segments, r"\b(bread|the table|lord's supper|communion)\b", after=end + 10)
        if at is not None:
            found.append((at, "Communion"))
    blessings = [s for s, _, text in segments if s > end and re.search(r"benediction|go in peace", text, re.I)]
    if blessings:
        found.append((blessings[0], "Benediction"))
    return found


def in_video(found: list[tuple[float, str]], offset: float, length: float | None) -> list[tuple[int, str]]:
    """Move chapters onto the video's clock and keep YouTube's rules: the first at 0:00, each
    at least 10 seconds, at least three or none."""
    out: list[tuple[int, str]] = []
    for at, label in found:
        at = 0 if label == "Welcome" else int(round(at + offset))
        if at < 0 or (length and at > length - 10) or (out and at - out[-1][0] < 10):
            continue
        out.append((at, label))
    return out if len(out) >= 3 else []


def clock(seconds: int) -> str:
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"


def clips(segments: list[list], count: int = 3) -> list[tuple[float, float]]:
    """Rough picks for social clips: 30-60 second stretches of the sermon, spread apart, with
    the most gospel words in them."""
    span = sermon_span(segments)
    if span is None:
        return []
    inside = [s for s in segments if span[0] <= s[0] and s[1] <= span[1]]
    scored = []
    for i, (start, _, _) in enumerate(inside):
        if i and not inside[i - 1][2].endswith((".", "?", "!")):
            continue                                  # start on a new sentence
        words, end = [], start
        for seg_start, seg_end, text in inside[i:]:
            if seg_end - start > 60:
                break
            words.append(text)
            end = seg_end
            if end - start >= 40 and text.endswith((".", "?", "!")):
                break
        if end - start >= 30:
            said = " ".join(words).lower()
            scored.append((sum(len(re.findall(rf"\b{w}\b", said)) for w in KEY_WORDS), start, end))
    picked: list[tuple[float, float]] = []
    for _, start, end in sorted(scored, key=lambda x: (-x[0], x[1])):
        if all(abs(start - s) > 300 for s, _ in picked):
            picked.append((start, end))
        if len(picked) == count:
            break
    return sorted(picked)
