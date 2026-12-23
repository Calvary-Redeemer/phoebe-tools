"""Job F, step 1: save next Sunday's passage and preacher, and (if switched on) the coming
weeks' Planning Center Calendar events, for the Life in the Body draft. Reads only.

The church doesn't have the Calendar app today, so events come from Google Calendar alone.
To add Planning Center's, set  life_in_body.pco_calendar: true  in conventions.yaml.

    python -m servers.pco.body_facts          (prints nothing)
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from servers.pco import server
from servers.pco.conventions import load_conventions
from servers.pco.sunday_facts import facts, read_sunday
from shared.cache import write_json

FILE = "body_pco.json"
INSTANCES = "/calendar/v2/event_instances"
HORIZON_DAYS = 49


def calendar_events(get, today: date, zone) -> list[dict]:
    """Instances from today to the horizon. `public` is false for events Church Center hides."""
    last = today + timedelta(days=HORIZON_DAYS)
    url: str | None = INSTANCES
    params: dict | None = {"filter": "future", "order": "starts_at", "include": "event", "per_page": 100}
    found: list[dict] = []
    for _ in range(20):
        page = get(url, params)
        events = {e["id"]: e.get("attributes", {}) for e in page.get("included") or [] if e.get("type") == "Event"}
        for row in page.get("data") or []:
            attrs = row.get("attributes", {})
            if not attrs.get("starts_at"):
                continue
            start = datetime.fromisoformat(attrs["starts_at"].replace("Z", "+00:00")).astimezone(zone)
            all_day = bool(attrs.get("all_day_event"))
            if start.date() > last:
                return found
            link = ((row.get("relationships") or {}).get("event") or {}).get("data") or {}
            event = events.get(link.get("id"), {})
            if event.get("approval_status") == "R":          # rejected
                continue
            name = (event.get("name") or attrs.get("name") or "").strip()
            if name:
                found.append({"name": name, "date": start.date().isoformat(),
                              "time": None if all_day else start.strftime("%H:%M"),
                              "public": bool(event.get("visible_in_church_center"))})
        url, params = (page.get("links") or {}).get("next"), None
        if not url:
            return found
    return found


def use_calendar(path: str | None) -> bool:
    """Only a plain `true` turns the Planning Center Calendar read on."""
    settings = (yaml.safe_load(Path(path).read_text()) or {}) if path else {}
    return (settings.get("life_in_body") or {}).get("pco_calendar") is True


def next_sunday(today: date) -> date:
    return today + timedelta(days=(6 - today.weekday()) % 7)


def main() -> int:
    try:
        conv = load_conventions()
        now = datetime.now(conv.zone)
        sunday = next_sunday(now.date())
        out: dict = {"generated_at": now.isoformat(timespec="seconds"), "events": [], "problems": []}
        if use_calendar(os.environ.get("PCO_CONVENTIONS_FILE")):
            try:
                out["events"] = calendar_events(server.client().get, now.date(), conv.zone)
            except Exception as exc:                    # the draft is still worth making
                out["problems"].append(f"Planning Center Calendar wasn't read ({exc})")
        out["sermon"] = facts(sunday, read_sunday(sunday, conv), conv)
        write_json(FILE, out)
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
