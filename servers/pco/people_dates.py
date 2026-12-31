"""Filling "Date Joined" and "Date Ended" from the People post's thread, after a ✅.

A volunteer replies under the weekly People post, one line for each date:

    Joined: Ann Example 3/14/2019
    Ended: Bob Sample May 1, 2024

and an approver puts a ✅ on that reply. A script with no AI in it (every few minutes) does the
rest. It only ever fills a blank field: the person must be one Planning Center currently shows as
missing that date, the name must match exactly one of them, and nothing is overwritten or deleted.
Off unless approvals.kinds.member_date is true.

    python -m servers.pco.people_dates

Needs PCO_ENV_FILE, PCO_CONVENTIONS_FILE, PHOEBE_STATE_DIR, SLACK_ENV_FILE.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from servers.pco.client import PCOClient
from servers.pco.conventions import PeopleRules, load_conventions
from servers.pco.people import Person, _all_pages, _field_id, _norm, _rel_ids, find_problems, read_people
from shared import approvals
from shared.desk_slack import DeskSlack
from shared.safe_text import scrub

KIND = "member_date"
YES = "white_check_mark"
OPEN_FOR = timedelta(days=14)
HOW = ('If you know one of these dates, just say so here, like "Ann Example joined March 14, 2019" or '
       '"Bob Sample left May 1, 2024" (one person to a line), then ✅ your message and I\'ll fill it in.')
_DATE = r"(\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})"
_PLAIN = re.compile(r"(?i)^\s*(.+?)\s+(joined|left|ended)(?:\s+(?:us|the church))?(?:\s+on)?\s*:?\s+" + _DATE + r"\s*[.!]?\s*$")
_COMMAND = re.compile(r"(?i)^[\s*]*(joined|ended)\b")


def read_line(line: str) -> tuple[bool, str, str] | None:
    """(joined?, name, date as typed) from one line, in either order of words."""
    line = line.replace("*", "")
    match = _LINE.match(line)
    if match:
        return match.group(1).lower() == "joined", match.group(2).strip(), match.group(3)
    match = _PLAIN.match(line)
    if match:
        return match.group(2).lower() == "joined", match.group(1).strip(), match.group(3)
    return None


def is_dates(text: str) -> bool:
    return bool(_COMMAND.match(text)) or any(read_line(line) for line in html.unescape(text).splitlines())

_LINE = re.compile(r"(?i)^\s*(joined|ended)\s*:?\s+(.+?)[\s,:\-–]+"
                   r"(\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4})\s*$")
_FORMATS = ("%m/%d/%Y", "%Y-%m-%d", "%B %d %Y", "%b %d %Y")


def read_date(text: str) -> date | None:
    text = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", str(text))
    text = " ".join(str(text).replace(",", " ").replace(".", " ").split())
    for fmt in _FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def folder(state: Path) -> Path:
    return state / "people_dates"


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def remember(state: Path, channel: str, ts: str, now: datetime) -> None:
    """Watch the thread of a People post for dates."""
    _save(folder(state) / f"{ts.replace('.', '_')}.json",
          {"channel": channel, "ts": ts, "expires": (now + OPEN_FOR).isoformat(), "done": []})


def _matches(typed: str, people: list[Person]) -> list[Person]:
    wanted = _norm(typed)
    return [p for p in people
            if wanted == _norm(p.name) or any(wanted == first + p.last_name for first in p.first_names)]


def _current(client: PCOClient, person_id: str, field_id: str) -> str:
    rows, _ = _all_pages(client, f"/people/v2/people/{person_id}/field_data")
    for row in rows:
        value = row.get("attributes", {}).get("value")
        if field_id in _rel_ids(row, "field_definition") and value not in (None, "", []):
            return str(value)
    return ""


def _style(client: PCOClient, field_id: str) -> str:
    """How this field's dates are already written, so a new one matches."""
    page = client.get("/people/v2/field_data", {"where[field_definition_id]": field_id, "per_page": 5})
    for row in page.get("data") or []:
        if re.match(r"^\d{2}/\d{2}/\d{4}$", str(row.get("attributes", {}).get("value"))):
            return "%m/%d/%Y"
    return "%Y-%m-%d"


def _shown(value: str) -> str:
    """Typed or stored text going back into Slack: it must not become a mention or a link."""
    return html.escape(" ".join(str(value).split())[:80], quote=False).replace("|", " ")


