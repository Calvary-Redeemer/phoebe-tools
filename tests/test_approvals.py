"""The ✅ gate's store: proposing, finding a person's ✅, approving, expiring, and the settings."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from shared import approvals
from shared.approvals import ApprovalError, Config, parse_config

NOW = datetime(2027, 1, 6, 16, 0, tzinfo=timezone.utc)
BOT, PERSON, OTHER = "U0PHOEBE01", "U0HUMAN001", "U0HUMAN002"
CONFIG = Config(enabled=True, channel="C0CHANNEL1", bot_user=BOT, bot_id="B0PHOEBE01",
                kinds={"song_quotes": True, "listing_add_passage": True})
SONGS = [{"system": "pco", "service_type": "111", "plan": "222", "item": "333", "field": "title",
          "old": "In Christ Alone", "new": "\"In Christ Alone\""}]


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    return tmp_path


def at(**later):
    """A Slack message time this long after NOW."""
    return f"{(NOW + timedelta(**later)).timestamp():.6f}"


POSTED = at(seconds=20)


def post(text, *, user=BOT, ts=POSTED, reactions=None, **extra):
    message = {"type": "message", "user": user, "ts": ts, "text": text, **extra}
    if reactions:
        message["reactions"] = reactions
    return message


def check_mark(*users, count=None):
    return {"name": "white_check_mark", "users": list(users), "count": len(users) if count is None else count}


def propose(changes=SONGS, about="Sun Jan 10 plan", now=NOW, config=CONFIG, kind="song_quotes"):
    return approvals.propose(kind, about, changes, "job-a-wed", now, config)


# ---- proposing ----

def test_a_proposal_is_saved_with_a_code_and_exactly_the_changes_given(state):
    code = propose()
    assert approvals._CODE.match(code)
    saved = json.loads((state / "approvals" / "open" / f"{code}.json").read_text())
    assert saved["changes"] == SONGS and saved["kind"] == "song_quotes" and saved["system"] == "pco"
    assert saved["expires"] == (NOW + timedelta(hours=72)).isoformat(timespec="seconds")
    assert [p["code"] for p in approvals.waiting(NOW)] == [code] and approvals.anything_pending()


def test_nothing_is_proposed_while_the_gate_or_that_kind_is_off(state):
    assert propose(config=Config()) is None
    assert propose(config=Config(enabled=True, channel="C1", bot_user=BOT, kinds={"song_quotes": False})) is None
    assert propose(config=Config(enabled=False, kinds={"song_quotes": True})) is None
    assert not (state / "approvals").exists() and not approvals.anything_pending()


def test_asking_again_for_the_same_changes_keeps_the_code_and_renews_it():
    wednesday = propose()
    friday = propose(now=NOW + timedelta(days=2))
    assert friday == wednesday
    [only] = approvals.waiting(NOW + timedelta(days=4))            # would have expired Saturday without the renewal
    assert only["code"] == wednesday


def test_different_changes_about_the_same_thing_replace_the_older_proposal(state):
    first = propose()
    fewer = [{**SONGS[0], "item": "444", "old": "Doxology", "new": "\"Doxology\""}]
    second = propose(changes=fewer, now=NOW + timedelta(days=2))
    assert second != first
    assert [p["code"] for p in approvals.waiting(NOW + timedelta(days=2))] == [second]
    closed = json.loads((state / "approvals" / "closed" / f"{first}.json").read_text())
    assert closed["closed"]["why"] == "replaced"


@pytest.mark.parametrize("changes", [
    [],                                                                     # nothing to change
    [{**SONGS[0], "system": "sermonaudio"}],                                # the wrong system for this kind
    [{**SONGS[0], "new": "In Christ Alone"}],                               # no change at all
    [{**SONGS[0], "new": "  "}],
    [{"system": "pco", "old": "x"}],
    [SONGS[0]] * 26,
])
def test_a_malformed_proposal_is_refused(changes):
    with pytest.raises(ApprovalError):
        propose(changes=changes)
    with pytest.raises(ApprovalError):
        approvals.propose("delete_everything", "x", SONGS, "job", NOW, Config(enabled=True, kinds={"delete_everything": True}))


# ---- who approved ----

def test_a_check_mark_from_a_person_on_phoebes_post_approves():
    code = propose()
    messages = [post(f"To fix…\n✅ this post and I'll add the quotes. ({code})", reactions=[check_mark(PERSON)])]
    assert approvals.find_approvals(approvals.waiting(NOW), messages, CONFIG) == {
        code: {"by": PERSON, "message_ts": POSTED}}


def test_what_does_not_approve():
    code = propose()
    line = f"✅ this post and I'll add the quotes. ({code})"
    waiting = approvals.waiting(NOW)
    for messages in (
        [post(line)],                                                               # no reaction at all
        [post(line, reactions=[check_mark(BOT)])],                                  # Phoebe's own ✅
        [post(line, reactions=[{"name": "eyes", "users": [PERSON], "count": 1}])],  # some other reaction
        [post(line, user=PERSON, reactions=[check_mark(OTHER)])],                   # a person's message quoting the code
        [post(f"{code} without brackets", reactions=[check_mark(PERSON)])],
        [post("✅ this post and I'll add the quotes. (P-ZZZZ)", reactions=[check_mark(PERSON)])],   # another code
    ):
        assert approvals.find_approvals(waiting, messages, CONFIG) == {}


def test_phoebes_post_is_known_by_her_bot_id_too_and_the_code_may_sit_in_blocks():
    code = propose()
    by_bot_id = post("", user="U0SOMEAPP", bot_id="B0PHOEBE01", reactions=[check_mark(PERSON)],
                     blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": f"… ({code})"}}])
    assert list(approvals.find_approvals(approvals.waiting(NOW), [by_bot_id], CONFIG)) == [code]


def test_a_named_approver_list_narrows_who_counts():
    code = propose()
    narrow = Config(enabled=True, channel="C1", bot_user=BOT, approvers=(OTHER,), kinds={"song_quotes": True})
    message = post(f"({code})", reactions=[check_mark(PERSON)])
    assert approvals.find_approvals(approvals.waiting(NOW), [message], narrow) == {}
    message["reactions"] = [check_mark(PERSON, OTHER)]
    assert approvals.find_approvals(approvals.waiting(NOW), [message], narrow)[code]["by"] == OTHER


def test_a_shortened_reaction_list_is_read_in_full():
    code = propose()
    message = post(f"({code})", reactions=[check_mark(BOT, count=2)])               # Slack listed 1 of 2
    asked = []

    def full(ts):
        asked.append(ts)
        return [check_mark(BOT, PERSON)]

    assert approvals.find_approvals(approvals.waiting(NOW), [message], CONFIG, full)[code]["by"] == PERSON
    assert asked == [POSTED]
    assert approvals.find_approvals(approvals.waiting(NOW), [message], CONFIG) == {}     # without it: not approved


def test_only_the_checks_own_post_counts_not_a_later_repeat_of_its_code():
    code = propose()
    line = f"✅ this post and I'll add the quotes. ({code})"
    waiting = approvals.waiting(NOW)
    original = post(line)
    for repeat in (post(line, ts=at(minutes=1), reactions=[check_mark(PERSON)]),        # word for word
                   post(f"Lunch on Sunday? ({code})", ts=at(hours=3), reactions=[check_mark(PERSON)])):
        assert approvals.find_approvals(waiting, [repeat, original], CONFIG) == {}
    # with the check's post missing, a repeat long afterwards still doesn't stand in for it
    assert approvals.find_approvals(waiting, [post(line, ts=at(hours=3), reactions=[check_mark(PERSON)])], CONFIG) == {}


@pytest.mark.parametrize("ticked", ["wednesday", "friday"])
def test_after_a_renewal_a_check_mark_on_either_checks_post_approves(ticked):
    code = propose()
    assert propose(now=NOW + timedelta(days=2)) == code
    times = {"wednesday": POSTED, "friday": at(days=2, seconds=20)}
    messages = [post(f"({code})", ts=ts, reactions=[check_mark(PERSON)] if day == ticked else None)
                for day, ts in times.items()]
    messages.append(post(f"({code})", ts=at(days=2, minutes=5)))
    found = approvals.find_approvals(approvals.waiting(NOW + timedelta(days=2)), messages, CONFIG)
    assert found[code]["message_ts"] == times[ticked]


# ---- approving, applying, expiring ----

def test_approve_then_finish_moves_the_file_and_writes_the_ledger(state):
    code = propose()
    [waiting] = approvals.waiting(NOW)
    approvals.approve(waiting, PERSON, POSTED, NOW)
    assert approvals.waiting(NOW) == [] and approvals.anything_pending()
    assert approvals.approved_for("sermonaudio", NOW) == []
    [ready] = approvals.approved_for("pco", NOW)
    assert ready["approved"]["by"] == PERSON and ready["changes"] == SONGS
    approvals.finish(ready, {"applied": SONGS, "skipped": [], "problems": []}, NOW + timedelta(minutes=5))
    assert approvals.approved_for("pco", NOW) == [] and not approvals.anything_pending()
    assert (state / "approvals" / "done" / f"{code}.json").exists()
    [entry] = approvals.read_ledger()
    assert (entry["code"], entry["by"], entry["old"], entry["new"]) == (code, PERSON, "In Christ Alone", "\"In Christ Alone\"")


def test_a_proposal_expires_whether_or_not_it_was_approved(state):
    first = propose()
    second = propose(changes=[{**SONGS[0], "plan": "999"}], about="Sun Jan 17 plan")
    approvals.approve(approvals.waiting(NOW)[0], PERSON, "1.0", NOW)
    later = NOW + timedelta(hours=72)
    assert approvals.waiting(later) == [] and approvals.approved_for("pco", later) == []
    for code in (first, second):
        assert json.loads((state / "approvals" / "closed" / f"{code}.json").read_text())["closed"]["why"] == "expired"
    assert approvals.read_ledger() == []


def test_a_damaged_proposal_or_ledger_stops_everything(state):
    code = propose()
    (state / "approvals" / "open" / f"{code}.json").write_text("{not json")
    with pytest.raises(ApprovalError, match="couldn't be read"):
        approvals.waiting(NOW)
    (state / "approvals" / "open" / f"{code}.json").write_text(json.dumps({"code": "P-AAAA"}))
    with pytest.raises(ApprovalError, match="isn't a proposal"):
        approvals.waiting(NOW)
    (state / "approvals" / "ledger.json").write_text("[oops")
    with pytest.raises(ApprovalError, match="Nothing was changed"):
        approvals.read_ledger()


def test_without_a_state_folder_the_gate_says_so(monkeypatch):
    monkeypatch.delenv("PHOEBE_STATE_DIR")
    with pytest.raises(ApprovalError, match="PHOEBE_STATE_DIR"):
        propose()
    assert approvals.anything_pending() is False


# ---- settings ----

def test_settings_default_to_off_and_read_from_conventions(tmp_path, monkeypatch):
    assert parse_config(None) == Config() and parse_config({}) == Config()
    path = tmp_path / "conventions.yaml"
    path.write_text("service_type_name: X\napprovals:\n  enabled: true\n  channel: C0CHANNEL1\n  bot_user: U0PHOEBE01\n"
                    "  bot_id: B0PHOEBE01\n  approvers: channel\n  expires_hours: 48\n  kinds:\n    song_quotes: true\n")
    monkeypatch.setenv("PCO_CONVENTIONS_FILE", str(path))
    config = approvals.load_config()
    assert config.enabled and config.approvers is None and config.expires_hours == 48
    assert config.allows("song_quotes") and not config.allows("listing_add_passage")
    monkeypatch.delenv("PCO_CONVENTIONS_FILE")
    assert approvals.load_config() == Config()                                   # no file named: off
    (tmp_path / "plain.yaml").write_text("service_type_name: X\n")
    assert approvals.load_config(tmp_path / "plain.yaml") == Config()            # no approvals block: off


@pytest.mark.parametrize("raw, complaint", [
    ({"enabled": "yes"}, "true or false"),
    ({"enabled": True}, "channel and approvals.bot_user"),
    ({"enabled": True, "channel": "C1", "bot_user": "phoebe"}, "channel and approvals.bot_user"),
    ({"approvers": ["someone"]}, "Slack member IDs"),
    ({"approvers": []}, "Slack member IDs"),
    ({"enabled": True, "channel": "C1", "bot_user": BOT, "approvers": [BOT]}, "can never approve"),
    ({"expires_hours": 0}, "whole number"),
    ({"kinds": {"song_quotes": "on"}}, "true or false"),
    ({"kinds": {"wipe_people": True}}, "doesn't know how"),
    ("on", "mapping"),
])
def test_bad_settings_are_refused_in_plain_words(raw, complaint):
    with pytest.raises(ApprovalError, match=complaint):
        parse_config(raw)


# ---- step 2 in one call ----

class FakeReader:
    def __init__(self, messages, full=None):
        self.messages, self.full, self.asked = messages, full or {}, []

    def history(self, channel, oldest):
        self.asked.append(("history", channel, oldest))
        return self.messages

    def reactions(self, channel, ts):
        self.asked.append(("reactions", channel, ts))
        return self.full[ts]


def test_record_approvals_asks_slack_once_and_marks_what_a_person_approved():
    yes, no = propose(), propose(changes=[{**SONGS[0], "plan": "999"}], about="Sun Jan 17 plan")
    reader = FakeReader([post(f"({yes})", reactions=[check_mark(PERSON)]), post(f"({no})", ts=at(seconds=21))])
    assert approvals.record_approvals(reader, NOW + timedelta(minutes=5), CONFIG) == [yes]
    assert reader.asked == [("history", "C0CHANNEL1", NOW.timestamp() - 120)]
    assert [p["code"] for p in approvals.waiting(NOW)] == [no]
    assert [p["code"] for p in approvals.approved_for("pco", NOW)] == [yes]


def test_record_approvals_asks_nothing_when_off_or_when_nothing_is_waiting():
    reader = FakeReader([])
    assert approvals.record_approvals(reader, NOW, CONFIG) == []                 # nothing waiting
    propose()
    assert approvals.record_approvals(reader, NOW, Config()) == []               # the gate is off
    assert reader.asked == []
