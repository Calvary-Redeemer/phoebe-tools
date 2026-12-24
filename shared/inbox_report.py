"""The words of the info@ post.

One line per email that needs a person: what kind it is and a link to it, then one link that
opens them all together in Gmail, where the reader sees who sent each and the subject. It
carries nothing taken from a message: no sender, no subject, no text. A reply in the thread
under one of Phoebe's posts hands that post to the AI model, so whatever is written here may
reach it.
"""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote

from servers.gmail.triage import CATEGORIES, QUIET

MAX_LINES = 12
# A Message-ID is chosen by the sender. Only ones made of these characters are put in a link.
SAFE_ID = re.compile(r"^[A-Za-z0-9._+=$-]{1,120}@[A-Za-z0-9.-]{1,100}$")


SEARCH = "https://mail.google.com/mail/#search/"


def link(message_id: str) -> str | None:
    """A Gmail search for this one message, which opens in the reader's own mailbox."""
    if not SAFE_ID.match(message_id):
        return None
    return SEARCH + "rfc822msgid%3A" + quote(message_id, safe="")


def link_all(message_ids: list[str]) -> str | None:
    """One search listing several messages. Gmail needs OR here; braces find nothing."""
    safe = [m for m in message_ids if SAFE_ID.match(m)]
    if len(safe) < 2:
        return None
    return SEARCH + quote(" OR ".join(f"rfc822msgid:{m}" for m in safe), safe="")


def post(found: list[tuple[str, str, str | None]], now: datetime, mentions: dict[str, str]) -> str | None:
    """`found` is (category, Message-ID, service name) per new message. None when there is nothing to say."""
    listed = [item for category in CATEGORIES if category not in QUIET
              for item in found if item[0] == category]
    if not listed:
        return None
    number = len(listed)
    lines = [f"*info@ · {number} {'email' if number == 1 else 'emails'} to check* "
             f"({now:%a %b} {now.day}, {now:%-I:%M %p})"]
    tagged: set[str] = set()
    for category, message_id, service in listed[:MAX_LINES]:
        heading = CATEGORIES[category]
        if category == "pastoral":
            heading = f"*{heading}*"
        elif category == "service" and service:
            heading = f"Looks like a {service} notice"
        url = link(message_id)
        line = f"• {heading}: " + (f"<{url}|open>" if url else "find it in info@")
        if mentions.get(category) and category not in tagged:
            line += f" {mentions[category]}"
            tagged.add(category)
        lines.append(line)
    hidden = [category for category, _, _ in listed[MAX_LINES:]]
    if hidden:                    # a flood of one kind must not hide that another kind arrived
        kinds = []
        for category in dict.fromkeys(hidden):
            kind = f"{hidden.count(category)} {CATEGORIES[category]}"
            if mentions.get(category) and category not in tagged:
                kind += f" {mentions[category]}"
            kinds.append(kind)
        lines.append(f"• and {len(hidden)} more, not linked here (check info@): {'; '.join(kinds)}")
    together = link_all([message_id for _, message_id, _ in listed[:MAX_LINES]])
    if together:
        which = f"these {MAX_LINES}" if hidden else "them all"
        lines.append(f"<{together}|See {which} in Gmail>, with who sent each one and the subject.")
    quiet = [f"{n} {label}" for n, label in
             ((sum(1 for item in found if item[0] == c), label) for c, label in
              (("vendor", "newsletters or sales emails"), ("spam", "that Gmail marked as spam"))) if n]
    if quiet:
        lines.append(f"Not listed: {', '.join(quiet)}.")
    return "\n".join(lines)


def counts(found: list[tuple[str, str, str | None]]) -> str:
    """Numbers only, for a trial run."""
    lines = [f"Messages: {len(found)}"]
    for category, heading in CATEGORIES.items():
        number = sum(1 for c, *_ in found if c == category)
        if number:
            lines.append(f"  {heading}: {number}")
    return "\n".join(lines)
