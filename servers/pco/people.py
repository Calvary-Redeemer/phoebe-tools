"""The weekly People data check (Job G): read Planning Center People, find records to fix.

Read only. There is deliberately no MCP tool for any of this: a tool's result goes to the AI
model, and member information never leaves the church. servers/pco/people_job.py runs it as a
script and its printed text is the Slack post.

`read_people` turns the API's records into `Person` values holding only what the checks need;
`find_problems` is a pure function of those.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from servers.pco.client import PCOClient, PCOError
from servers.pco.conventions import PeopleRules

CHECKS = ("duplicates", "no_join_date", "no_end_date", "no_household", "new_profiles")


@dataclass(frozen=True)
class Person:
    id: str
    name: str
    active: bool
    membership: str
    created: datetime | None = None
    last_name: str = ""
    first_names: frozenset[str] = frozenset()     # first name, nickname, given name; letters only
    contacts: frozenset[str] = frozenset()        # emails and phone numbers, to spot duplicates
    in_household: bool = False
    has_join_date: bool = False
    has_end_date: bool = False


@dataclass(frozen=True)
class Problems:
    duplicates: list[tuple[Person, Person]] = field(default_factory=list)
    no_join_date: list[Person] = field(default_factory=list)
    no_end_date: list[Person] = field(default_factory=list)
    no_household: list[Person] = field(default_factory=list)
    new_profiles: list[Person] = field(default_factory=list)


def _norm(text) -> str:
    return re.sub(r"[^\w]|_", "", str(text or "").casefold())


def _rel_ids(record: dict, name: str) -> list[str]:
    data = ((record.get("relationships") or {}).get(name) or {}).get("data")
    if isinstance(data, dict):
        data = [data]
    return [str(item["id"]) for item in data or [] if item.get("id") is not None]


def _when(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def _field_id(definitions: list[dict], tabs: dict[str, str], name: str, tab: str) -> str:
    """The ID of the custom field called `name`. Missing is an error: without it every
    member would be reported as having no date."""
    found = [d for d in definitions
             if _norm(d.get("attributes", {}).get("name")) == _norm(name)
             and not d.get("attributes", {}).get("deleted_at")]
    if len(found) > 1:
        found = [d for d in found if any(_norm(tabs.get(t)) == _norm(tab) for t in _rel_ids(d, "tab"))]
    if len(found) != 1:
        raise PCOError(f"Planning Center People has {'no' if not found else 'more than one'} "
                       f"field called \"{name}\" that Phoebe can read.")
    return str(found[0]["id"])


def _all_pages(client: PCOClient, path: str, params: dict | None = None,
               max_pages: int = 200) -> tuple[list[dict], list[dict]]:
    """Every page of a collection, with its side-loaded `included` records. Raises rather
    than stopping short: a check run on part of the records would call the rest fine."""
    params = {"per_page": 100, **(params or {})}
    records: list[dict] = []
    included: list[dict] = []
    next_url: str | None = path
    for page_number in range(max_pages):
        page = client.get(next_url, params if page_number == 0 else None)
        records.extend(page.get("data") or [])
        included.extend(page.get("included") or [])
        next_url = (page.get("links") or {}).get("next")
        if not next_url:
            return records, included
    raise PCOError(f"Planning Center has more than {max_pages} pages for {path}; stopped.")


def read_people(client: PCOClient, rules: PeopleRules) -> list[Person]:
    definitions, extra = _all_pages(client, "/people/v2/field_definitions", {"include": "tab"})
    tabs = {str(t.get("id")): t.get("attributes", {}).get("name") for t in extra if t.get("type") == "Tab"}
    join_field = _field_id(definitions, tabs, rules.join_date_field, rules.field_tab)
    end_field = _field_id(definitions, tabs, rules.end_date_field, rules.field_tab)

    dated: dict[str, set[str]] = {join_field: set(), end_field: set()}
    values, _ = _all_pages(client, "/people/v2/field_data")
    for row in values:
        if row.get("attributes", {}).get("value") in (None, "", []):
            continue
        for definition in _rel_ids(row, "field_definition"):
            if definition in dated:
                dated[definition].update(_rel_ids(row, "customizable"))
    if not dated[join_field] and not dated[end_field]:
        raise PCOError("Planning Center returned no join or end dates at all, so the date checks can't be trusted.")

    rows, extra = _all_pages(client, "/people/v2/people",
                                               {"include": "emails,phone_numbers,households"})
    contacts: dict[str, set[str]] = {}
    contact_by_id: dict[tuple[str, str], str] = {}
    housed: set[str] = set()
    for record in extra:
        kind, attrs = record.get("type"), record.get("attributes", {})
        if kind == "Household":
            housed.update(_rel_ids(record, "people"))
            continue
        if kind == "Email":
            value = "e:" + str(attrs.get("address") or "").strip().casefold()
        elif kind == "PhoneNumber":
            value = "p:" + re.sub(r"\D", "", str(attrs.get("number") or ""))[-10:]
        else:
            continue
        if len(value) < 9:                       # empty, or a number too short to mean anything
            continue
        contact_by_id[(kind, str(record.get("id")))] = value
        for pid in _rel_ids(record, "person"):
            contacts.setdefault(pid, set()).add(value)

    people = []
    for row in rows:
        pid, attrs = str(row["id"]), row.get("attributes", {})
        own = set(contacts.get(pid, ()))
        for relation, kind in (("emails", "Email"), ("phone_numbers", "PhoneNumber")):
            own.update(contact_by_id[(kind, i)] for i in _rel_ids(row, relation) if (kind, i) in contact_by_id)
        name = str(attrs.get("name") or "").strip() or \
            " ".join(str(attrs.get(k) or "") for k in ("first_name", "last_name")).strip()
        people.append(Person(
            id=pid,
            name=name or "(no name)",
            active=attrs.get("status") == "active",
            membership=str(attrs.get("membership") or "").strip(),
            created=_when(attrs.get("created_at")),
            last_name=_norm(attrs.get("last_name")),
            first_names=frozenset(_norm(attrs.get(k)) for k in ("first_name", "nickname", "given_name")) - {""},
            contacts=frozenset(own),
            in_household=pid in housed or bool(_rel_ids(row, "households")),
            has_join_date=pid in dated[join_field],
            has_end_date=pid in dated[end_field],
        ))
    if people and not any(p.in_household for p in people):
        raise PCOError("Planning Center didn't say who is in a household, so that check can't be trusted.")
    return people


def find_problems(people: list[Person], rules: PeopleRules, now: datetime) -> Problems:
    """Every check looks at active profiles only, except the end date: someone who has left
    has often been made inactive, so former members are checked either way."""
    people = sorted(people, key=lambda p: (p.last_name, p.name.casefold(), int(p.id)))
    members = {_norm(v) for v in rules.member_values}
    former = {_norm(v) for v in rules.former_member_values}
    active = [p for p in people if p.active]
    current = [p for p in active if _norm(p.membership) in members]
    if not current:
        raise PCOError("No active profile has the membership value "
                       f"\"{', '.join(rules.member_values)}\". Has it been renamed?")

    same_last: dict[str, list[Person]] = {}
    for person in active:
        if person.last_name:
            same_last.setdefault(person.last_name, []).append(person)
    duplicates = [(a, b)
                  for group in same_last.values()
                  for i, a in enumerate(group) for b in group[i + 1:]
                  if a.first_names & b.first_names and a.contacts & b.contacts]

    since = now - timedelta(days=rules.new_profile_days)
    return Problems(
        duplicates=duplicates,
        no_join_date=[p for p in current if not p.has_join_date],
        no_end_date=[p for p in people if _norm(p.membership) in former and not p.has_end_date],
        no_household=[p for p in current if not p.in_household],
        new_profiles=sorted((p for p in active if p.created and p.created >= since), key=lambda p: p.created),
    )
