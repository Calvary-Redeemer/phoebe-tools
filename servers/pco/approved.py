"""Making a Planning Center change that a person approved with a ✅ (see shared/approvals.py).

One kind so far, `song_quotes`: a song item's title in this coming Sunday's plan is put in
straight quotes, the way the public order of service shows song titles.

The approved file is not trusted blindly. Before anything is sent, this module checks that
the proposal still has the shape of that one kind of change: every change is to an item
title in one plan, and each new title is the old title with a quote mark at each end and
nothing else. Then, for each item:

1. The plan must not be in the past.
2. The item is read. It must be a song, and its title must still be the old one. A title
   someone has changed since is left alone and named.
3. The title is sent, and nothing else (PCOClient.set_item_title, the client's one write).
4. The item is read again. If the title isn't the new one, or anything else about the item
   moved, the post says so.
"""
from __future__ import annotations

import re
from datetime import date, datetime

from servers.pco.client import PCOClient, PCOError
from servers.pco.conventions import Conventions
from servers.pco.readiness import BLANK_ITEMS, plan_date
from shared import approvals
from shared.safe_text import scrub

SYSTEM = "pco"
_ID = re.compile(r"^\d+$")
_ANY_QUOTE = re.compile("[\"“”]")
_IGNORED_WHEN_COMPARING = ("title", "updated_at")


class Refused(RuntimeError):
    """The approved change isn't one this module makes. Nothing was sent."""


def _checked(proposal: dict) -> tuple[str, str, str, list[dict]]:
    """(service type, plan, Sunday, changes), or Refused saying why this isn't that kind."""
    changes = proposal.get("changes") or []
    places = {(str(c.get("service_type") or ""), str(c.get("plan") or ""), str(c.get("sunday") or "")) for c in changes}
    kind = proposal.get("kind")
    if kind not in ("song_quotes", "plan_details") or len(places) != 1:
        raise Refused("the approved change isn't titles in one plan.")
    service_type, plan, sunday = places.pop()
    for change in changes:
        old, new = change.get("old"), change.get("new")
        if (change.get("field") != "title" or not all(_ID.match(str(v or "")) for v in (service_type, plan, change.get("item")))
                or not isinstance(old, str) or not isinstance(new, str) or not old.strip()):
            raise Refused("the approved change isn't a title in one plan.")
        if kind == "plan_details":
            if old not in BLANK_ITEMS or not new.startswith(f"{old}: ") or "\n" in new:
                raise Refused("the approved change isn't a blank sermon or reading item being filled in.")
        elif _ANY_QUOTE.search(old) or new != f"\"{old}\"":
            raise Refused("the approved change isn't a song title being put in quotes and nothing else.")
    return service_type, plan, sunday, changes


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
    count = "a song title" if len(applied) == 1 else f"{len(applied)} song titles"
    did = "filled in" if proposal.get("kind") == "plan_details" else f"added quotes to {count} in"
    line = (f"*Done* ({code}, ✅ from <@{by}>): {did} the {_day(sunday)} plan: "
            + " · ".join(c["new"] for c in applied) + ".")
    return line + (f" Not done: {' '.join(notes)}" if notes else "")


def apply_one(proposal: dict, client: PCOClient, conv: Conventions, today: date, now: datetime) -> str:
    """Apply one approved proposal and record what happened. Returns the line to post.
    A Planning Center read that fails before anything was sent raises PCOError: the proposal
    stays approved and the next run tries again."""
    applied, skipped, problems = [], [], []
    sunday = str(((proposal.get("changes") or [{}])[0]).get("sunday") or "")
    try:
        service_type, plan, sunday, changes = _checked(proposal)
    except Refused as exc:
        changes, skipped = [], [f"{str(exc)[:1].upper()}{str(exc)[1:]}"]
    if changes:
        base = f"/services/v2/service_types/{service_type}/plans/{plan}"
        when = plan_date(client.get(base).get("data", {}).get("attributes", {}), conv)
        if when is None or when < today:
            changes, skipped = [], ["That plan's Sunday has passed, so I left it."]
    for change in changes:
        path = f"{base}/items/{change['item']}"
        try:
            before = client.get(path).get("data", {}).get("attributes", {})
        except PCOError as exc:
            if str(exc).startswith("Not found") or applied:
                skipped.append(f"{change['old']} is no longer in the plan." if str(exc).startswith("Not found")
                               else f"{change['old']} couldn't be read: {exc}")
                continue
            raise
        current = (before.get("title") or "").strip()
        if current == change["new"]:
            applied.append(change)                      # already in place (an earlier run was cut short)
            continue
        is_song = before.get("item_type") == conv.song_item_type
        if is_song != (proposal.get("kind") == "song_quotes") or before.get("item_type") == "header":
            skipped.append(f"{change['old']} isn't the kind of item it was, so I left it.")
            continue
        if current != change["old"]:
            skipped.append(f"{change['old']} was changed by someone after I proposed this, so I left it.")
            continue
        try:
            client.set_item_title(service_type, plan, change["item"], change["new"])
            after = client.get(path).get("data", {}).get("attributes", {})
        except PCOError as exc:
            problems.append(f"{change['old']}: {exc}")
            continue
        if (after.get("title") or "").strip() != change["new"]:
            problems.append(f"{change['old']}: Planning Center still shows \"{after.get('title')}\" after the change.")
            continue
        applied.append(change)
        moved = sorted(k for k in set(before) | set(after)
                       if k not in _IGNORED_WHEN_COMPARING and before.get(k) != after.get(k))
        if moved:
            problems.append(f"{change['old']}: something else on the item is different after the change "
                            f"({', '.join(moved)}).")
    approvals.finish(proposal, {"applied": applied, "skipped": skipped, "problems": problems}, now)
    return _said(proposal, applied, skipped + problems, sunday)


def apply_approved(client_factory, conventions_loader, now: datetime, config: approvals.Config) -> list[str]:
    """Every approved Planning Center proposal, applied. Returns the lines to post (none when
    there is nothing approved, or the gate is off). The client and the conventions are only
    read when there is work."""
    if not config.enabled:
        return []
    ready = [p for p in approvals.approved_for(SYSTEM, now) if config.allows(p.get("kind"))]
    if not ready:
        return []
    approvals.read_ledger()                 # an unreadable record stops everything before a change
    conv, client = conventions_loader(), client_factory()
    today = now.astimezone(conv.zone).date()
    return [scrub(apply_one(proposal, client, conv, today, now)) for proposal in ready]
