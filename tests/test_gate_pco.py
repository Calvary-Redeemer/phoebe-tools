"""The ✅ gate in Planning Center: song titles are proposed for quotes, and changed only after a ✅."""
import inspect
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import yaml

from servers.pco import approved, client as pco_client_module, server as pco_server
from servers.pco.client import PCOClient, PCOError
from servers.pco.readiness import plan_detail_changes, run_check, song_quote_changes
from shared import approvals
from shared.approvals import Config
from tests.test_pco import make_client
from tests.test_readiness import CONV, NOV_22, RAW, fake_pco, plan

BOT, PERSON = "U0PHOEBE01", "U0HUMAN001"
GATE = {"enabled": True, "channel": "C0CHANNEL1", "bot_user": BOT, "kinds": {"song_quotes": True}}
CONFIG = approvals.parse_config(GATE)
WED_9AM = datetime(2026, 11, 18, 16, 0, tzinfo=timezone.utc)
ITEM = "/services/v2/service_types/1/plans/10/items/"


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    return tmp_path


def with_ids(detail, plan_id="10", service_type="1"):
    """A plan as the server hands it to the check: the plan and its items carry their IDs."""
    detail["plan"].update(id=plan_id, service_type_id=service_type)
    for n, item in enumerate(detail["items"]):
        item["id"] = str(n)
    return detail


def change(item, old, **extra):
    return {"system": "pco", "service_type": "1", "plan": "10", "sunday": "2026-11-22", "field": "title",
            "item": item, "old": old, "new": f"\"{old}\"", **extra}


# ---- the client's one write ----

def test_the_one_write_sends_the_title_and_nothing_else():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": {}})

    make_client(handler).set_item_title("1", "10", "333", "\"In Christ Alone\"")
    (request,) = seen
    assert (request.method, request.url.path) == ("PATCH", "/services/v2/service_types/1/plans/10/items/333")
    assert json.loads(request.content) == {
        "data": {"type": "Item", "id": "333", "attributes": {"title": "\"In Christ Alone\""}}}


@pytest.mark.parametrize("args, complaint", [
    (("1", "10", "333/../../people/9", "x"), "numbers only"),
    (("1", "", "333", "x"), "numbers only"),
    (("abc", "10", "333", "x"), "numbers only"),
    (("1", "10", "333", ""), "empty, too long"),
    (("1", "10", "333", "a\nb"), "more than one line"),
    (("1", "10", "333", "x" * 201), "too long"),
    (("1", "10", "333", None), "empty, too long"),
])
def test_the_write_refuses_anything_but_one_item_and_one_line_of_title(args, complaint):
    seen = []
    with pytest.raises(PCOError, match=complaint):
        make_client(lambda r: seen.append(r) or httpx.Response(200, json={})).set_item_title(*args)
    assert seen == []


@pytest.mark.parametrize("status, complaint", [(403, "refused the change"), (401, "refused the change"),
                                               (422, "HTTP 422"), (500, "HTTP 500")])
def test_a_refused_write_reads_plainly_and_is_not_retried(status, complaint):
    seen = []
    with pytest.raises(PCOError, match=complaint):
        make_client(lambda r: seen.append(r) or httpx.Response(status, json={})).set_item_title("1", "10", "333", "\"x\"")
    assert len(seen) == 1


def test_no_other_write_can_leave_the_client():
    source = inspect.getsource(pco_client_module)
    assert source.count("self._http.patch(") == 1                       # set_item_title, and only there
    assert source.count("self._http.post(") == 1                        # add_field_date, and only there
    for call in ("self._http.put(", "self._http.delete(", "self._http.request(", "self._http.send("):
        assert call not in source
    public = sorted(n for n in vars(PCOClient) if not n.startswith("_"))
    assert public == ["add_field_date", "close", "from_env", "get", "get_all", "set_item_title"]


# ---- the check proposes it ----

