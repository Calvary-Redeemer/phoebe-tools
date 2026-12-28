"""Making a SermonAudio change that a person approved with a ✅ (see shared/approvals.py).

One kind so far, `listing_add_passage`: Sunday's listing title had no passage, and the
proposal makes it "Passage | Sermon Title" as Planning Center has it ("Isaiah 40:1-11 | A
Revelation of …") and fills an empty Bible text field. The sermon title may differ from the old
one; the post shows both before anyone approves.

The approved file is not trusted blindly. Before anything is sent, this module checks that
the proposal still has the shape of that one kind of change: one listing, the title and at
most the Bible text, the new title being a passage, a bar, and a title, over a title with none. Then the same
code that makes Job D's own fixes does the writing (servers/sermonaudio/fixes.py), with all
its limits: the listing must still be dated that Sunday and still hold the old value, once
per field per listing, read back afterwards, the listing as it was saved first.
"""
from __future__ import annotations

from datetime import date, datetime

from servers.sermonaudio.client import SermonAudioClient
from servers.sermonaudio.fixes import FixError, _current, apply_fixes
from shared import approvals
from shared.passages import find_passage, passage_key
from shared.safe_text import scrub

SYSTEM = "sermonaudio"
_LABEL = {"fullTitle": "the title", "bibleText": "the Bible text"}


def _fixes(proposal: dict) -> tuple[str, str, list[dict]]:
    """(sermon ID, Sunday, the changes as fixes) or a FixError saying why this isn't that kind."""
    changes = proposal.get("changes") or []
    ids = {str(c.get("sermon_id") or "") for c in changes}
    days = {str(c.get("sunday") or "") for c in changes}
    fields = [c.get("field") for c in changes]
    if (proposal.get("kind") != "listing_add_passage" or len(ids) != 1 or len(days) != 1
            or fields not in (["fullTitle"], ["fullTitle", "bibleText"])):
        raise FixError("the approved change isn't a passage being added to one listing's title.")
    title = changes[0]
    passage, bar, rest = title["new"].partition(" | ")
    old = title["old"].strip()
    if not bar or not passage_key(passage) or not rest.strip() or not old or "|" in old or find_passage(old):
        raise FixError("the approved title isn't a passage and a sermon title going over a title that had no passage.")
    if len(changes) == 2 and (changes[1]["old"] != "" or changes[1]["new"] != passage):
        raise FixError("the approved Bible text isn't the title's passage going into an empty field.")
    return ids.pop(), days.pop(), [{"field": c["field"], "old": c["old"], "new": c["new"], "parts": []} for c in changes]


def _day(iso: str) -> str:
    try:
        day = date.fromisoformat(iso)
        return f"{day:%a %b} {day.day}"
    except ValueError:
        return iso


def _said(proposal: dict, applied: list[dict], notes: list[str], sunday: str) -> str:
    code, by = proposal["code"], (proposal.get("approved") or {}).get("by")
    if not applied:
        return f"*Not done* ({code}): {' '.join(notes) or 'nothing was changed.'}"
    parts = []
    for change in applied:
        if change["field"] == "fullTitle":
            parts.append(f"the SermonAudio title for {_day(sunday)} is now \"{change['new']}\" (it was \"{change['old']}\")")
        else:
            parts.append(f"{_LABEL[change['field']]} is \"{change['new']}\"")
    line = f"*Done* ({code}, ✅ from <@{by}>): {', and '.join(parts)}."
    return line + (f" Not done: {' '.join(notes)}" if notes else "")


def apply_one(proposal: dict, client: SermonAudioClient, now: datetime) -> str:
    """Apply one approved proposal and record what happened. Returns the line to post."""
    try:
        sermon_id, sunday, fixes = _fixes(proposal)
        record = client.sermon(sermon_id)
        if all(_current(record, f["field"]) == f["new"] for f in fixes):
            done = {"applied": fixes, "skipped": [], "problems": []}       # already in place (an earlier run was cut short)
        else:
            done = apply_fixes({"sunday": sunday, "sermon_id": sermon_id, "fixes": fixes}, client, now, set())
    except FixError as exc:
        text = str(exc)
        done = {"applied": [], "skipped": [text if text.endswith(".") else text + "."], "problems": []}
        sunday = str(((proposal.get("changes") or [{}])[0]).get("sunday") or "")
    made = [c for c in proposal.get("changes") or [] if any(a["field"] == c.get("field") for a in done["applied"])]
    notes = list(done["skipped"]) + list(done["problems"])
    approvals.finish(proposal, {"applied": made, "skipped": done["skipped"], "problems": done["problems"]}, now)
    return _said(proposal, made, [n[:1].upper() + n[1:] for n in notes], sunday)


def apply_approved(client_factory, now: datetime, config: approvals.Config) -> list[str]:
    """Every approved SermonAudio proposal, applied. Returns the lines to post (none when there
    is nothing approved, or the gate is off). The client is only made when there is work."""
    if not config.enabled:
        return []
    ready = [p for p in approvals.approved_for(SYSTEM, now) if config.allows(p.get("kind"))]
    if not ready:
        return []
    approvals.read_ledger()                 # an unreadable record stops everything before a change
    client = client_factory()
    return [scrub(apply_one(proposal, client, now)) for proposal in ready]
