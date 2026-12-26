"""The words of the info@ post.

One line per email that needs someone to act: what to do and when it arrived. Everything else
is only counted, and if nothing needs doing there is no post. It carries nothing taken from a
message: no sender, no subject, no text. A reply in the thread under one of Phoebe's posts
hands that post to the AI model, so whatever is written here may reach it.

Links are added only when inbox.yaml says which account to open them in (`open_as`). A bare
Gmail link opens whichever account the browser signed in to first, which is often the wrong one.
"""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import quote

from servers.gmail.triage import CATEGORIES, QUIET

MAX_LINES = 12
# A Message-ID is chosen by the sender. Only ones made of these characters are put in a link.
SAFE_ID = re.compile(r"^[A-Za-z0-9._+=$-]{1,120}@[A-Za-z0-9.-]{1,100}$")
ADDRESS = re.compile(r"^[A-Za-z0-9._+-]{1,64}@[A-Za-z0-9.-]{1,100}$")
ACTIONS = {
    "pastoral": "*Respond to a possible pastoral need*",
    "voicemail": "Listen to a voicemail and call back",
    "help": "Answer a request for financial help",
    "leadership": "Pass a legal or leadership matter to the elders",
    "government": "Check a government notice for a deadline",
    "contact_form": "Reply to a website contact form",
    "bill": "Pay or file a bill",
    "building": "Answer a building use request",
    "account": "Check a sign-in or security notice",
    "look": "Read an email and reply if needed",
}
# What the last line calls the mail nobody has to do anything about.
NO_ACTION = (("automatic notices", ("service", "automated")), ("CFC", ("cfc",)),
             ("sales or newsletters", ("vendor",)), ("spam", ("spam",)))


def link(message_id: str, open_as: str) -> str | None:
    """A Gmail search for this one message, in the named account."""
    if not SAFE_ID.match(message_id) or not ADDRESS.match(open_as):
        return None
    return (f"https://mail.google.com/mail/u/?authuser={quote(open_as, safe='@')}"
            f"#search/rfc822msgid%3A{quote(message_id, safe='')}")


def when(arrived: datetime | None, now: datetime) -> str:
    if arrived is None:
        return ""
    local = arrived.astimezone(now.tzinfo)
    clock = f"{local:%-I:%M %p}"
    return f", arrived {clock}" if local.date() == now.date() else f", arrived {local:%a} {clock}"


def post(found: list[tuple[str, str, datetime | None]], now: datetime, mentions: dict[str, str],
         open_as: str = "") -> str | None:
    """`found` is (category, Message-ID, arrival time) per new message. None when nothing needs doing."""
    todo = [item for category in CATEGORIES if category not in QUIET
            for item in found if item[0] == category]
    if not todo:
        return None
    number = len(todo)
    lines = [f"*info@ · {number} {'thing' if number == 1 else 'things'} to do* "
             f"({now:%a %b} {now.day}, {now:%-I:%M %p})"]
    tagged: set[str] = set()
    linked = False
    for category, message_id, arrived in todo[:MAX_LINES]:
        line = f"• {ACTIONS[category]}{when(arrived, now)}"
        url = link(message_id, open_as)
        if url:
            line += f"  <{url}|open>"
            linked = True
        if mentions.get(category) and category not in tagged:
            line += f" {mentions[category]}"
            tagged.add(category)
        lines.append(line)
    hidden = [category for category, _, _ in todo[MAX_LINES:]]
    if hidden:                    # a flood of one kind must not hide that another kind arrived
        kinds = []
        for category in dict.fromkeys(hidden):
            kind = f"{hidden.count(category)} {CATEGORIES[category]}"
            if mentions.get(category) and category not in tagged:
                kind += f" {mentions[category]}"
            kinds.append(kind)
        lines.append(f"• and {len(hidden)} more: {'; '.join(kinds)}")
    if not linked:
        lines.append("Find these in your info@ mail by the time they arrived.")
    quiet = [f"{n} {label}" for n, label in
             ((sum(1 for item in found if item[0] in kinds), label) for label, kinds in NO_ACTION) if n]
    if quiet:
        lines.append(f"No action needed: {', '.join(quiet)}.")
    return "\n".join(lines)


def counts(found: list[tuple[str, str, datetime | None]]) -> str:
    """Numbers only, for a trial run."""
    lines = [f"Messages: {len(found)}"]
    for category, heading in CATEGORIES.items():
        number = sum(1 for c, *_ in found if c == category)
        if number:
            lines.append(f"  {heading}: {number}")
    return "\n".join(lines)