def test_only_songs_that_simply_lack_quotes_are_proposed():
    songs = ("In Christ Alone", '"Doxology"', "“Be Thou My Vision”", 'A Christmas Hymn (To The Tune Of "Come Thou Fount")',
             '"A Christmas Hymn" (To The Tune Of "Come Thou Fount")', "Who Is He In Yonder Stall (Wondrous Story)")
    detail = with_ids(plan(songs=songs))
    assert song_quote_changes(NOV_22, detail, CONV) == [
        change("1", "In Christ Alone"), change("6", "Who Is He In Yonder Stall (Wondrous Story)")]
    # a title with a quote mark somewhere is a judgement call: reported, never proposed
    report = run_check(date(2026, 11, 18), 1, {NOV_22: detail}, CONV, None, "x")["report"]
    assert "*One fix:* 3 song titles aren't in quotes: In Christ Alone · A Christmas Hymn (To The Tune Of " \
           "\"Come Thou Fount\") · Who Is He In Yonder Stall (Wondrous Story)." in report.splitlines()


def test_without_planning_center_ids_nothing_is_proposed():
    assert song_quote_changes(NOV_22, plan(songs=("In Christ Alone",)), CONV) == []
    assert "proposal" not in run_check(date(2026, 11, 18), 1, {NOV_22: plan(songs=("In Christ Alone",))}, CONV, None, "x")


def test_the_post_ends_the_fixes_with_the_line_to_approve():
    detail = with_ids(plan(songs=("In Christ Alone", "Doxology", '"Be Thou My Vision"')))
    asked = []
    result = run_check(date(2026, 11, 18), 2, {NOV_22: detail}, CONV, None, "x",
                       lambda kind, about, changes: asked.append((kind, about, changes)) or "P-7K2D")
    assert asked == [("song_quotes", "Planning Center plan for 2026-11-22", [change("1", "In Christ Alone"), change("2", "Doxology")])]
    lines = result["report"].splitlines()
    assert lines[6:9] == ["*One fix:* 2 song titles aren't in quotes: In Christ Alone · Doxology.",
                          "✅ this post and I'll add the quotes. (P-7K2D)", "*Coming up*"]
    assert result["proposal"]["code"] == "P-7K2D" and result["ready"] is False
    # no code (asked in chat, or the gate is off): the same report without the line
    plain = run_check(date(2026, 11, 18), 2, {NOV_22: detail}, CONV, None, "x")
    assert plain["report"].splitlines() == lines[:7] + lines[8:] and plain["proposal"]["code"] is None


def test_when_only_some_can_be_quoted_the_line_names_them():
    detail = with_ids(plan(songs=("In Christ Alone", 'Joy "To The" World')))
    report = run_check(date(2026, 11, 18), 1, {NOV_22: detail}, CONV, None, "x", lambda *a: "P-7K2D")["report"]
    assert "✅ this post and I'll add the quotes to: In Christ Alone. (P-7K2D)" in report.splitlines()


# ---- the scheduled job proposes; a question in chat does not ----

@pytest.fixture
def job(monkeypatch, state):
    def wire(songs, gate=GATE, now=WED_9AM):
        conventions = state / "conventions.yaml"
        conventions.write_text(yaml.safe_dump({**RAW, **({"approvals": gate} if gate else {})}))
        monkeypatch.setenv("PCO_CONVENTIONS_FILE", str(conventions))
        handler = fake_pco({"10": ("2026-11-22T17:00:00Z", plan(songs=songs))})
        monkeypatch.setattr(pco_server, "_client", make_client(handler))
        monkeypatch.setattr(pco_server, "_now", lambda: now)
        return handler
    return wire


