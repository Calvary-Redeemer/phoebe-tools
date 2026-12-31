"""Join and end dates from the People post's thread. Everyone here is made up."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from servers.pco import people, people_dates, people_job
from servers.pco.client import PCOError
from servers.pco.conventions import PeopleRules
from shared import approvals
from tests.test_pco import make_client

NOW = datetime(2027, 1, 4, 10, 0, tzinfo=timezone.utc)
RULES = PeopleRules()
ON = approvals.Config(enabled=True, channel="C0TEST1234", bot_user="U0BOT00000", kinds={"member_date": True})


def person(pid, name, **extra):
    first, last = name.lower().split(" ", 1)
    values = dict(id=str(pid), name=name, active=True, membership="Member", last_name=last,
                  first_names=frozenset({first}), in_household=True, has_join_date=True)
    return people.Person(**{**values, **extra})


class Planning:
    """Just enough of the People API: two date fields and what is saved in them."""

    def __init__(self, saved=None, refuse=0):
        self.saved, self.writes, self.refuse = dict(saved or {}), [], refuse

    def client(self):
        def handle(request: httpx.Request):
            path = request.url.path
            if request.method == "POST":
                if self.refuse:
                    return httpx.Response(self.refuse)
                attrs = json.loads(request.content)["data"]["attributes"]
                pid = path.split("/")[-2]
                self.writes.append((pid, attrs["field_definition_id"], attrs["value"]))
                self.saved[(pid, attrs["field_definition_id"])] = attrs["value"]
                return httpx.Response(201, json={})
            if path.endswith("/field_definitions"):
                return httpx.Response(200, json={"data": [
                    {"id": "11", "attributes": {"name": "Date Joined"}},
                    {"id": "12", "attributes": {"name": "Date Ended"}}]})
            pid = path.split("/")[-2] if "/people/v2/people/" in path else ""
            only = request.url.params.get("where[field_definition_id]")
            return httpx.Response(200, json={"data": [
                {"attributes": {"value": value}, "relationships": {"field_definition": {"data": {"id": field}}}}
                for (who, field), value in self.saved.items()
                if (not pid or who == pid) and (not only or field == only)]})
        return make_client(handle)


@pytest.fixture(autouse=True)
def roster(monkeypatch):
    them = [person(1, "Ann Example", has_join_date=False), person(2, "Bob Sample", membership="Former Member"),
            person(3, "Cy Twin", has_join_date=False), person(4, "Cy Twin", has_join_date=False),
            person(5, "Zed Ordinary")]
    monkeypatch.setattr(people_dates, "read_people", lambda client, rules: them)


def fill(text, planning):
    return people_dates.fill(text, planning.client(), RULES, NOW)


def test_fills_blank_dates_in_the_fields_own_style():
    planning = Planning({("5", "11"): "03/14/2019"})
    said = fill("Joined: Ann Example 3/1/2020\nEnded: bob sample, May 1, 2024", planning)
    assert planning.writes == [("1", "11", "03/01/2020"), ("2", "12", "2024-05-01")]
    assert 'Ann Example: "Date Joined" set to Mar 1, 2020.' in said[0]
    assert 'Bob Sample: "Date Ended" set to May 1, 2024.' in said[1]


@pytest.mark.parametrize("line, why", [
    ("Joined: Zed Ordinary 3/1/2020", "no one by that name is missing"),
    ("Joined: Nobody Here 3/1/2020", "no one by that name is missing"),
    ("Joined: Cy Twin 3/1/2020", "more than one"),
    ("Joined: Ann Example 3/1/2030", "isn't a date that has happened"),
    ("Joined: Ann Example 13/45/2020", "isn't a date that has happened"),
    ("Joined Ann Example last spring", "couldn't follow"),
])
def test_anything_unsure_is_left_alone(line, why):
    planning = Planning()
    assert why in fill(line, planning)[0]
    assert planning.writes == []


def test_never_overwrites_a_date():
    planning = Planning({("1", "11"): "2001-01-01"})
    assert "already has a date" in fill("Joined: Ann Example 3/1/2020", planning)[0]
    assert planning.writes == []


def test_a_refusal_is_said():
    assert "Editor in People" in fill("Joined: Ann Example 3/1/2020", Planning(refuse=403))[0]


@pytest.mark.parametrize("line", [
    "Joined: &lt;!channel&gt; 3/1/2020", "Joined &lt;https://example.org|click&gt; soon",
    "Ended: Ann &lt;@U0PERSON00&gt; 3/1/2020"])
def test_typed_text_never_comes_back_as_a_mention_or_link(line):
    said = fill(line, Planning())[0]
    assert "<" not in said and ">" not in said


def test_the_write_takes_only_ids_and_a_date():
    with pytest.raises(PCOError):
        Planning().client().add_field_date("1/../2", "11", "2020-01-01")
    with pytest.raises(PCOError):
        Planning().client().add_field_date("1", "11", "hello")


class Slack:
    def __init__(self, *replies):
        self.replies, self.posts = list(replies), []

    def thread(self, channel, ts):
        return [{"ts": ts}, *self.replies]

    def post(self, channel, text, thread_ts=""):
        self.posts.append(text)
        return "1800000000.000100"


def reply(ts="2.0", by=("U0PERSON00",), **extra):
    return {"ts": ts, "user": "U0PERSON00", "text": "Joined: Ann Example 3/1/2020",
            "reactions": [{"name": "white_check_mark", "users": list(by)}] if by else [], **extra}


def run(state, slack, planning, config=ON, now=NOW):
    return people_dates.apply(state, now, RULES, config, slack, planning.client)


def test_acts_once_on_an_approved_reply(tmp_path):
    people_dates.remember(tmp_path, ON.channel, "1.0", NOW)
    slack, planning = Slack(reply()), Planning()
    assert run(tmp_path, slack, planning) == []
    assert run(tmp_path, slack, planning) == []
    assert len(planning.writes) == 1 and len(slack.posts) == 1


@pytest.mark.parametrize("message", [
    reply(by=()), reply(by=("U0BOT00000",)), reply(user="U0BOT00000"), reply(text="thanks all")])
def test_waits_for_a_persons_check_mark(tmp_path, message):
    people_dates.remember(tmp_path, ON.channel, "1.0", NOW)
    slack, planning = Slack(message), Planning()
    run(tmp_path, slack, planning)
    assert planning.writes == [] and slack.posts == []


def test_edited_replies_old_posts_and_the_off_switch_change_nothing(tmp_path):
    people_dates.remember(tmp_path, ON.channel, "1.0", NOW)
    slack, planning = Slack(reply(edited={"ts": "3.0"})), Planning()
    run(tmp_path, slack, planning)
    assert "was edited" in slack.posts[0] and planning.writes == []
    off = approvals.Config(enabled=True, channel=ON.channel, bot_user=ON.bot_user)
    run(tmp_path, Slack(reply(ts="4.0")), planning, config=off)
    run(tmp_path, Slack(reply(ts="5.0")), planning, now=NOW + timedelta(days=15))
    assert planning.writes == [] and not list((tmp_path / "people_dates").glob("*.json"))


def test_phoebe_posts_the_list_herself_only_when_dates_are_on(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    post = "*People records · Mon Jan 4*\n• Add \"Date Joined\": Ann Example"
    slack = Slack()
    monkeypatch.setattr(approvals, "load_config", lambda: approvals.Config())
    assert people_job.post_for_dates(post, slack=slack, now=NOW) is False and slack.posts == []
    monkeypatch.setattr(approvals, "load_config", lambda: ON)
    assert people_job.post_for_dates(post, slack=slack, now=NOW) is True
    assert people_dates.HOW in slack.posts[0]
    assert (tmp_path / "people_dates" / "1800000000_000100.json").exists()


def test_ordinary_sentences_are_read():
    assert people_dates.read_line("Ann Example joined March 14, 2019") == (True, "Ann Example", "March 14, 2019")
    assert people_dates.read_line("Bob Sample left us on 5/1/2024.") == (False, "Bob Sample", "5/1/2024")
    assert not people_dates.is_dates("Thanks, I'll look tomorrow")
