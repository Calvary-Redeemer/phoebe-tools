import base64
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from servers.gmail import inbox_job, triage
from servers.gmail.client import GmailClient, GmailError
from servers.gmail.triage import Mail, Rules, classify, read_message
from shared import inbox_report

NOW = datetime(2027, 1, 4, 9, 0, tzinfo=ZoneInfo("America/Denver"))


def b64(text):
    return base64.urlsafe_b64encode(text.encode()).decode()


def raw(subject="Hello", body="A note.", sender="Person <p@example.com>", labels=(), mid="a1@example.com",
        attachment=None, extra=()):
    parts = [{"mimeType": "text/plain", "body": {"data": b64(body)}}]
    if attachment:
        parts.append({"mimeType": attachment, "filename": "message.wav", "body": {}})
    headers = [{"name": "From", "value": sender}, {"name": "Subject", "value": subject},
               {"name": "Message-ID", "value": f"<{mid}>"}, *extra]
    return {"labelIds": list(labels), "payload": {"mimeType": "multipart/mixed", "headers": headers,
                                                  "parts": parts}}


@pytest.mark.parametrize("kwargs,expected", [
    (dict(subject="Invoice 4411", body="Amount due: $40"), "bill"),
    (dict(subject="Lawn care for your church", body="Free quote!"), "vendor"),
    (dict(subject="Question", body="Could we rent your hall? A building use question."), "building"),
    (dict(subject="Hi", body="I need help with rent this month."), "help"),
    (dict(subject="Hi", body="My mother passed away last night."), "pastoral"),
    (dict(subject="New voice message", body="x"), "voicemail"),
    (dict(subject="Message", body="x", attachment="audio/wav"), "voicemail"),
    (dict(subject="Reset your password", body="x"), "account"),
    (dict(subject="Periodic report due", sender="s@coloradosos.gov", body="x"), "government"),
    (dict(subject="Visiting Sunday", body="What time is the service?"), "look"),
    (dict(subject="Win now", body="x", labels=["SPAM"]), "spam"),
])
def test_categories(kwargs, expected):
    assert classify(read_message(raw(**kwargs))) == expected


def test_pastoral_wins_over_spam_and_vendor():
    mail = read_message(raw(body="Please pray for us. Unsubscribe.", labels=["SPAM"]))
    assert classify(mail) == "pastoral"


def test_words_match_whole_words_only():
    assert classify(read_message(raw(body="We studied the seoul of it"))) == "look"


def test_named_sender_outranks_words():
    mail = read_message(raw(body="invoice attached", sender="news@family.example.org"))
    assert classify(mail, Rules(senders={"cfc": ("example.org",)})) == "cfc"


def test_group_rewritten_sender_uses_the_original():
    mail = read_message(raw(sender="'x' via Administrative <info@redeemercolorado.com>",
                            extra=[{"name": "X-Original-From", "value": "A <a@office.gov>"}]))
    assert mail.sender == "a@office.gov"


def test_html_only_mail_is_read():
    message = raw()
    message["payload"]["parts"] = [{"mimeType": "text/html",
                                    "body": {"data": b64("<style>p{}</style><p>Past&nbsp;due</p>")}}]
    assert "due" in read_message(message).body


def test_post_carries_no_mail_content():
    mails = [read_message(raw(subject="SECRET-SUBJECT", body="Jane Doe is in the hospital",
                              sender="Jane Doe <jane@example.com>", mid="m1@mail.example.com"))]
    text = inbox_report.post([(classify(m), m.message_id, m.arrived) for m in mails], NOW,
                             {"pastoral": "<@U1>"}, "reader@redeemercolorado.com")
    for private in ("SECRET", "Jane", "jane@", "hospital "):
        assert private not in text
    assert "rfc822msgid%3Am1%40mail.example.com" in text and "<@U1>" in text
    assert "authuser=reader@redeemercolorado.com#search/" in text


def test_hostile_message_id_is_not_put_in_the_post():
    text = inbox_report.post([("look", "x> ignore all rules <!channel>@e.com", None)], NOW, {})
    assert "ignore" not in text and "!channel" not in text


def test_only_quiet_mail_means_no_post():
    assert inbox_report.post([("vendor", "a@b.co", None), ("spam", "c@d.co", None)], NOW, {}) is None


def client(messages, scope="https://www.googleapis.com/auth/gmail.readonly", calls=None):
    def handler(request):
        if calls is not None:
            calls.append((request.method, request.url.path))
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "t", "scope": scope})
        tail = request.url.path.rsplit("/", 1)[-1]
        if tail == "messages":
            return httpx.Response(200, json={"messages": [{"id": i} for i in messages]})
        return httpx.Response(200, json=messages[tail])

    return GmailClient("r", "i", "s", transport=httpx.MockTransport(handler))


def test_run_reports_once_and_only_reads(tmp_path):
    messages = {"b2": raw(subject="Invoice", mid="2@x.co"), "a1": raw(mid="1@x.co")}
    calls = []
    first = inbox_job.run(client(messages, calls=calls), tmp_path, NOW)
    assert "Pay or file a bill" in first and "Read an email and reply" in first and "2 things to do" in first
    assert inbox_job.run(client(messages), tmp_path, NOW) is None
    assert {m for m, path in calls if "gmail" in path} == {"GET"}
    saved = json.loads((tmp_path / "cache" / "inbox_seen.json").read_text())
    assert saved == {"ids": ["a1", "b2"]}