def test_the_scheduled_check_saves_a_proposal_naming_the_real_items(job):
    handler = job(("In Christ Alone", '"Doxology"'))
    result = pco_server.sunday_readiness_for_job(1)
    code = result["proposal"]["code"]
    [waiting] = approvals.waiting(WED_9AM)
    assert waiting["code"] == code and waiting["made_by"] == "job-a"
    assert waiting["changes"] == [change("1", "In Christ Alone")]          # service type 1, plan 10, item 1
    assert f"✅ this post and I'll add the quotes. ({code})" in result["report"].splitlines()
    assert {r.method for r in handler.seen} == {"GET"}                     # proposing changes nothing
    # Friday's run finds the same song: the same code, one proposal
    job(("In Christ Alone", '"Doxology"'), now=WED_9AM + timedelta(days=2))
    assert pco_server.sunday_readiness_for_job(1)["proposal"]["code"] == code
    assert len(approvals.waiting(WED_9AM + timedelta(days=2))) == 1


def test_asked_in_chat_or_with_the_gate_off_nothing_is_proposed(job, state):
    job(("In Christ Alone",))
    chat = pco_server.check_sunday_readiness(1)
    assert chat["proposal"]["code"] is None and "✅ this post" not in chat["report"]
    for gate in (None, {**GATE, "enabled": False}, {**GATE, "kinds": {"song_quotes": False}}):
        job(("In Christ Alone",), gate=gate)
        assert pco_server.sunday_readiness_for_job(1)["proposal"]["code"] is None
    assert not (state / "approvals").exists()


# ---- after the ✅ ----

class FakePlan:
    """One plan's items in Planning Center: reads, and the one write."""

    def __init__(self, items, sort_date="2026-11-22T17:00:00Z", patch_status=200, also_moves=None, fail_reads=False):
        self.items = {k: {"item_type": "song", "length": 240, "updated_at": "2026-11-17T00:00:00Z", **v}
                      for k, v in items.items()}
        self.sort_date, self.patch_status, self.also_moves, self.fail_reads = sort_date, patch_status, also_moves, fail_reads
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        path = request.url.path
        if self.fail_reads:
            return httpx.Response(503, json={})
        if path == "/services/v2/service_types/1/plans/10":
            return httpx.Response(200, json={"data": {"id": "10", "attributes": {"sort_date": self.sort_date}}})
        item = path.removeprefix(ITEM)
        if item not in self.items:
            return httpx.Response(404, json={})
        if request.method == "PATCH":
            if self.patch_status != 200:
                return httpx.Response(self.patch_status, json={})
            sent = json.loads(request.content)["data"]["attributes"]
            self.items[item] = {**self.items[item], **sent, "updated_at": "2026-11-18T16:05:00Z", **(self.also_moves or {})}
        return httpx.Response(200, json={"data": {"id": item, "attributes": self.items[item]}})

    @property
    def writes(self):
        return [r for r in self.requests if r.method != "GET"]


def proposed(changes, now=WED_9AM):
    return approvals.propose("song_quotes", "Planning Center plan for 2026-11-22", changes, "job-a", now, CONFIG)


def approve(code, now=WED_9AM):
    [waiting] = [p for p in approvals.waiting(now) if p["code"] == code]
    approvals.approve(waiting, PERSON, "1700000000.000100", now)


def run_step(fake, now=WED_9AM + timedelta(minutes=5), config=CONFIG):
    return approved.apply_approved(lambda: make_client(fake), lambda: CONV, now, config)


TWO = [change("1", "In Christ Alone"), change("2", "Doxology")]


def test_approved_song_titles_get_their_quotes_and_are_read_back(state):
    code = proposed(TWO)
    approve(code)
    fake = FakePlan({"1": {"title": "In Christ Alone"}, "2": {"title": "Doxology"}})
    assert run_step(fake) == [f"*Done* ({code}, ✅ from <@{PERSON}>): added quotes to 2 song titles in the "
                              "Sun Nov 22 plan: \"In Christ Alone\" · \"Doxology\"."]
    assert [(w.method, w.url.path) for w in fake.writes] == [("PATCH", ITEM + "1"), ("PATCH", ITEM + "2")]
    assert [json.loads(w.content)["data"]["attributes"] for w in fake.writes] == [
        {"title": "\"In Christ Alone\""}, {"title": "\"Doxology\""}]
    assert fake.items["1"]["title"] == "\"In Christ Alone\"" and fake.items["1"]["length"] == 240
    assert [(e["code"], e["by"], e["item"], e["new"]) for e in approvals.read_ledger()] == [
        (code, PERSON, "1", "\"In Christ Alone\""), (code, PERSON, "2", "\"Doxology\"")]
    assert (state / "approvals" / "done" / f"{code}.json").exists() and not approvals.anything_pending()
    assert run_step(fake) == [] and len(fake.writes) == 2               # applied once


