"""The ✅ gate on SermonAudio: a title with no passage is proposed, and changed only after a ✅."""
import json
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from servers.pco import server as pco_server
from servers.sermonaudio import approved, server as sa_server
from shared import approvals, cache
from shared.approvals import Config
from tests.test_listing import CONV, MON_9AM, NOV_22, RAW, WEEK_BEFORE, codes, listing, run, the_plan
from tests.test_listing_fixes import SID, FakeSermonAudio, client_for, record
from tests.test_pco import make_client
from tests.test_readiness import fake_pco

BOT, PERSON = "U0PHOEBE01", "U0HUMAN001"
GATE = {"enabled": True, "channel": "C0CHANNEL1", "bot_user": BOT, "kinds": {"listing_add_passage": True}}
CONFIG = approvals.parse_config(GATE)
TITLE = "A Revelation of the Messiah's Comfort"
FULL = f"Isaiah 40:1-11 | {TITLE}"
# Dec 20, 2026 as it really was: the listing held the sermon title alone, with an empty Bible text.
ADVENT = dict(title=f"Advent Week 4 | Isaiah 40:1-11 | {TITLE}", sermon=f"Sermon: Isaiah 40:1-11 | {TITLE} | Matt Example")


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    return tmp_path


# ---- the check proposes it ----

def test_a_title_with_no_passage_is_reported_once_with_the_exact_change():
    result = run(the_plan(**ADVENT), listing(title=TITLE, bible=""))
    assert codes(result) == ["listing_no_passage"] and result["fixes"] == [] and result["matches"] is False
    assert result["proposal"] == {
        "kind": "listing_add_passage", "about": "SermonAudio listing for 2026-11-22", "code": None,
        "changes": [
            {"system": "sermonaudio", "sermon_id": "1122261914", "sunday": "2026-11-22", "field": "fullTitle",
             "old": TITLE, "new": FULL},
            {"system": "sermonaudio", "sermon_id": "1122261914", "sunday": "2026-11-22", "field": "bibleText",
             "old": "", "new": "Isaiah 40:1-11"}]}
    # with the gate off (no code) a person is asked, in the words of one finding
    assert result["report"].splitlines()[3:] == [
        f"*To do:* On SermonAudio, change the title to \"{FULL}\"."]


def test_with_a_code_the_post_ends_with_the_line_to_approve():
    asked = []

    def propose(kind, about, changes):
        asked.append((kind, about, len(changes)))
        return "P-9QX4"

    from servers.pco.listing import check_listing
    result = check_listing(NOV_22 + timedelta(days=1), NOV_22, the_plan(**ADVENT), None,
                           [listing(title=TITLE, bible=""), WEEK_BEFORE], CONV, propose)
    assert asked == [("listing_add_passage", "SermonAudio listing for 2026-11-22", 2)]
    assert result["report"] == "\n".join([
        "*SermonAudio · Sun Nov 22* (Monday check)",
        TITLE,
        "Matt Example · Foundations in Genesis · 51:40",
        f"✅ this post and I'll change the title to \"{FULL}\" and set the Bible text to \"Isaiah 40:1-11\". (P-9QX4)",
    ])


def test_a_bible_text_that_is_already_there_is_left_out_of_the_proposal():
    result = run(the_plan(**ADVENT), listing(title=TITLE, bible="Isaiah 40:1-11"))
    assert [c["field"] for c in result["proposal"]["changes"]] == ["fullTitle"]


def test_a_title_worded_differently_is_offered_with_both_wordings_shown():
    from servers.pco.listing import check_listing
    result = check_listing(NOV_22, NOV_22, the_plan(**ADVENT), None,
                           [listing(title="A Revelation of Comfort", bible=""), WEEK_BEFORE], CONV,
                           lambda *a: "P-9QX4")
    assert result["report"].splitlines()[3:] == [
        f"SermonAudio calls it \"A Revelation of Comfort\"; Planning Center calls it \"{TITLE}\". "
        "If SermonAudio is right, fix the plan title and sermon item instead.",
        f"✅ this post and I'll change the title to \"{FULL}\" and set the Bible text to \"Isaiah 40:1-11\". (P-9QX4)"]
    # with no code, the same is one line for a person
    manual = run(the_plan(**ADVENT), listing(title="A Revelation of Comfort", bible=""))
    assert codes(manual) == ["listing_no_passage"]
    assert f"change the title to \"{FULL}\". SermonAudio calls it" in manual["report"]


def test_an_empty_title_is_not_offered():
    result = run(the_plan(**ADVENT), listing(title="", bible=""))
    assert "proposal" not in result and codes(result)[0] == "listing_no_passage"


