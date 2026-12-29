"""The ✅ that turns the Life in the Body doc into a Mailchimp draft. Everything here is made up."""
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from servers.workspace import body_mail
from shared import approvals
from shared.mailchimp import Mailchimp, MailchimpError

NOW = datetime(2027, 1, 7, 18, 0, tzinfo=timezone.utc)
ON = approvals.Config(enabled=True, channel="C0TEST1234", bot_user="U0BOT00000", kinds={"mail_draft": True})
MAIL = {"MAILCHIMP_AUDIENCE_ID": "abc123def4", "MAILCHIMP_FROM_NAME": "A Church",
        "MAILCHIMP_REPLY_TO": "office@example.org"}
KEY = "0" * 32 + "-us21"
READY = "<html><head><style>a[href]{}</style></head><body><p>All filled in</p></body></html>"


class Slack:
    def __init__(self, by=("U0PERSON00",)):
        self.by, self.posts = list(by), []

    def thread(self, channel, ts):
        return [{"ts": ts, "reactions": [{"name": "white_check_mark", "users": self.by}]}]

    def post(self, channel, text, thread_ts=""):
        self.posts.append(text)
        return "9.0"


class Drive:
    def __init__(self, page=READY):
        self.page = page

    def export_html(self, file_id):
        return self.page


def chimp(calls, status=200):
    def handle(request):
        calls.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(status, json={"id": "c0ffee1234", "web_id": 77, "title": "Nope"})
    return Mailchimp(KEY, transport=httpx.MockTransport(handle))


def run(tmp_path, slack, drive, client, now=NOW, config=ON):
    return body_mail.apply(tmp_path, now, config, slack, lambda: drive, lambda: client, MAIL)


@pytest.fixture(autouse=True)
def watched(tmp_path):
    body_mail.remember(tmp_path, ON.channel, "1.0", "doc1", "2027-01-07", NOW)


def test_one_check_mark_makes_one_draft_and_sends_nothing(tmp_path):
    calls, slack = [], Slack()
    assert run(tmp_path, slack, Drive(), chimp(calls)) == []
    run(tmp_path, slack, Drive(), chimp(calls))
    assert [(m, p) for m, p, _ in calls] == [("POST", "/3.0/campaigns"), ("PUT", "/3.0/campaigns/c0ffee1234/content")]
    assert calls[0][2]["settings"]["subject_line"] == "Life in the Body · January 7"
    assert "*|UNSUB|*\">Unsubscribe</a></p></body>" in calls[1][2]["html"]
    assert len(slack.posts) == 1 and "campaigns/edit?id=77" in slack.posts[0]


def test_waits_while_the_doc_has_brackets(tmp_path):
    calls, slack = [], Slack()
    for _ in range(2):
        run(tmp_path, slack, Drive("<p>[<span>From the treasurer</span>]</p>"), chimp(calls))
    assert calls == [] and len(slack.posts) == 1 and "1 part(s)" in slack.posts[0]
    run(tmp_path, slack, Drive(), chimp(calls))
    assert len(calls) == 2


@pytest.mark.parametrize("by", [(), ("U0BOT00000",)])
def test_needs_a_persons_check_mark(tmp_path, by):
    calls = []
    run(tmp_path, Slack(by), Drive(), chimp(calls))
    assert calls == []


def test_off_or_expired_does_nothing(tmp_path):
    calls = []
    run(tmp_path, Slack(), Drive(), chimp(calls), config=approvals.Config())
    run(tmp_path, Slack(), Drive(), chimp(calls), now=NOW + timedelta(days=7))
    assert calls == []


def test_a_refusal_is_said_once_and_retried(tmp_path):
    calls, slack = [], Slack()
    for _ in range(2):
        run(tmp_path, slack, Drive(), chimp(calls, status=400))
    assert len(calls) == 2 and len(slack.posts) == 1 and "No draft" in slack.posts[0]


def test_a_bad_key_is_refused():
    with pytest.raises(MailchimpError):
        Mailchimp("abc-evil.example.com")


def test_there_is_no_way_to_send():
    assert sorted(n for n in vars(Mailchimp) if not n.startswith("_")) == ["audiences", "from_env", "make_draft"]