def test_without_a_check_mark_nothing_is_sent():
    proposed(TWO)
    fake = FakePlan({"1": {"title": "In Christ Alone"}, "2": {"title": "Doxology"}})
    assert run_step(fake) == [] and fake.requests == []


@pytest.mark.parametrize("config", [Config(), approvals.parse_config({**GATE, "kinds": {"song_quotes": False}})])
def test_turned_off_after_approval_nothing_is_sent(config):
    approve(proposed(TWO))
    fake = FakePlan({"1": {"title": "In Christ Alone"}, "2": {"title": "Doxology"}})
    assert run_step(fake, config=config) == [] and fake.requests == []


def test_an_approval_that_has_expired_is_never_applied():
    approve(proposed(TWO))
    fake = FakePlan({"1": {"title": "In Christ Alone"}, "2": {"title": "Doxology"}})
    assert run_step(fake, now=WED_9AM + timedelta(hours=73)) == [] and fake.requests == []


def test_a_title_changed_since_is_left_alone_and_the_rest_are_done():
    code = proposed(TWO)
    approve(code)
    fake = FakePlan({"1": {"title": "In Christ Alone (Verses 1-3)"}, "2": {"title": "Doxology"}})
    [line] = run_step(fake)
    assert line == (f"*Done* ({code}, ✅ from <@{PERSON}>): added quotes to a song title in the Sun Nov 22 plan: "
                    "\"Doxology\". Not done: In Christ Alone was changed by someone after I proposed this, so I left it.")
    assert [w.url.path for w in fake.writes] == [ITEM + "2"]


def test_what_is_never_written():
    for items, said in (
        ({"1": {"title": "\"In Christ Alone\""}, "2": {"title": "\"Doxology\""}}, "*Done*"),      # already in place
        ({"1": {"title": "In Christ Alone", "item_type": "item"}, "2": {"title": "Doxology", "item_type": "header"}},
         "isn't the kind of item it was"),
        ({}, "is no longer in the plan"),
    ):
        code = proposed(TWO)
        approve(code)
        fake = FakePlan(items)
        [line] = run_step(fake)
        assert said in line and fake.writes == [], line


def test_a_plan_whose_sunday_has_passed_is_left_alone():
    code = proposed(TWO)
    approve(code)
    fake = FakePlan({"1": {"title": "In Christ Alone"}, "2": {"title": "Doxology"}}, sort_date="2026-11-15T17:00:00Z")
    assert run_step(fake) == [f"*Not done* ({code}): That plan's Sunday has passed, so I left it."]
    assert fake.writes == []


@pytest.mark.parametrize("changes", [
    [change("1", "In Christ Alone", new="\"In Christ Alone\" (All Verses)")],        # more than quotes
    [change("1", "In Christ Alone", new="Something Else")],
    [change("1", "Joy \"To\" The World")],                                           # the old title already has quotes
    [change("1", "In Christ Alone", field="description")],
    [change("1", "In Christ Alone"), change("2", "Doxology", plan="11")],            # two plans
    [change("1/../../../people/v2/people/9", "In Christ Alone")],
])
def test_an_approved_file_that_is_not_this_kind_of_change_is_refused(changes):
    code = proposed(changes)
    approve(code)
    fake = FakePlan({"1": {"title": "In Christ Alone"}, "2": {"title": "Doxology"}})
    [line] = run_step(fake)
    assert line.startswith(f"*Not done* ({code}):") and fake.requests == []


