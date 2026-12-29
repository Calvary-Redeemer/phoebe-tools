"""The words of the weekly People data post (Job G), and what it remembers between weeks.

Each line says what to do. A week lists only what is new since the last post; the first post of
a month also lists the older items still open, so an unchanged backlog is not repeated weekly.

Profiles are shown by name, each a link into Planning Center. Brandon allowed names in this
post on Dec 28, 2026, knowing that a reply in its Slack thread hands the post to the AI model.
With show_names false each profile is a numbered link instead and no name is printed.

    *People records · Mon Jan 11*
    • Add "Date Joined" (Membership Attributes tab): Ann Example, Bob Sample

The saved file (cache/people_report.json) holds Planning Center person IDs and nothing else.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from servers.pco.people import CHECKS, Person, Problems
from servers.pco.conventions import PeopleRules
from shared import cache, safe_text

STATE_FILE = "people_report.json"
PROFILE_URL = "https://people.planningcenteronline.com/people/AC"
LABELS = {"duplicates": "Likely duplicates", "no_join_date": "Members with no join date",
          "no_end_date": "Former members with no end date", "no_household": "Members not in a household",
          "new_profiles": "New profiles this week"}                     # the --counts wording
ALL_CLEAR = "✅ People records: nothing to fix."


def actions(rules: PeopleRules) -> dict[str, str]:
    """What the post asks someone to do about each check."""
    tab = f"({rules.field_tab} tab)"
    return {"duplicates": "Merge each pair, if it is one person",
            "no_join_date": f'Add "{rules.join_date_field}" {tab}',
            "no_end_date": f'Add "{rules.end_date_field}" {tab}',
            "no_household": "Add to a household",
            "new_profiles": "New this week, check membership and household"}


def keys(problems: Problems) -> dict[str, list]:
    """Each check's findings as person IDs: what is saved, and compared next week."""
    found = {name: [p.id for p in getattr(problems, name)] for name in CHECKS if name != "duplicates"}
    found["duplicates"] = [sorted([a.id, b.id], key=int) for a, b in problems.duplicates]
    return found


def load_previous() -> dict[str, list] | None:
    """Last week's IDs, or None on the first run or when the file can't be read."""
    try:
        checks = json.loads(cache.cache_path(STATE_FILE).read_text())["checks"]
        return {name: list(checks.get(name) or []) for name in CHECKS}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, cache.CacheError):
        return None


def save(problems: Problems, now: datetime) -> None:
    cache.write_json(STATE_FILE, {"generated_at": now.isoformat(), "checks": keys(problems)})


def _plain(name: str) -> str:
    """A name as it may sit inside a Slack link: nothing that could end the link or start another,
    make Hermes upload a file ("media:"), or read as a proposal code to the ✅ gate."""
    name = safe_text.scrub(re.sub(r"[<>|\[\]`*]", " ", name))
    name = re.sub(r"(?i)\bP-(?=[A-Z0-9]{4})", "P\u2011", name)
    return re.sub(r"\s+", " ", name).strip() or "(no name)"


def render(problems: Problems, rules: PeopleRules, now: datetime, previous: dict[str, list] | None) -> str:
    numbers: dict[str, int] = {}

    def link(person: Person) -> str:
        label = _plain(person.name) if rules.show_names else str(numbers.setdefault(person.id, len(numbers) + 1))
        return f"<{PROFILE_URL}{person.id}|{label}>"

    now_keys = keys(problems)
    if not any(now_keys.values()):
        return ALL_CLEAR
    # The job runs on Mondays, so day 1 to 7 is the month's first post.
    monthly = previous is None or now.day <= 7
    lines = []
    for check, action in actions(rules).items():
        found = list(zip(now_keys[check], getattr(problems, check)))
        if previous is not None and check != "new_profiles":
            new = [(k, i) for k, i in found if k not in previous[check]]
            found = new + [(k, i) for k, i in found if (k, i) not in new] if monthly else new
        if not found:
            continue
        shown = found if check == "new_profiles" else found[:rules.per_line]
        if check == "duplicates":
            between = " / " if rules.show_names else " + "
            parts = [f"{link(a)}{between}{link(b)}" for _, (a, b) in shown]
        elif check == "new_profiles":
            days = [p.created.astimezone(now.tzinfo) for _, p in shown]
            parts = [f"{link(p)} ({d:%b} {d.day})" for (_, p), d in zip(shown, days)]
        else:
            parts = [link(p) for _, p in shown]
        more = f", and {len(found) - len(shown)} more after these" if len(found) > len(shown) else ""
        lines.append(f"• {action}: {', '.join(parts)}{more}")

    title = f"*People records · {now:%a %b} {now.day}*"
    if not lines:
        return f"{title}: nothing new to fix."
    if monthly:
        title += " · everything still open"
    head = [title]
    if not rules.show_names:
        head.append("Each number opens that profile in Planning Center People.")
    return "\n".join(head + lines)


def render_counts(problems: Problems) -> str:
    """Numbers only: no names, links, or IDs, so it can be pasted anywhere."""
    lines = [f"{LABELS[name]}: {len(getattr(problems, name))}" for name in CHECKS]
    inactive = sum(1 for p in problems.no_end_date if not p.active)
    lines[CHECKS.index("no_end_date")] += f" ({inactive} of them on inactive profiles)"
    return "\n".join(lines)
