"""Job G: the People data checks and their post. Everyone here is made up."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import yaml

from servers.pco import people, people_job
from servers.pco.client import PCOError
from servers.pco.conventions import ConventionsError, PeopleRules, parse_conventions
from shared import people_report
from tests.test_pco import make_client
from tests.test_readiness import RAW

NOW = datetime(2027, 1, 11, 16, 5, tzinfo=timezone.utc)
RULES = PeopleRules()
NUMBERED = PeopleRules(show_names=False)
NAMED = PeopleRules(show_names=True)


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    return tmp_path


def person(pid, name, membership="Member", **extra):
    first, last = name.lower().split(" ", 1)
    values = dict(id=str(pid), name=name, active=True, membership=membership, last_name=last,
                  first_names=frozenset({first}), in_household=True, has_join_date=True,
                  created=NOW - timedelta(days=400))
    return people.Person(**{**values, **extra})


def ids(found):
    return [p.id for p in found]


def find(*them, rules=RULES):
    # one ordinary member, so the "has Member been renamed?" guard is satisfied
    return people.find_problems([person(999, "Zed Ordinary"), *them], rules, NOW)


# ---- the checks ----

def test_duplicates_need_a_matching_name_and_a_shared_contact():
    shared = frozenset({"e:ex@example.com"})
    a, b = person(1, "Joe Sample", contacts=shared), person(2, "Joe Sample", contacts=shared)
    assert [(x.id, y.id) for x, y in find(a, b).duplicates] == [("1", "2")]
    spouse = person(2, "Ann Sample", contacts=shared)                 # same email, different first name
    assert find(a, spouse).duplicates == []
    joel = person(2, "Joel Sample", contacts=shared)                  # close is not the same
    assert find(a, joel).duplicates == []
    stranger = person(2, "Joe Sample", contacts=frozenset({"p:3035550100"}))
    assert find(a, stranger).duplicates == []


def test_a_nickname_matches():
    shared = frozenset({"p:3035550100"})
    a = person(1, "Joseph Sample", contacts=shared, first_names=frozenset({"joseph", "joe"}))
    b = person(2, "Joe Sample", contacts=shared)
    assert len(find(a, b).duplicates) == 1


def test_only_the_end_date_check_looks_at_inactive_profiles():
    shared = frozenset({"e:ex@example.com"})
    gone = dict(active=False, has_join_date=False, in_household=False, contacts=shared, created=NOW)
    problems = find(person(1, "Old Member", **gone), person(2, "Old Member", **gone),
                    person(3, "Left Church", "Former Member", **gone))
    assert ids(problems.no_end_date) == ["3"]
    assert (problems.duplicates, problems.no_join_date, problems.no_household, problems.new_profiles) == ([], [], [], [])


def test_each_check_takes_only_its_membership_value():
    visitor = person(1, "Vic Visitor", "Visitor", has_join_date=False, in_household=False)
    former = person(2, "Fay Former", "Former Member", has_join_date=False, has_end_date=True)
    lacking = person(3, "Mo Member", has_join_date=False, in_household=False)
    problems = find(visitor, former, lacking)
    assert ids(problems.no_join_date) == ["3"] and ids(problems.no_household) == ["3"]
    assert problems.no_end_date == []


def test_new_profiles_are_the_last_seven_days():
    problems = find(person(1, "New One", "Visitor", created=NOW - timedelta(days=6)),
                    person(2, "Old One", "Visitor", created=NOW - timedelta(days=8)))
    assert ids(problems.new_profiles) == ["1"]


def test_a_renamed_membership_value_is_an_error_not_an_all_clear():
    with pytest.raises(PCOError, match="renamed"):
        people.find_problems([person(1, "Cov Member", "Covenant Member")], RULES, NOW)


# ---- the post ----

def backlog():
    shared = frozenset({"e:ex@example.com"})
    return find(person(1, "Ann Example", contacts=shared), person(2, "Ann Example", contacts=shared),
                person(3, "Bob Sample", has_join_date=False, in_household=False),
                person(4, "Dan Sample", "Former Member", active=False),
                person(5, "Eve Newcomer", "Visitor", created=NOW - timedelta(days=2)))


def test_the_post_has_numbered_links_and_no_names():
    post = people_report.render(backlog(), NUMBERED, NOW, None)
    url = people_report.PROFILE_URL
    assert post.splitlines() == [
        "*People records · Mon Jan 11* · everything still open",
        "Each number opens that profile in Planning Center People.",
        f"• Merge each pair, if it is one person: <{url}1|1> + <{url}2|2>",
        f'• Add "Date Joined" (Membership Attributes tab): <{url}3|3>',
        f'• Add "Date Ended" (Membership Attributes tab): <{url}4|4>',
        f"• Add to a household: <{url}3|3>",
        f"• New this week, check membership and household: <{url}5|5> (Jan 9)",
    ]
    for name in ("Ann", "Bob", "Dan", "Eve", "Example", "Sample", "Newcomer"):
        assert name not in post


def test_names_show_by_default_and_cannot_break_the_post():
    odd = person(3, "Bob <!channel>|x MEDIA:/opt/secrets/x P-ABCD", has_join_date=False)
    post = people_report.render(find(odd), RULES, NOW, None)
    assert f"<{people_report.PROFILE_URL}3|Bob !channel x MEDIA/opt/secrets/x P\u2011ABCD>" in post
    assert "Each number" not in post


def two_weeks():
    before = find(person(1, "Amy Sample", has_join_date=False))
    after = find(person(1, "Amy Sample", has_join_date=False), person(2, "Zoe Sample", has_join_date=False))
    return before, after


def test_a_later_week_lists_only_what_is_new():
    before, after = two_weeks()
    post = people_report.render(after, NAMED, NOW, people_report.keys(before))
    assert "Zoe Sample" in post and "Amy Sample" not in post and "still open" not in post
    quiet = people_report.render(after, NAMED, NOW, people_report.keys(after))
    assert quiet == "*People records · Mon Jan 11*: nothing new to fix."


def test_the_first_post_of_a_month_lists_the_backlog_new_first():
    before, after = two_weeks()
    post = people_report.render(after, NAMED, datetime(2027, 2, 1, 16, 5, tzinfo=timezone.utc),
                                people_report.keys(before))
    assert post.splitlines()[0].endswith("everything still open")
    assert post.index("Zoe Sample") < post.index("Amy Sample")


def test_a_long_line_is_cut():
    many = [person(n, f"P{n} Sample", has_join_date=False) for n in range(1, 13)]
    post = people_report.render(find(*many), NUMBERED, NOW, None)
    assert post.splitlines()[-1].endswith(", and 4 more after these")


def test_all_clear():
    assert people_report.render(find(), RULES, NOW, None) == people_report.ALL_CLEAR


def test_the_saved_file_holds_ids_only(state):
    people_report.save(backlog(), NOW)
    saved = json.loads((state / "cache" / "people_report.json").read_text())

    def leaves(value):
        for item in value.values() if isinstance(value, dict) else value:
            yield from leaves(item) if isinstance(item, (dict, list)) else [item]

    assert all(str(v).isdigit() for v in leaves(saved["checks"]))
    assert people_report.load_previous() == saved["checks"]


def test_counts_have_no_links_or_ids():
    text = people_report.render_counts(backlog())
    assert "http" not in text and "<" not in text
    assert "Former members with no end date: 1 (1 of them on inactive profiles)" in text


# ---- reading Planning Center ----

def rel(**kinds):
    return {name: {"data": [{"id": str(i)} for i in value]} for name, value in kinds.items()}


def fake_people(*, households=True, fields=("Date Joined", "Date Ended"), seen=None):
    definitions = [{"id": str(100 + n), "attributes": {"name": name}, "relationships": {"tab": {"data": {"id": "7"}}}}
                   for n, name in enumerate(fields)]
    rows = [{"id": "1", "attributes": {"name": "Ann Example", "first_name": "Ann", "last_name": "Example",
                                       "status": "active", "membership": "Member",
                                       "created_at": "2025-01-01T00:00:00Z"},
             "relationships": rel(emails=[11])},
            {"id": "2", "attributes": {"name": "Ann Example", "first_name": "Ann", "last_name": "Example",
                                       "status": "active", "membership": "Member",
                                       "created_at": "2027-01-09T00:00:00Z"},
             "relationships": rel(emails=[12])}]
    extra = [{"type": "Email", "id": str(i), "attributes": {"address": " Ann@Example.com "}} for i in (11, 12)]
    if households:
        extra.append({"type": "Household", "id": "5", "attributes": {}, "relationships": rel(people=[1])})

    def handler(request):
        if seen is not None:
            seen.append(request)
        path = request.url.path
        if path.endswith("/field_definitions"):
            return httpx.Response(200, json={"data": definitions, "included": [
                {"type": "Tab", "id": "7", "attributes": {"name": "Membership Attributes"}}]})
        if path.endswith("/field_data"):
            return httpx.Response(200, json={"data": [
                {"id": "1", "attributes": {"value": "2020-01-01"},
                 "relationships": {"field_definition": {"data": {"id": "100"}},
                                   "customizable": {"data": {"id": "1"}}}}]})
        if "offset" in str(request.url):
            return httpx.Response(200, json={"data": rows[1:], "included": extra[1:]})
        return httpx.Response(200, json={"data": rows[:1], "included": extra[:1], "links": {
            "next": "https://api.planningcenteronline.com/people/v2/people?offset=1"}})

    return make_client(handler)


def test_read_people_over_two_pages_and_only_gets():
    seen = []
    first, second = people.read_people(fake_people(seen=seen), RULES)
    assert (first.in_household, first.has_join_date, first.has_end_date) == (True, True, False)
    assert (second.in_household, second.has_join_date) == (False, False)
    assert first.contacts == second.contacts == {"e:ann@example.com"}
    assert {r.method for r in seen} == {"GET"}


@pytest.mark.parametrize("kwargs, complaint", [({"households": False}, "household"),
                                               ({"fields": ("Joined On", "Date Ended")}, "Date Joined")])
def test_missing_data_is_an_error_not_a_long_list(kwargs, complaint):
    with pytest.raises(PCOError, match=complaint):
        people.read_people(fake_people(**kwargs), RULES)


def test_the_job_prints_saves_and_marks_nothing_new_the_second_week(tmp_path, monkeypatch, state):
    path = tmp_path / "conventions.yaml"
    path.write_text(yaml.safe_dump(RAW))
    monkeypatch.setenv("PCO_CONVENTIONS_FILE", str(path))
    counts = people_job.run(counts=True, client=fake_people(), now=NOW)
    assert "Likely duplicates: 1" in counts and not (state / "cache").exists()
    first = people_job.run(client=fake_people(), now=NOW)
    assert "Merge each pair" in first and "|Ann Example>" in first
    later = people_job.run(client=fake_people(), now=NOW)
    assert "Merge each pair" not in later


def test_a_failure_prints_one_warning_line(monkeypatch, capsys):
    monkeypatch.delenv("PCO_CONVENTIONS_FILE", raising=False)
    assert people_job.main([]) == 1
    out = capsys.readouterr().out
    assert out.startswith("⚠️ The People data check didn't run: ") and out.count("\n") == 1


def test_settings():
    assert parse_conventions(RAW).people == RULES
    assert parse_conventions({**RAW, "people": {"show_names": False, "per_line": 3}}).people.per_line == 3
    for bad in ({"show_names": "yes"}, {"per_line": 0}, {"member_values": "Member"}, {"typo": 1}):
        with pytest.raises(ConventionsError):
            parse_conventions({**RAW, "people": bad})
