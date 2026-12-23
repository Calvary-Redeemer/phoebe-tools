"""The words of the Life in the Body draft: merge the two calendars, then lay the doc out."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from html import escape

THIS_WEEK_DAYS = 7


def _words(name: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", name.lower().replace("'", "").replace("’", ""))) - {"the", "a", "at", "of", "and"}


def _minutes(clock: str | None) -> int | None:
    return int(clock[:2]) * 60 + int(clock[3:5]) if clock else None


def same_event(a: dict, b: dict) -> bool:
    """One event written in both calendars: same day, close times, and much the same name."""
    if a["date"] != b["date"]:
        return False
    x, y = _minutes(a.get("time")), _minutes(b.get("time"))
    if x is not None and y is not None and abs(x - y) > 120:
        return False
    one, two = _words(a["name"]), _words(b["name"])
    return bool(one and two) and (one <= two or two <= one or len(one & two) / len(one | two) >= 0.6)


def merge(google: list[dict], pco: list[dict]) -> list[dict]:
    """Every event once. Google's name is kept; a time is taken from whichever has one.
    `check` marks an event found only in Planning Center and hidden from its public pages."""
    out = [{**e, "check": False} for e in google]
    for event in pco:
        twin = next((o for o in out if same_event(o, event)), None)
        if twin:
            twin["time"] = twin.get("time") or event.get("time")
        else:
            out.append({**event, "check": not event.get("public", True)})
    return sorted(out, key=lambda e: (e["date"], e.get("time") or "", e["name"].lower()))


def day(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%a %b} {d.day}"


def clock(value: str | None) -> str:
    if not value:
        return ""
    t = datetime.strptime(value, "%H:%M")
    return t.strftime("%-I %p" if t.minute == 0 else "%-I:%M %p")


def listing(events: list[dict]) -> list[str]:
    """One line per event name; a repeating one lists its other dates."""
    groups: dict[str, list[dict]] = {}
    for event in events:
        groups.setdefault(" ".join(sorted(_words(event["name"]))), []).append(event)
    lines = []
    for rows in groups.values():
        first = rows[0]
        line = f"{first['name']}: {day(first['date'])}" + (f", {clock(first.get('time'))}" if first.get("time") else "")
        if len(rows) > 1:
            line += f" (also {', '.join(day(r['date']) for r in rows[1:])})"
        if any(r["check"] for r in rows):
            line += "  [not public in Planning Center: check before sending]"
        lines.append(line)
    return lines


def split(events: list[dict], today: date) -> tuple[list[dict], list[dict]]:
    edge = (today + timedelta(days=THIS_WEEK_DAYS)).isoformat()
    now = today.isoformat()
    ahead = [e for e in events if e["date"] >= now]
    return [e for e in ahead if e["date"] <= edge], [e for e in ahead if e["date"] > edge]


def doc_html(today: date, events: list[dict], sermon: dict, *, cfc_week: bool, cfc: dict | None,
             finance_week: bool) -> str:
    def bullets(rows: list[str]) -> str:
        return "<ul>" + "".join(f"<li>{escape(r)}</li>" for r in rows) + "</ul>" if rows else "<p>[Nothing found]</p>"

    this_week, later = split(events, today)
    body = ["<h1>Life in the Body</h1>", "<h2>Announcements</h2>", "<p>[Anything announced Sunday or posted in BAND]</p>",
            "<h2>This week</h2>", bullets(listing(this_week)),
            "<h2>On the horizon</h2>", bullets(listing(later)), "<h2>This Sunday</h2>"]
    if sermon.get("problem"):
        body.append(f"<p>[Passage and preacher: {escape(sermon['problem'])}]</p>")
    else:
        body.append(f"<p>{escape(sermon['passage'])}, “{escape(sermon['title'])}”, "
                    f"{escape(sermon['preacher'])} preaching.</p>")
    if finance_week:
        body += ["<h2>Financial update</h2>", "<p>[From the treasurer]</p>"]
    if cfc_week:
        body.append("<h2>Calvary Family of Churches</h2>")
        if cfc:
            body.append(f"<p>[Trim to a short summary. From “{escape(cfc['subject'])}”:]</p>")
            body += [f"<p>{escape(line)}</p>" for line in cfc["excerpt"].splitlines()]
        else:
            body.append("<p>[Summary of this month's CFC email]</p>")
    body += ["<h2>Ongoing</h2>", "<p>[E4:12, Fellowship Groups, K4T, RISE, Sunday and Monthly Prayer]</p>"]
    return ("<html><head><meta charset=\"utf-8\"></head><body style=\"font-family:Arial,sans-serif;"
            "font-size:11pt\">" + "".join(body) + "</body></html>")