def fill(text: str, client: PCOClient, rules: PeopleRules, now: datetime) -> list[str]:
    """Do one approved reply. Returns a sentence for each line."""
    missing = find_problems(read_people(client, rules), rules, now)
    definitions, extra = _all_pages(client, "/people/v2/field_definitions", {"include": "tab"})
    tabs = {str(t.get("id")): t.get("attributes", {}).get("name") for t in extra if t.get("type") == "Tab"}
    said = []
    for line in filter(str.strip, html.unescape(text).splitlines()):
        read = read_line(line)
        if not read:
            said.append(f"• I couldn't follow \"{_shown(line)}\". Say it like \"Ann Example joined March 14, 2019\".")
            continue
        joined, name, typed = read
        day = read_date(typed)
        label = rules.join_date_field if joined else rules.end_date_field
        if day is None or not date(1900, 1, 1) <= day <= now.date():
            said.append(f"• Not set for {_shown(name)}: \"{_shown(typed)}\" isn't a date that has happened.")
            continue
        found = _matches(name, missing.no_join_date if joined else missing.no_end_date)
        if len(found) != 1:
            why = "more than one profile has that name" if found else f"no one by that name is missing \"{label}\""
            said.append(f"• Not set for {_shown(name)}: {why}.")
            continue
        person = found[0]
        try:
            field_id = _field_id(definitions, tabs, label, rules.field_tab)
            if _current(client, person.id, field_id):
                said.append(f"• Left alone, {_shown(person.name)}: \"{label}\" already has a date.")
                continue
            client.add_field_date(person.id, field_id, day.strftime(_style(client, field_id)))
            if read_date(_current(client, person.id, field_id)) != day:
                said.append(f"• Check {_shown(person.name)}: I saved \"{label}\" but it doesn't read back as {day}.")
                continue
        except RuntimeError as exc:
            said.append(f"• Not set for {_shown(person.name)}: {exc}")
            continue
        said.append(f"• {_shown(person.name)}: \"{label}\" set to {day:%b} {day.day}, {day.year}.")
    return said


def apply(state: Path, now: datetime, rules: PeopleRules, config: approvals.Config, slack: DeskSlack,
          client_factory) -> list[str]:
    """One pass over the watched posts. Returns problems that stopped a post being checked."""
    if not config.allows(KIND):
        return []
    problems = []
    for path in sorted(folder(state).glob("*.json")):
        try:
            item = json.loads(path.read_text())
            if datetime.fromisoformat(item["expires"]) <= now:
                path.unlink()
                continue
            for reply in slack.thread(item["channel"], item["ts"])[1:]:
                ts, text = str(reply.get("ts")), str(reply.get("text") or "")
                if ts in item["done"] or reply.get("user") == config.bot_user or not is_dates(text):
                    continue
                by = [u for r in reply.get("reactions") or [] if r.get("name") == YES for u in r.get("users") or []
                      if u != config.bot_user and (config.approvers is None or u in config.approvers)]
                if not by:
                    continue
                # Recorded before anything is changed: one ✅ is acted on once.
                item["done"].append(ts)
                _save(path, item)
                if reply.get("edited"):     # it may not say what it said when it was approved
                    said = ["*Nothing changed*: that reply was edited. Post it as a new message and ✅ that one."]
                else:
                    try:
                        said = [f"*Planning Center* (✅ from <@{by[0]}>):", *fill(text, client_factory(), rules, now)]
                    except RuntimeError as exc:
                        said = [f"*Nothing confirmed*: {exc} To try again, post the lines again and ✅ them."]
                slack.post(item["channel"], scrub("\n".join(said)), item["ts"])
        except Exception as exc:                       # one bad post must not block the others
            problems.append(str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)
    return problems


def main() -> int:
    state = Path(os.environ.get("PHOEBE_STATE_DIR", "/opt/data/phoebe-state"))
    try:
        if not any(folder(state).glob("*.json")):
            return 0
        conventions = load_conventions()
        problems = apply(state, datetime.now(timezone.utc).astimezone(conventions.zone), conventions.people,
                         approvals.load_config(), DeskSlack.from_env(), PCOClient.from_env)
    except Exception as exc:
        problems = [str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__]
    if problems:
        print(problems[0], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