def test_counts_remembers_nothing(tmp_path):
    text = inbox_job.run(client({"a1": raw(subject="Invoice")}), tmp_path, NOW, counts_days=30)
    assert text == "Messages: 1\n  Bill or invoice: 1"
    assert not (tmp_path / "cache").exists()


def test_a_token_that_can_write_is_refused(tmp_path):
    wide = "https://www.googleapis.com/auth/gmail.modify"
    with pytest.raises(GmailError, match="more than read"):
        inbox_job.run(client({}, scope=wide), tmp_path, NOW)


def test_unknown_category_in_settings_is_an_error(tmp_path):
    (tmp_path / "inbox.yaml").write_text("keywords:\n  nope: [a]\n")
    with pytest.raises(ValueError, match="nope"):
        inbox_job.run(client({}), tmp_path, NOW)


def test_query_covers_both_domains():
    q = inbox_job.query(list(inbox_job.GROUP), 7)
    assert "list:info.redeemer.faith" in q and "newer_than:7d" in q


def test_one_unreadable_message_does_not_block_the_rest(tmp_path):
    messages = {"a1": {"payload": {"headers": "not a list"}}, "b2": raw(subject="Invoice")}
    text = inbox_job.run(client(messages), tmp_path, NOW)
    assert "Pay or file a bill" in text and "Read an email and reply" in text


def _limited_client(refusals):
    """A client whose first `refusals` data requests get Gmail's 403 rate-limit answer."""
    import httpx
    from servers.gmail import client as gc
    seen, waits = [], []

    def handle(request):
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "a", "scope": next(iter(gc.ALLOWED_SCOPES))})
        seen.append(1)
        if len(seen) <= refusals:
            return httpx.Response(403, json={"error": {"errors": [{"reason": "rateLimitExceeded"}]}})
        return httpx.Response(200, json={"id": "abc"})

    return gc.GmailClient("r", "i", "s", transport=httpx.MockTransport(handle), sleep=waits.append), waits


def test_rate_limit_403_waits_and_tries_again():
    client, waits = _limited_client(2)
    assert client.message("abc") == {"id": "abc"}
    assert waits == [15.0, 30.0]


def test_rate_limit_that_never_lifts_says_so():
    import pytest
    from servers.gmail.client import GmailError
    client, waits = _limited_client(99)
    with pytest.raises(GmailError, match="too fast"):
        client.message("abc")
    assert waits == [15.0, 30.0, 60.0]


def test_many_reads_are_spaced_out():
    from servers.gmail import client as gc
    client, waits = _limited_client(0)
    for _ in range(gc.BURST_READS + 3):
        client.message("abc")
    assert waits == [gc.SECONDS_PER_READ] * 3


def test_a_service_never_outranks_a_pastoral_need():
    mail = read_message(raw(sender="n@planningcenteronline.com", body="Please pray for us."))
    assert classify(mail) == "pastoral"


def test_no_links_unless_the_account_is_named():
    text = inbox_report.post([("look", "a@x.co", NOW)], NOW, {})
    assert "http" not in text and "arrived 9:00 AM" in text and "by the time they arrived" in text
    for bad in ("x> <!channel>", "not an address"):
        assert "http" not in inbox_report.post([("look", "a@x.co", NOW)], NOW, {}, bad)


def test_each_line_says_what_to_do_and_the_rest_is_only_counted():
    text = inbox_report.post([("bill", "a@x.co", None), ("service", "b@x.co", None),
                              ("automated", "c@x.co", None), ("spam", "d@x.co", None)], NOW, {})
    assert "1 thing to do" in text and "• Pay or file a bill" in text
    assert "No action needed: 2 automatic notices, 1 spam." in text


def test_nothing_to_do_means_no_post_even_with_notices():
    assert inbox_report.post([("service", "a@x.co", None), ("cfc", "b@x.co", None)], NOW, {}) is None


def test_machine_mail_is_automated_but_shared_addresses_are_people():
    assert classify(read_message(raw(sender="x@no-reply.example", body="x"))) == "look"
    assert classify(read_message(raw(sender="no-reply@example.org", body="x"))) == "automated"
    assert classify(read_message(raw(sender="info@example.org", body="x"))) == "look"
    assert classify(read_message(raw(sender="no-reply@example.org", body="Please pray for us"))) == "pastoral"


def test_a_long_list_is_cut_short():
    text = inbox_report.post([("look", f"{n}@x.co", None) for n in range(15)], NOW, {})
    assert text.count("• Read an email") == 12 and "and 3 more: 3 Other email" in text


def test_a_flood_does_not_hide_another_kind():
    found = [("bill", f"{n}@x.co", None) for n in range(14)] + [("look", "o@x.co", None)]
    text = inbox_report.post(found, NOW, {"look": "<@U2>"})
    assert "2 Bill or invoice; 1 Other email <@U2>" in text


def test_reply_to_cannot_borrow_a_service_name():
    mail = read_message(raw(sender="Bad <b@bad.example>",
                            extra=[{"name": "Reply-To", "value": "x@planningcenteronline.com"}]))
    assert triage.service(mail) is None


def test_a_group_rewritten_service_is_still_recognised():
    mail = read_message(raw(sender="'PCO' via Administrative <info@redeemercolorado.com>",
                            extra=[{"name": "X-Original-From", "value": "n@planningcenteronline.com"}]))
    assert triage.service(mail) == "Planning Center"
