"""The read-only Slack client: two read calls, and nothing else can leave it."""
import httpx
import pytest

from shared.slack_read import READ_CALLS, SlackError, SlackReader


def reader(handler, calls=None):
    def record(request):
        if calls is not None:
            calls.append(request)
        return handler(request)
    return SlackReader("xoxb-test-token", transport=httpx.MockTransport(record), sleep=lambda s: None)


def test_history_follows_the_cursor_and_sends_the_token_in_the_header_only():
    calls = []
    pages = {None: {"ok": True, "messages": [{"ts": "3.0"}, {"ts": "2.0"}], "response_metadata": {"next_cursor": "abc"}},
             "abc": {"ok": True, "messages": [{"ts": "1.0"}], "response_metadata": {"next_cursor": ""}}}

    def handler(request):
        return httpx.Response(200, json=pages[request.url.params.get("cursor")])

    messages = reader(handler, calls).history("C0CHANNEL1", 1700000000.0)
    assert [m["ts"] for m in messages] == ["3.0", "2.0", "1.0"]
    assert [r.url.path for r in calls] == ["/api/conversations.history"] * 2
    first = calls[0]
    assert first.method == "GET" and first.headers["authorization"] == "Bearer xoxb-test-token"
    assert first.url.params["channel"] == "C0CHANNEL1" and first.url.params["oldest"] == "1700000000.000000"
    assert "xoxb" not in str(first.url)


def test_reactions_asks_for_the_full_list_of_one_message():
    calls = []
    answer = {"ok": True, "message": {"reactions": [{"name": "white_check_mark", "users": ["U1", "U2"], "count": 2}]}}
    got = reader(lambda r: httpx.Response(200, json=answer), calls).reactions("C0CHANNEL1", "1700000000.000100")
    assert got == answer["message"]["reactions"]
    assert calls[0].method == "GET" and calls[0].url.path == "/api/reactions.get"
    assert dict(calls[0].url.params) == {"channel": "C0CHANNEL1", "timestamp": "1700000000.000100", "full": "true"}


def test_only_the_two_read_calls_can_leave_the_client():
    calls = []
    client = reader(lambda r: httpx.Response(200, json={"ok": True}), calls)
    for call in ("chat.postMessage", "chat.update", "chat.delete", "reactions.add", "reactions.remove",
                 "conversations.invite", "users.info", "auth.test", "files.upload"):
        with pytest.raises(SlackError, match="may not call"):
            client._read(call, {})
    assert calls == [] and READ_CALLS == ("conversations.history", "reactions.get")
    # and nothing on the class sends anything but a GET
    public = [n for n in dir(SlackReader) if not n.startswith("_")]
    assert sorted(public) == ["close", "from_env", "history", "reactions"]
    client.history("C1", 0.0)
    client.reactions("C1", "1.0")
    assert {r.method for r in calls} == {"GET"}


def test_a_refusal_names_the_missing_permission_and_never_the_token():
    refused = {"ok": False, "error": "missing_scope", "needed": "groups:history", "provided": "chat:write"}
    with pytest.raises(SlackError) as caught:
        reader(lambda r: httpx.Response(200, json=refused)).history("C1", 0.0)
    assert "missing_scope" in str(caught.value) and "groups:history" in str(caught.value)
    assert "xoxb" not in str(caught.value)


def test_a_busy_slack_is_waited_for_then_given_up_on():
    waits, answers = [], [httpx.Response(429, headers={"Retry-After": "3"}), httpx.Response(200, json={"ok": True, "messages": []})]
    client = SlackReader("t", transport=httpx.MockTransport(lambda r: answers.pop(0)), sleep=waits.append)
    assert client.history("C1", 0.0) == [] and waits == [3.0]
    always = SlackReader("t", transport=httpx.MockTransport(lambda r: httpx.Response(429)), sleep=lambda s: None)
    with pytest.raises(SlackError, match="HTTP 429|still busy"):
        always.history("C1", 0.0)


def test_other_failures_read_plainly():
    def boom(request):
        raise httpx.ConnectError("no route")
    with pytest.raises(SlackError, match="Could not reach Slack: ConnectError"):
        reader(boom).history("C1", 0.0)
    with pytest.raises(SlackError, match="HTTP 500"):
        reader(lambda r: httpx.Response(500)).reactions("C1", "1.0")
    with pytest.raises(SlackError, match="couldn't be read"):
        reader(lambda r: httpx.Response(200, text="<html>")).reactions("C1", "1.0")


def test_the_token_comes_from_its_own_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=sk-or-x\nSLACK_BOT_TOKEN=xoxb-from-file\n")
    monkeypatch.setenv("SLACK_ENV_FILE", str(env))
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    client = SlackReader.from_env()
    assert client._http.headers["authorization"] == "Bearer xoxb-from-file"
