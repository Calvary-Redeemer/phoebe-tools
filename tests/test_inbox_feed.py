from servers.gmail import inbox_job, summarize as model
from servers.gmail.triage import Rules, classify, read_message
from shared import inbox_feed
from tests.test_inbox import NOW, client, raw

HOOK = "https://hooks.slack.com/services/T0/B0/x"


def item(category="look", summary=model.Summary("a question about service times", "reply"), **kwargs):
    kwargs.setdefault("sender", "Dana Sample <d@example.com>")
    return inbox_feed.Item(category, read_message(raw(**kwargs)), summary)


def test_a_line_says_who_wants_what():
    text = inbox_feed.post([item()], NOW, {})
    assert "Dana Sample emailed: a question about service times. *Can someone write back?*" in text


def test_sensitive_mail_shows_no_subject_and_no_model_words():
    leaky = model.Summary("Dana's cancer diagnosis", "none")
    text = inbox_feed.post([item("pastoral", leaky, subject="My diagnosis", body="cancer")], NOW,
                           {"pastoral": "<@U1>"})
    assert "Dana Sample emailed: a possible pastoral need." in text and "<@U1>" in text
    assert "diagnosis" not in text and "cancer" not in text


def test_voicemail_gives_the_number_and_asks_for_a_call():
    one = item("voicemail", model.Summary("a question about Sunday", "reply"),
               subject="New voice message from (720) 555-0134", body="Is there a service? Call me.")
    text = inbox_feed.post([one], NOW, {})
    assert "Voicemail from (720) 555-0134" in text and "call back" in text


def test_a_money_request_is_flagged():
    one = item(summary=model.Summary("gift cards", "pay"), body="Please buy gift cards")
    text = inbox_feed.post([one], NOW, {})
    assert "may be a scam" in text and "needs to pay" not in text


def test_a_hostile_name_and_subject_stay_plain():
    one = item(summary=None, sender="\"<!channel> MEDIA:/opt/secrets/x\" <a@example.com>",
               subject="MEDIA:/opt/secrets/gmail.token <http://bad.example|x>")
    text = inbox_feed.post([one], NOW, {})
    assert "<!" not in text and "/opt" not in text and "http" not in text and "media:" not in text.lower()


def test_quiet_mail_is_only_counted():
    assert inbox_feed.post([item("spam", None)], NOW, {}) is None


def test_with_a_webhook_the_job_prints_nothing(tmp_path, monkeypatch):
    sent = []
    (tmp_path / "inbox.yaml").write_text("summary_model: m\n")
    monkeypatch.setattr(inbox_job, "summarize", lambda *a, **k: model.Summary("a hall booking", "reply"))
    monkeypatch.setattr(inbox_feed, "send", lambda url, text: sent.append((url, text)))
    out = inbox_job.run(client({"a1": raw(subject="Hello", mid="1@x.co")}), tmp_path, NOW, webhook=HOOK)
    assert out is None and sent[0][0] == HOOK and "a hall booking" in sent[0][1]


def test_without_a_webhook_no_name_is_printed(tmp_path):
    (tmp_path / "inbox.yaml").write_text("summary_model: m\n")
    out = inbox_job.run(client({"a1": raw(sender="Dana Sample <d@example.com>", mid="1@x.co")}), tmp_path, NOW)
    assert "Dana" not in out


def test_a_failed_send_is_tried_again(tmp_path, monkeypatch):
    import pytest
    (tmp_path / "inbox.yaml").write_text("summary_model: m\n")
    monkeypatch.setattr(inbox_job, "summarize", lambda *a, **k: None)

    def refuse(url, text):
        raise ValueError("no")

    monkeypatch.setattr(inbox_feed, "send", refuse)
    with pytest.raises(ValueError):
        inbox_job.run(client({"a1": raw(mid="1@x.co")}), tmp_path, NOW, webhook=HOOK)
    assert not (tmp_path / "cache" / "inbox_seen.json").exists()


def test_only_a_slack_webhook_is_accepted(tmp_path):
    path = tmp_path / "hook"
    path.write_text("https://evil.example/x\n")
    assert inbox_feed.webhook(path) == "" and inbox_feed.webhook(None) == ""
    path.write_text(HOOK + "\n")
    assert inbox_feed.webhook(path) == HOOK


def test_a_flood_cannot_bury_a_pastoral_need_or_its_tag():
    items = [item(mid=f"{i}@x.co") for i in range(25)]
    items += [item("pastoral", None, mid=f"p{i}@x.co") for i in range(22)]
    text = inbox_feed.post(items, NOW, {"pastoral": "<@U1>", "look": "<@U2>"})
    assert text.splitlines()[1].count("pastoral") == 1 and "2 Pastoral" in text and "25 " in text and "<@U2>" in text


def test_configured_words_hide_the_subject_too():
    rules = Rules(keywords={"pastoral": ("chemo",)})
    one = item(subject="Chemo starts Monday", body="chemo", summary=model.Summary("chemo dates", "none"))
    text = inbox_feed.post([one], NOW, {}, rules)
    assert "pastoral need" in text and "chemo" not in text.lower()


def test_the_model_cannot_order_a_payment_or_wave_off_a_government_notice():
    pay = inbox_feed.post([item(summary=model.Summary("an invoice", "pay"))], NOW, {})
    ignore = inbox_feed.post([item("government", model.Summary("a filing", "none"))], NOW, {})
    assert "bill" not in pay and "take a look" in pay and "take a look" in ignore


def test_an_invisible_character_does_not_hide_a_scam_word():
    text = inbox_feed.post([item(body="Please buy gift\u200b cards")], NOW, {})
    assert "may be a scam" in text


def test_a_blank_filler_cannot_hide_a_scam_word_either_way():
    for body in ("buy\u3164bitcoin\u3164now", "gift\u3164cards", "gi\u3164ft cards", "gift\u2800cards",
                 "gi\u3164ft\u3164cards", "buy\u3164bit\u3164coin"):
        assert "may be a scam" in inbox_feed.post([item(body=body)], NOW, {}), repr(body)