def test_nothing_is_proposed_when_planning_center_disagrees_with_itself():
    other = dict(ADVENT, sermon=f"Sermon: Isaiah 40:1-11 | A Revelation of Comfort | Matt Example")
    result = run(the_plan(**other), listing(title=TITLE, bible=""))
    assert "proposal" not in result and "Planning Center has two titles for it" in result["report"]


# ---- the scheduled job proposes; a question in chat does not ----

@pytest.fixture
def job(monkeypatch, state):
    def wire(gate=GATE):
        conventions = state / "conventions.yaml"
        conventions.write_text(yaml.safe_dump({**RAW, "preacher_aliases": {"Matt": "Matthew Example"},
                                               **({"approvals": gate} if gate else {})}))
        monkeypatch.setenv("PCO_CONVENTIONS_FILE", str(conventions))
        plans = {"10": ("2026-11-22T17:00:00Z", the_plan(**ADVENT))}
        monkeypatch.setattr(pco_server, "_client", make_client(fake_pco(plans)))
        monkeypatch.setattr(pco_server, "_now", lambda: MON_9AM)
        monkeypatch.setattr(sa_server, "_now", lambda: MON_9AM)
        cache.write_json("sermonaudio_latest.json", {"generated_at": (MON_9AM - timedelta(minutes=1)).isoformat(),
                                                     "sermons": [listing(title=TITLE, bible=""), WEEK_BEFORE]})
    return wire


def test_the_scheduled_check_saves_a_proposal_and_asks_for_a_check_mark(job, state):
    job()
    result = pco_server.sermon_listing_check_for_job()
    code = result["proposal"]["code"]
    [waiting] = approvals.waiting(MON_9AM)
    assert waiting["code"] == code and waiting["made_by"] == "job-d" and waiting["changes"] == result["proposal"]["changes"]
    assert result["report"].splitlines()[-1].endswith(f"({code})")
    # the last step of the job (the sermonaudio server) posts that same text and changes nothing
    final = sa_server.apply_listing_fixes()
    assert final["report"] == result["report"] and final["fixed"] == []
    # Monday's run after Sunday's: the same code, not a second proposal
    assert pco_server.sermon_listing_check_for_job()["proposal"]["code"] == code
    assert len(approvals.waiting(MON_9AM)) == 1


def test_asked_in_chat_or_with_the_gate_off_nothing_is_proposed(job, state):
    job()
    result = pco_server.check_sermon_listing()                       # the tool Phoebe has in conversation
    assert result["proposal"]["code"] is None and "To do:" in result["report"]
    job(gate={**GATE, "enabled": False})
    assert pco_server.sermon_listing_check_for_job()["proposal"]["code"] is None
    job(gate=None)
    assert pco_server.sermon_listing_check_for_job()["proposal"]["code"] is None
    job(gate={**GATE, "kinds": {"listing_add_passage": False}})
    assert pco_server.sermon_listing_check_for_job()["proposal"]["code"] is None
    assert not (state / "approvals").exists()


# ---- after the ✅ ----

def proposed(changes=None, now=MON_9AM):
    changes = changes or [
        {"system": "sermonaudio", "sermon_id": SID, "sunday": "2026-11-22", "field": "fullTitle", "old": TITLE, "new": FULL},
        {"system": "sermonaudio", "sermon_id": SID, "sunday": "2026-11-22", "field": "bibleText", "old": "",
         "new": "Isaiah 40:1-11"}]
    code = approvals.propose("listing_add_passage", "SermonAudio listing for 2026-11-22", changes, "job-d", now, CONFIG)
    return code


def approve(code, now=MON_9AM):
    [waiting] = [p for p in approvals.waiting(now) if p["code"] == code]
    approvals.approve(waiting, PERSON, "1700000000.000100", now)


def on_sermonaudio(**changes):
    return FakeSermonAudio(record(**{"fullTitle": TITLE, "displayTitle": None, "bibleText": "", **changes}))


def run_step(fake, now=MON_9AM + timedelta(minutes=5), config=CONFIG):
    return approved.apply_approved(lambda: client_for(fake), now, config)


def test_an_approved_proposal_is_applied_read_back_and_said(state):
    code = proposed()
    approve(code)
    fake = on_sermonaudio()
    assert run_step(fake) == [
        f"*Done* ({code}, ✅ from <@{PERSON}>): the SermonAudio title for Sun Nov 22 is now \"{FULL}\" "
        f"(it was \"{TITLE}\"), and the Bible text is \"Isaiah 40:1-11\"."]
    (put,) = fake.writes
    body = json.loads(put.content)
    assert body["fullTitle"] == FULL and body["bibleText"] == "Isaiah 40:1-11" and body["speakerName"] == "Matt Example"
    assert fake.record["fullTitle"] == FULL
    done = json.loads((state / "approvals" / "done" / f"{code}.json").read_text())
    assert [c["field"] for c in done["done"]["applied"]] == ["fullTitle", "bibleText"]
    assert [(e["code"], e["by"], e["field"]) for e in approvals.read_ledger()] == [
        (code, PERSON, "fullTitle"), (code, PERSON, "bibleText")]
    assert not approvals.anything_pending()
    assert run_step(fake) == [] and len(fake.writes) == 1               # applied once


