"""The words of the weekly People data post (Job G), and what it remembers between weeks.

With show_names false (the default) no name is printed: each profile is a numbered link into
Planning Center. That matters because a reply in the post's Slack thread hands the whole post
to the AI model.

    *People data · Mon Jan 11*
    Each number opens that profile in Planning Center.
    • Likely duplicates: 1 pair: 1 + 2
    • Members with no join date: 3 (1 new): 3, 4, 5

The saved file (cache/people_report.json) holds Planning Center person IDs and nothing else.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from servers.pco.people import CHECKS, Person, Problems
from servers.pco.conventions import PeopleRules
from shared import cache

STATE_FILE = "people_report.json"
PROFILE_URL = "https://people.planningcenteronline.com/people/AC"
LABELS = {"duplicates": "Likely duplicates", "no_join_date": "Members with no join date",
          "no_end_date": "Former members with no end date", "no_household": "Members not in a household",
          "new_profiles": "New profiles this week"}
ALL_CLEAR = "✅ People data: nothing to fix. No new profiles this week."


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
    """A name as it may sit inside a Slack link: nothing that could end the link or start another."""
    return re.sub(r"\s+", " ", re.sub(r"[<>|\[\]`*]", " ", name)).strip() or "(no name)"


def render(problems: Problems, rules: PeopleRules, now: datetime, previous: dict[str, list] | None) -> str:
    numbers: dict[str, int] = {}

    def link(person: Person) -> str:
        label = _plain(person.name) if rules.show_names else str(numbers.setdefault(person.id, len(numbers) + 1))
        return f"<{PROFILE_URL}{person.id}|{label}>"

    now_keys = keys(problems)
    lines = []
    for check in CHECKS:
        found = list(zip(now_keys[check], getattr(problems, check)))
        if not found:
            continue
        total = len(found)
        new = []
        if previous is not None and check != "new_profiles":
            new = [item for key, item in found if key not in previous[check]]
            found = [(k, i) for k, i in found if i in new] + [(k, i) for k, i in found if i not in new]
        shown = found if check == "new_profiles" else found[:rules.per_line]
        if check == "duplicates":
            between = " / " if rules.show_names else " + "
            parts = [f"{link(a)}{between}{link(b)}" for _, (a, b) in shown]
            count = f"{total} pair{'' if total == 1 else 's'}"
        elif check == "new_profiles":
            days = [p.created.astimezone(now.tzinfo) for _, p in shown]
            parts = [f"{link(p)} ({d:%b} {d.day})" for (_, p), d in zip(shown, days)]
            count = str(total)
        else:
            parts = [link(p) for _, p in shown]
            count = str(total)
        if new:
            count += f" ({len(new)} new)"
        more = f", and {total - len(shown)} more" if total > len(shown) else ""
        lines.append(f"• {LABELS[check]}: {count}: {', '.join(parts)}{more}")

    if not lines:
        return ALL_CLEAR
    head = [f"*People data · {now:%a %b} {now.day}*"]
    if not rules.show_names:
        head.append("Each number opens that profile in Planning Center.")
    return "\n".join(head + lines)


def render_counts(problems: Problems) -> str:
    """Numbers only: no names, links, or IDs, so it can be pasted anywhere."""
    lines = [f"{LABELS[name]}: {len(getattr(problems, name))}" for name in CHECKS]
    inactive = sum(1 for p in problems.no_end_date if not p.active)
    lines[CHECKS.index("no_end_date")] += f" ({inactive} of them on inactive profiles)"
    return "\n".join(lines)
