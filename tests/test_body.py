from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from servers.gmail import cfc
from servers.pco import body_facts
from servers.workspace import body_doc
from shared import body_text as text

ZONE = ZoneInfo("America/Denver")
TODAY = date(2027, 1, 4)          # a Monday before a first-week Tuesday
SERMON = {"passage": "Genesis 4", "title": "Cain", "preacher": "Pat"}


def ev(name, day="2027-01-10", time="17:00", **extra):
    return {"name": name, "date": day, "time": time, **extra}


def test_the_same_event_in_both_calendars_appears_once():
    merged = text.merge([ev("Monthly Prayer"), ev("Men's Breakfast", time="08:00")],
                        [ev("Monthly Prayer Meeting", time="17:30", public=True),
                         ev("Mens Breakfast", time=None, public=True)])
    assert [e["name"] for e in merged] == ["Men's Breakfast", "Monthly Prayer"]


def test_different_times_or_days_are_different_events():
    merged = text.merge([ev("Prayer", time="09:00")], [ev("Prayer", time="18:00", public=True),
                                                       ev("Prayer", day="2027-01-17", public=True)])
    assert len(merged) == 3


def test_a_hidden_planning_center_event_is_flagged():
    lines = text.listing(text.merge([], [ev("Room hold", public=False)]))
    assert "check before sending" in lines[0]


def test_repeats_share_a_line_and_text_is_escaped():
    events = text.merge([ev("RISE <b>"), ev("RISE <b>", day="2027-01-17")], [])
    assert text.listing(events) == ["RISE <b>: Sun Jan 10, 5 PM (also Sun Jan 17)"]
    html = text.doc_html(TODAY, events, SERMON, cfc_week=True, finance_week=False,
                         cfc={"subject": "<i>News", "excerpt": "line <script>"})
    assert "<script>" not in html and "<i>News" not in html and "Pat preaching" in html


def test_pco_calendar_pages_stop_at_the_horizon():
    def row(day, event="1"):
        return {"attributes": {"starts_at": f"{day}T00:00:00Z", "all_day_event": False},
                "relationships": {"event": {"data": {"id": event}}}}

    def get(url, params):
        assert url == body_facts.INSTANCES
        return {"data": [row("2027-01-11"), row("2027-01-12", "2"), row("2027-06-01")],
                "included": [{"type": "Event", "id": "1", "attributes": {"name": "Prayer",
                              "visible_in_church_center": True}},
                             {"type": "Event", "id": "2", "attributes": {"name": "No", "approval_status": "R"}}],
                "links": {"next": "more"}}

    found = body_facts.calendar_events(get, TODAY, ZONE)
    assert found == [{"name": "Prayer", "date": "2027-01-10", "time": "17:00", "public": True}]
    assert body_facts.next_sunday(TODAY) == date(2027, 1, 10)


class FakeDrive:
    def __init__(self):
        self.docs, self.shared = [], []

    def find(self, **props):
        if props.get("role") == "body_folder":
            return [{"id": "F"}]
        return [d for d in self.docs if all(d["appProperties"].get(k) == v for k, v in props.items())]

    def ensure_shared(self, folder, address):
        self.shared.append(address)

    def create_doc(self, name, folder, html, props):
        self.docs.append({"webViewLink": "https://docs/x", "appProperties": props})
        return self.docs[-1]


def test_one_doc_a_week_and_reminders():
    drive = FakeDrive()
    post = body_doc.make(drive, TODAY, [ev("Secret Party", check=False)], {"sermon": SERMON}, None, [],
                         "info@redeemercolorado.com")
    assert "Open the draft" in post and "financial update" in post and "Secret Party" not in post
    again = body_doc.make(drive, date(2027, 1, 9), [], {"sermon": SERMON}, None, [], "info@redeemercolorado.com")
    assert "already made" in again and len(drive.docs) == 1


def test_sharing_outside_the_church_is_refused():
    with pytest.raises(RuntimeError):
        body_doc.make(FakeDrive(), TODAY, [], {"sermon": SERMON}, None, [], "x@example.com")


def test_cfc_sender_must_be_an_address_or_domain():
    with pytest.raises(ValueError):
        cfc.latest(None, "x OR from:me")


def message(labels=(), **headers):
    return {"labelIds": list(labels), "payload": {"headers": [
        {"name": k.replace("_", "-"), "value": v} for k, v in headers.items()]}}


PASS = "mx.google.com; dkim=pass; dmarc=pass (p=NONE) header.from=cfc.example"
FAIL = "mx.google.com; dmarc=fail header.from=cfc.example"


