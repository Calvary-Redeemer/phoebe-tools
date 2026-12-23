"""The words of the info@ post.

It carries categories, counts, and links, and nothing taken from a message: no sender, no
subject, no text. A reply in the thread under one of Phoebe's posts hands that post to the
AI model, so whatever is written here may reach it.
"""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote

from servers.gmail.triage import CATEGORIES, QUIET

MAX_LINKS = 8
# A Message-ID is chosen by the sender. Only ones made of these characters are put in a link.
SAFE_ID = re.compile(r"^[A-Za-z0-9._+=$-]{1,120}@[A-Za-z0-9.-]{1,100}$")


def link(message_id: str) -> str | None:
    """A Gmail search for this one message, which opens in the reader's own mailbox."""
    if not SAFE_ID.match(message_id):
        return None
    return "https://mail.google.com/mail/#search/rfc822msgid%3A" + quote(message_id, safe="")


def post(found: list[tuple[str, str]], now: datetime, mentions: dict[str, str]) -> str | None:
    """`found` is (category, Message-ID) per new message. None when there is nothing to say."""
    by_category: dict[str, list[str]] = {}
    for category, message_id in found:
        by_category.setdefault(category, []).append(message_id)
    if not set(by_category) - set(QUIET):
        return None
    lines = [f"*info@ · {now:%a %b} {now.day}, {now:%-I:%M %p}*"]
    for category, heading in CATEGORIES.items():
        ids = by_category.get(category)
        if not ids or category in QUIET:
            continue
        links = []
        for number, message_id in enumerate(ids[:MAX_LINKS], 1):
            url = link(message_id)
            links.append(f"<{url}|open {number}>" if url else f"{number} (find it in info@)")
        if len(ids) > MAX_LINKS:
            links.append(f"and {len(ids) - MAX_LINKS} more")
        tag = f" {mentions[category]}" if mentions.get(category) else ""
        lines.append(f"• {heading}: {len(ids)}: {', '.join(links)}{tag}")
    quiet = [f"{len(by_category[c])} {label}" for c, label in
             (("vendor", "vendor or newsletter"), ("spam", "marked spam by Gmail")) if c in by_category]
    if quiet:
        lines.append(f"Also: {', '.join(quiet)}.")
    return "\n".join(lines)


def counts(found: list[tuple[str, str]]) -> str:
    """Numbers only, for a trial run."""
    lines = [f"Messages: {len(found)}"]
    for category, heading in CATEGORIES.items():
        number = sum(1 for c, _ in found if c == category)
        if number:
            lines.append(f"  {heading}: {number}")
    return "\n".join(lines)