def test_a_refused_write_is_said_and_the_proposal_is_closed_out():
    code = proposed(TWO[:1])
    approve(code)
    fake = FakePlan({"1": {"title": "In Christ Alone"}}, patch_status=403)
    [line] = run_step(fake)
    assert line.startswith(f"*Not done* ({code}): In Christ Alone: Planning Center refused the change (403)")
    assert approvals.read_ledger() == [] and not approvals.anything_pending()


def test_when_planning_center_cannot_be_read_the_approval_waits_for_the_next_run():
    approve(proposed(TWO))
    fake = FakePlan({"1": {"title": "In Christ Alone"}, "2": {"title": "Doxology"}}, fail_reads=True)
    with pytest.raises(PCOError):
        run_step(fake)
    assert fake.writes == [] and approvals.anything_pending()
    fake.fail_reads = False
    assert run_step(fake)[0].startswith("*Done*")


def test_anything_else_that_moved_on_the_item_is_named():
    code = proposed(TWO[:1])
    approve(code)
    fake = FakePlan({"1": {"title": "In Christ Alone"}}, also_moves={"length": 0})
    [line] = run_step(fake)
    assert "*Done*" in line and "something else on the item is different after the change (length)" in line


# ---- blank sermon and reading items ----

def blank_plan(title='Genesis 2.1-3; Exodus 20.8-11 | "The Rest of God"', preachers=("Matt Example",), items=None):
    items = items or (("7", "Scripture Reading", "item"), ("8", "Sermon", "item"), ("9", "Sermon", "header"))
    return {"plan": {"id": "55", "service_type_id": "77", "title": title},
            "items": [{"id": i, "title": t, "item_type": k} for i, t, k in items],
            "team": [{"position": "Preacher", "name": n, "status": "confirmed"} for n in preachers]}


@pytest.mark.parametrize("title, passage, heading", [
    ('Genesis 2.1-3; Exodus 20.8-11 | "The Rest of God"', "Genesis 2:1-3; Exodus 20:8-11", "The Rest of God"),
    ('Matthew 11.28-30: "Restless Till We Rest"', "Matthew 11:28-30", "Restless Till We Rest"),
    ('Advent Week 1: Isaiah 9.1-7 "Rejoicing"', "Isaiah 9:1-7", "Rejoicing"),
    ("Luke 2:8-20 | Good News", "Luke 2:8-20", "Good News")])
def test_blank_items_are_filled_from_the_plan_title(title, passage, heading):
    changes = plan_detail_changes(NOV_22, blank_plan(title), CONV, None)
    assert [(c["item"], c["new"]) for c in changes] == [
        ("7", f"Scripture Reading: {passage}"), ("8", f"Sermon: {passage} | {heading} | Matt Example")]


def test_nothing_is_guessed():
    assert plan_detail_changes(NOV_22, blank_plan("One Off"), CONV, None) == []
    assert plan_detail_changes(NOV_22, blank_plan(""), CONV, None) == []
    other = {"passage": "John 1:1-5", "preachers": []}
    assert plan_detail_changes(NOV_22, blank_plan(), CONV, other) == []
    for preachers in ((), ("A One", "B Two")):                      # no preacher to name: the reading only
        assert [c["item"] for c in plan_detail_changes(NOV_22, blank_plan(preachers=preachers), CONV, None)] == ["7"]
    filled = (("7", "Scripture Reading: John 1", "item"), ("8", "Sermon: John 1 | T | P", "item"))
    assert plan_detail_changes(NOV_22, blank_plan(items=filled), CONV, None) == []


def test_a_fill_in_that_is_not_one_is_refused():
    changes = plan_detail_changes(NOV_22, blank_plan(), CONV, None)
    approved._checked({"kind": "plan_details", "changes": changes})
    for bad in ({"old": "Welcome"}, {"new": "Anything else"}, {"new": "Sermon: a\nb"}):
        with pytest.raises(approved.Refused):
            approved._checked({"kind": "plan_details", "changes": [{**changes[1], **bad}]})