def test_without_a_check_mark_nothing_is_sent():
    proposed()                                                          # waiting, never approved
    fake = on_sermonaudio()
    assert run_step(fake) == [] and fake.requests == []


@pytest.mark.parametrize("config", [
    Config(),                                                                       # the gate turned off
    approvals.parse_config({**GATE, "kinds": {"listing_add_passage": False}}),      # this kind turned off
])
def test_turned_off_after_approval_nothing_is_sent(config):
    approve(proposed())
    fake = on_sermonaudio()
    assert run_step(fake, config=config) == [] and fake.requests == []
    assert approvals.anything_pending()                                 # it waits, and expires on its own


def test_an_approval_that_has_expired_is_never_applied():
    approve(proposed())
    fake = on_sermonaudio()
    assert run_step(fake, now=MON_9AM + timedelta(hours=73)) == [] and fake.requests == []


def test_a_title_someone_changed_in_the_meantime_is_left_alone(state):
    code = proposed()
    approve(code)
    fake = on_sermonaudio(fullTitle="Isaiah 40 | A Revelation of the Messiah's Comfort", bibleText="Isaiah 40")
    [line] = run_step(fake)
    assert line.startswith(f"*Not done* ({code}): The title changed on SermonAudio after the check ran")
    assert fake.writes == [] and approvals.read_ledger() == []
    assert (state / "approvals" / "done" / f"{code}.json").exists()      # closed out: it won't be tried again


@pytest.mark.parametrize("changes", [
    [{"system": "sermonaudio", "sermon_id": SID, "sunday": "2026-11-22", "field": "fullTitle", "old": TITLE,
      "new": "Something Else Entirely"}],                                           # not passage | title
    [{"system": "sermonaudio", "sermon_id": SID, "sunday": "2026-11-22", "field": "fullTitle", "old": TITLE,
      "new": "A Different Title | No Passage"}],
    [{"system": "sermonaudio", "sermon_id": SID, "sunday": "2026-11-22", "field": "speakerName", "old": "Matt Example",
      "new": "Someone Else"}],                                                      # not this kind's field
    [{"system": "sermonaudio", "sermon_id": SID, "sunday": "2026-11-22", "field": "fullTitle", "old": TITLE, "new": FULL},
     {"system": "sermonaudio", "sermon_id": "9999", "sunday": "2026-11-22", "field": "bibleText", "old": "",
      "new": "Isaiah 40:1-11"}],                                                    # two listings
    [{"system": "sermonaudio", "sermon_id": SID, "sunday": "2026-11-22", "field": "fullTitle", "old": TITLE, "new": FULL},
     {"system": "sermonaudio", "sermon_id": SID, "sunday": "2026-11-22", "field": "bibleText", "old": "Psalm 23",
      "new": "Isaiah 40:1-11"}],                                                    # overwriting a Bible text
])
def test_an_approved_file_that_is_not_this_kind_of_change_is_refused(changes):
    code = proposed(changes)
    approve(code)
    fake = on_sermonaudio()
    [line] = run_step(fake)
    assert line.startswith(f"*Not done* ({code}):") and fake.writes == []


def test_a_change_already_in_place_is_recorded_without_writing_again():
    code = proposed()
    approve(code)
    fake = FakeSermonAudio(record(fullTitle=FULL, bibleText="Isaiah 40:1-11"))        # an earlier run was cut short
    [line] = run_step(fake)
    assert line.startswith(f"*Done* ({code}") and fake.writes == []
    assert len(approvals.read_ledger()) == 2


def test_once_per_field_still_holds_for_an_approved_change(state):
    # Phoebe already changed this listing's title once (Job D's own fix); a person changed it back.
    (state / "sermonaudio-fixes").mkdir()
    (state / "sermonaudio-fixes" / "ledger.json").write_text(json.dumps(
        [{"sermon_id": SID, "field": "fullTitle", "from": "x", "to": "y", "at": "2026-11-22T23:00:00+00:00"}]))
    code = proposed()
    approve(code)
    fake = on_sermonaudio()
    [line] = run_step(fake)
    assert "after I changed it once" in line
    assert [json.loads(w.content)["fullTitle"] for w in fake.writes] == [TITLE]      # only the Bible text went
    assert json.loads(fake.writes[0].content)["bibleText"] == "Isaiah 40:1-11"