@pytest.mark.parametrize("raw,ok", [
    (message(From="CFC <news@cfc.example>", Authentication_Results=PASS), True),
    (message(From="news@cfc.example", Authentication_Results=FAIL), False),
    (message(From="news@cfc.example"), False),
    (message(["SPAM"], From="news@cfc.example", Authentication_Results=PASS), False),
    (message(From="x@evil.example", Reply_To="news@cfc.example", Authentication_Results=PASS), False),
    (message(From="news@notcfc.example", Authentication_Results=PASS), False),
    (message(From="news@cfc.example, x@evil.example", Authentication_Results=PASS), False),
    # the pass belongs to someone else's domain
    (message(From="news@cfc.example",
             Authentication_Results="mx.google.com; dmarc=pass header.from=evil.example"), False),
    # "dmarc=pass" hidden in a comment or quoted text
    (message(From="news@cfc.example", Authentication_Results=
             "mx.google.com; spf=pass (x; dmarc=pass header.from=cfc.example); dmarc=fail header.from=cfc.example"), False),
    (message(From="news@cfc.example", Authentication_Results=
             'mx.google.com; spf=pass smtp.mailfrom="a; dmarc=pass header.from=cfc.example"@evil.example'), False),
    # a forged group From with forged original headers
    (message(From="info@redeemercolorado.com", X_Original_From="news@cfc.example",
             X_Original_Authentication_Results=PASS,
             Authentication_Results="mx.google.com; dmarc=fail header.from=redeemercolorado.com"), False),
])
def test_only_a_verified_cfc_email_is_used(raw, ok):
    assert cfc.genuine(raw, "cfc.example") is ok


RELAYED = "mx.google.com; arc=pass (i=1 dmarc=pass fromdomain=cfc.example); dmarc=fail header.from=cfc.example"
FIRST = "i=1; " + PASS


def relayed(*, seals=("i=1; cv=none; d=google.com", "i=2; cv=pass; d=google.com"), results=(FIRST,), top=RELAYED):
    raw = message(From="news@cfc.example", Authentication_Results=top)
    raw["payload"]["headers"] += [{"name": "ARC-Seal", "value": v} for v in seals]
    raw["payload"]["headers"] += [{"name": "ARC-Authentication-Results", "value": v} for v in results]
    return raw


@pytest.mark.parametrize("raw,ok", [
    (relayed(), True),
    # someone else sealed the chain, so its record is only their word
    (relayed(seals=("i=1; cv=none; d=evil.example", "i=2; cv=pass; d=google.com")), False),
    (relayed(seals=()), False),
    (relayed(seals=("i=1; cv=none; d=evil.example; D=google.com", "i=2; cv=pass; d=google.com")), False),
    (relayed(seals=("i=1; cv=none; d = evil.example; D=google.com", "i=2; cv=pass; d=google.com")), False),
    (relayed(seals=("i=1; cv=none; d=evil.example; d=google.com", "i=2; cv=pass; d=google.com")), False),
    (relayed(top='mx.google.com; spf=pass smtp.mailfrom="a; arc=pass"@evil.example'), False),
    (relayed(top="mx.google.com; spf=pass (a (b); arc=pass); dmarc=fail header.from=cfc.example"), False),
    (relayed(top="mx.google.com; arc=fail; arc=pass"), False),
    (relayed(seals=("i=2; cv=pass; d=google.com",)), False),
    (relayed(top="mx.google.com; arc=fail; dmarc=fail header.from=cfc.example"), False),
    (relayed(top="mx.google.com; spf=pass (arc=pass); dmarc=fail header.from=cfc.example"), False),
    (relayed(results=("i=1; " + FAIL,)), False),
    (relayed(results=("i=2; " + PASS, "i=1; " + FAIL)), False),
    (relayed(results=(FIRST, FIRST)), False),
])
def test_cfc_mail_relayed_by_the_group_is_checked_at_its_first_arrival(raw, ok):
    assert cfc.genuine(raw, "news@cfc.example") is ok


def test_planning_center_calendar_is_off_unless_switched_on(tmp_path):
    from servers.pco.body_facts import use_calendar
    path = tmp_path / "c.yaml"
    for text, want in (("life_in_body:\n  cfc_from: ''\n", False), ("a: 1\n", False),
                       ("life_in_body:\n  pco_calendar: 'false'\n", False),
                       ("life_in_body:\n  pco_calendar: true\n", True)):
        path.write_text(text)
        assert use_calendar(str(path)) is want


def test_the_draft_is_dated_for_tuesday():
    assert body_doc.send_date(date(2027, 1, 4)) == date(2027, 1, 5)
    assert body_doc.send_date(date(2027, 1, 10)) == date(2027, 1, 5)     # the rest of that week
    assert body_doc.send_date(date(2027, 1, 11)) == date(2027, 1, 12)
