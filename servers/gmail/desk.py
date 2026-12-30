"""The info@ desk: one Slack post per email with the reply and forward ready to send.

    python -m servers.gmail.desk          send what a person has approved; prints only problems

servers/gmail/inbox_job.py calls `propose` for new mail. This module is the only thing that
sends email, and it does so only for a post it made itself and recorded the ts of:

  ✅ on the post              send the drafted reply (if any) and forward (if listed)
  ➡️ on the post              forward only
  ✅ on a thread message that starts "Reply:"   send those words instead of the draft

The ✅ must come from a person (never Phoebe's bot; only approvals.approvers if that is a
list). A reply goes only to the address the original came from. A forward goes only to
addresses listed in inbox.yaml now. Each email is acted on once, and never after it expires.
approvals.enabled or approvals.kinds.info_mail set to false stops all sending.

State: $PHOEBE_STATE_DIR/inbox_desk/open/<gmail id>.json, moved to done/ (without the text).
"""
from __future__ import annotations

import email
import html
import json
import os
import re
import sys
import time
import unicodedata
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import yaml

from servers.gmail import drafter
from servers.gmail.client import GmailClient, GmailError
from servers.gmail.send import GmailSender, NotSent
from servers.gmail.triage import (CATEGORIES, GROUP_DOMAINS, KEYWORDS, MACHINE, QUIET, Mail, Rules,
                                  classify, mentions_any, read_message)
from shared import approvals, inbox_feed
from shared.desk_slack import DeskSlack
from shared.inbox_report import ADDRESS, SAFE_ID, when
from shared.safe_text import fold, plain, scrub
from shared.secrets import require

KIND = "info_mail"
MAX_POSTS = 10
DRAFT_SECONDS = 60      # Hermes may stop a script after two minutes; later mail is posted undrafted
# Never sent to the model, and no subject or summary in the post. "account" mail holds sign-in
# codes and reset links.
PRIVATE = ("pastoral", "leadership", "account")
NO_REPLY = ("bill", "account", "government", "voicemail", "spam", "service", "automated", "cfc")
# Sign-in codes and links, worded more widely than the triage words. Erring toward private only
# means a person writes that reply themselves.
_GAP = r"[\s-]*"
_DIGITS = r"(?<!\d)(?:\d{4,8}|\d{3}[ -]\d{3})(?!\d)"
SIGN_IN = re.compile(
    rf"(?i)\b(?:(?:log{_GAP}in|sign{_GAP}in|access|confirmation|verification|security|authentication){_GAP}(?:code|link)"
    rf"|pass{_GAP}code|one{_GAP}time|otp|magic{_GAP}link|pass{_GAP}word|sign{_GAP}in{_GAP}to|log{_GAP}in{_GAP}to)\b"
    rf"|\bcode\b\D{{0,20}}{_DIGITS}|{_DIGITS}\D{{0,20}}\bcode\b"
    r"|https?://\S*(?:reset|verify|token|magic)\S*")


def signs_in(mail: Mail) -> bool:
    """Matched the way the triage words are: invisible characters gone, whitespace flattened,
    and blank fillers read both as nothing and as a space."""
    raw = "".join("-" if c == "\u2212" or unicodedata.category(c) == "Pd" else c
                  for c in f"{mail.subject}\n{mail.body}")          # every kind of dash
    return any(SIGN_IN.search(re.sub(r"\s+", " ", fold(raw, blank))) for blank in ("", " "))


YES, FORWARD = "white_check_mark", "arrow_right"
ROUTE = {"pastoral": "elders", "leadership": "elders", "government": "elders", "help": "deacons",
         "building": "building", "bill": "treasurer"}


def settings_for(settings: dict[str, Any]) -> dict[str, Any] | None:
    """The `desk:` block of inbox.yaml, checked. None when there isn't one."""
    desk = settings.get("desk")
    if not desk:
        return None
    if not isinstance(desk, dict) or not all(desk.get(k) for k in ("channel", "model", "send_as")):
        raise ValueError("inbox.yaml: desk needs channel, model and send_as")
    forward = desk.get("forward") or {}
    if not isinstance(forward, dict) or any(
            not isinstance(v, list) or not v or any(not ADDRESS.match(str(a)) for a in v) for v in forward.values()):
        raise ValueError("inbox.yaml: desk.forward maps a group name to a list of email addresses")
    if not ADDRESS.match(str(desk["send_as"])):
        raise ValueError("inbox.yaml: desk.send_as is not an email address")
    return {**desk, "forward": forward, "route": {**ROUTE, **(desk.get("route") or {})}}


def with_footer(desk: dict[str, Any], conventions: Path) -> dict[str, Any]:
    """Add the approved YouTube footer (times, address, sermon link) to what a draft may state,
    so it is kept in one place."""
    try:
        footer = str(((yaml.safe_load(conventions.read_text()) or {}).get("youtube") or {}).get("footer") or "")
    except (OSError, yaml.YAMLError, AttributeError):
        footer = ""
    return {**desk, "facts": "\n".join(t.strip() for t in (str(desk.get("facts") or ""), footer) if t.strip())}


def folder(state: Path, name: str) -> Path:
    return state / "inbox_desk" / name


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(part, path)


def _own(address: str) -> bool:
    return address.rpartition("@")[2] in GROUP_DOMAINS


def reply_address(category: str, mail: Mail) -> str:
    """Where a reply may go, or "". A website form arrives from a machine, so there it is the
    one outside address written in the form; the person approving sees it."""
    machine = mail.automated or bool(MACHINE.search(mail.sender.partition("@")[0])) or _own(mail.sender)
    if category == "contact_form" and machine:
        found = {a.lower().rstrip(".") for a in re.findall(r"[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+\.[A-Za-z]+", mail.body)}
        outside = [a for a in found if not _own(a)]
        return outside[0] if len(outside) == 1 and ADDRESS.match(outside[0]) else ""
    return "" if machine or not ADDRESS.match(mail.sender) else mail.sender


def first_name(name: str) -> str:
    name = name.partition(",")[2] or name
    word = (plain(name, 40).split() or ["there"])[0]
    return word if word.isalpha() else "there"


def _safe(text: str) -> str:
    """Show text in Slack without it becoming a mention, a link, or a file for Hermes."""
    return scrub(text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def is_private(kind: str, mail: Mail, rules: Rules) -> bool:
    """By category, or by any private category's words: a money request that also mentions a
    lawsuit is filed under one and is still private."""
    return kind in PRIVATE or signs_in(mail) or any(
        mentions_any(mail, k, KEYWORDS[k] + tuple(rules.keywords.get(k, ()))) for k in PRIVATE)


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" for line in _safe(text).splitlines())


def out_of_spam(category: str, mail: Mail | None, bulk: bool, rules: Rules) -> str:
    """What mail a person wrote would be if Gmail hadn't marked it spam. Gmail marks real mail
    that way, and staying quiet about it loses it. Mailings and machines stay spam."""
    if category != "spam" or mail is None or bulk or mail.automated:
        return category
    return classify(replace(mail, labels=mail.labels - {"SPAM"}), rules)


def wants_post(category: str, mail: Mail, bulk: bool) -> bool:
    """Everything that isn't quiet, plus an offer of service a person wrote (not a mailing)."""
    if category == "vendor":
        return not bulk and not mail.automated
    return category not in QUIET


def make(category: str, mail: Mail, now: datetime, desk: dict, rules: Rules, *, sending: bool,
         key: str, mentions: dict[str, str], drafting=drafter.draft) -> tuple[str, dict]:
    """The post for one email, and what a ✅ on it would do."""
    kind = inbox_feed.sensitive_kind(category, mail, rules) or category
    scam = mentions_any(mail, "scam", inbox_feed.SCAM)
    to = "" if scam else reply_address(category, mail)
    forward = desk["forward"]
    group = desk["route"].get(kind, "")
    name = plain(mail.name, 40) or "Someone"
    summary, reply = "", ""
    private = is_private(kind, mail, rules)
    if not scam and not private and kind != "voicemail":
        answer = drafting(category=kind, name=first_name(mail.name), subject=mail.subject, body=mail.body,
                          facts=str(desk.get("facts") or ""), guidance=str((desk.get("guidance") or {}).get(kind, "")),
                          groups=list(forward), model=str(desk["model"]), key=key)
        if answer:
            summary = answer["summary"]
            group = group or answer["forward_to"]
            if to and kind not in NO_REPLY and answer["reply"]:
                signature = str(desk.get("signature") or "Calvary Redeemer").strip()
                reply = f"{answer['reply']}\n\n{signature}"
    group = "" if scam or group not in forward else group

    who = f"Voicemail from {inbox_feed.caller(mail) or 'an unknown number'}" if category == "voicemail" else name
    if to and category != "voicemail":
        who += f" · {to}"
    lines = [f"*info@ · {_safe(who)}* · {when(mail.arrived, now).replace(', arrived ', '')}",
             f"*{CATEGORIES[kind]}*" + (f" {mentions[kind]}" if mentions.get(kind) else "")]
    if "SPAM" in mail.labels:
        lines.append("⚠️ Gmail put this one in spam. Check it's real before you ✅.")
    if scam:
        lines.append("⚠️ *Be careful, this may be a scam.* Don't pay or click until someone has checked.")
    # Never the sender's own text, subject included: a reply in this thread hands the post to Phoebe's chat AI,
    # which has tools, so a stranger's words could steer it.
    if not private:
        if summary:
            lines.append(_safe(summary))
    claimed_differs = to and mail.claimed and to != mail.claimed and category != "contact_form"
    if claimed_differs:
        lines.append("⚠️ A reply would go to a different address than the one this came from. Check it.")
    if not sending:
        lines.append("Sending is switched off, so nothing here can be sent.")
        to, reply, group = "", "", ""
    if reply:
        lines.append(f"*Reply to {_safe(to)}:*")
        lines.append(_quote(reply))
    if group:
        lines.append(f"*Forward to:* {_safe(plain(group, 30))} ({_safe(', '.join(forward[group]))})")
    steps = []
    if reply:
        steps.append("✅ this post to send the reply" + (" and forward it" if group else ""))
        if group:
            steps.append("➡️ to forward only")
    elif group:
        steps.append("✅ this post to forward it")
    if to:
        steps.append(("or write" if steps else "Write") + " `Reply: your words` in this thread and ✅ that message")
    if steps:
        lines.append(" · ".join(steps) + ".")
    return "\n".join(lines), {"reply_to": to, "draft": reply, "group": group}


def propose(found: list[tuple[str, str, str, Mail | None, bool]], state: Path, now: datetime, desk: dict,
            rules: Rules, mentions: dict[str, str], *, config: approvals.Config, slack: DeskSlack, key: str,
            drafting=drafter.draft) -> None:
    """`found` is (gmail id, thread id, category, mail, bulk). Raises if Slack can't be
    posted to, so the mail is tried again; an email already posted is not posted twice."""
    channel = str(desk["channel"])
    sending = config.allows(KIND)
    posted, started = 0, time.monotonic()
    found = [(g, t, out_of_spam(c, m, b, rules), m, b) for g, t, c, m, b in found]
    waiting = [f for f in found if f[3] is None or wants_post(f[2], f[3], f[4])]
    waiting.sort(key=lambda f: not inbox_feed.sensitive_kind(f[2], f[3], rules))     # urgent ones first
    left: list[str] = []
    for gmail_id, thread_id, category, mail, _ in waiting:
        record = folder(state, "open") / f"{gmail_id}.json"
        if not gmail_id.isalnum() or record.exists() or (folder(state, "done") / f"{gmail_id}.json").exists():
            continue
        if posted >= MAX_POSTS:
            left.append(CATEGORIES[inbox_feed.sensitive_kind(category, mail, rules) or category])
            continue
        if mail is None:
            slack.post(channel, "An email in info@ couldn't be read. Please look there.")
            posted += 1
            continue
        text, action = make(category, mail, now, desk, rules, sending=sending, key=key,
                            mentions=mentions,
                            drafting=drafting if time.monotonic() - started < DRAFT_SECONDS else lambda **_: None)
        ts = slack.post(channel, text)
        posted += 1
        if action["reply_to"] or action["group"]:
            _save(record, {**action, "gmail_id": gmail_id, "thread_id": thread_id, "ts": ts, "channel": channel,
                           "expires": (now + timedelta(hours=config.expires_hours)).isoformat()})
        else:                               # nothing to send; remembered so it isn't posted twice
            _save(folder(state, "done") / record.name, {"gmail_id": gmail_id, "outcome": "posted"})
    if left:
        kinds = ", ".join(f"{left.count(k)} {k}" for k in dict.fromkeys(left))
        slack.post(channel, f"{len(left)} more in info@ that I didn't post one by one: {kinds}.")


def _unslack(text: str) -> str:
    """A typed Slack message back to plain text."""
    def link(match: re.Match) -> str:
        target, _, label = match.group(1).partition("|")
        return label or target.removeprefix("mailto:")

    text = re.sub(r"<((?:https?:|mailto:)[^>]*)>", link, text)
    return html.unescape(text)


def decide(messages: list[dict], item: dict, config: approvals.Config) -> dict | None:
    """What a person has approved on this post: {"by", "reply", "forward"}, or None."""
    def approvers(message: dict, mark: str) -> list[str]:
        return [u for r in message.get("reactions") or [] if r.get("name") == mark
                for u in r.get("users") or []
                if u != config.bot_user and (config.approvers is None or u in config.approvers)]

    if not messages or str(messages[0].get("ts")) != item["ts"]:
        return None
    post, replies = messages[0], messages[1:]
    yes, forward_only = approvers(post, YES), approvers(post, FORWARD)
    own = None
    for message in replies:                              # the newest approved wording wins
        match = re.match(r"(?is)^\s*\*?reply:\*?\s*(.+)$", str(message.get("text") or ""))
        if match and approvers(message, YES):
            if message.get("edited"):       # it may not say what it said when it was approved
                return {"edited": str(message.get("ts"))}
            own = (_unslack(match.group(1)).strip(), approvers(message, YES)[0])
    group = item.get("group", "")
    if own:                  # someone chose their own words, so the draft must not go instead
        if not item.get("reply_to") or not own[0] or re.search(r"<[@!#]", own[0]):
            return None
        return {"by": own[1], "reply": own[0], "forward": group if yes or forward_only else ""}
    if yes:
        return {"by": yes[0], "reply": item.get("draft", ""), "forward": group}
    if forward_only and group:
        return {"by": forward_only[0], "reply": "", "forward": group}
    return None


def _header(value: str, limit: int = 200) -> str:
    return " ".join(str(value).split())[:limit]


def reply_message(mail: Mail, text: str, to: str, send_as: str) -> EmailMessage:
    message = EmailMessage()
    subject = _header(mail.subject) or "your message"
    message["To"] = to
    message["From"] = send_as
    message["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if SAFE_ID.match(mail.message_id):
        message["In-Reply-To"] = message["References"] = f"<{mail.message_id}>"
    message.set_content(text)
    return message


def forward_message(mail: Mail, original: bytes, to: list[str], send_as: str) -> EmailMessage:
    message = EmailMessage()
    message["To"] = ", ".join(to)
    message["From"] = send_as
    message["Subject"] = f"Fwd: {_header(mail.subject) or '(no subject)'}"
    message.set_content("Forwarded from info@ after a ✅ in Slack. The original is attached.\n\n"
                        f"{mail.body[:3000]}")
    message.add_attachment(email.message_from_bytes(original, policy=policy.default))
    return message


def act(item: dict, choice: dict, desk: dict, reader: GmailClient, sender: GmailSender) -> list[str]:
    """Send what was approved. Returns what to say under the post."""
    done: list[str] = []
    try:
        mail = read_message(reader.message(item["gmail_id"]))
        send_as = str(desk["send_as"])
        if not reader.can_send_as(send_as):
            raise NotSent(f"Gmail won't send as {send_as} yet (Settings → Accounts → Send mail as).")
        if choice["reply"]:
            category = "contact_form" if item["reply_to"] != mail.sender else ""
            if reply_address(category, mail) != item["reply_to"]:
                raise NotSent("The sender's address doesn't match the post.")
            sender.send(reply_message(mail, choice["reply"], item["reply_to"], send_as), item.get("thread_id", ""))
            done.append(f"replied to {item['reply_to']}")
        if choice["forward"]:
            to = desk["forward"].get(choice["forward"])
            if not to:
                raise NotSent("That forwarding group is no longer in inbox.yaml.")
            sender.send(forward_message(mail, reader.raw_message(item["gmail_id"]), to, send_as))
            done.append(f"forwarded to {choice['forward']}")
    except NotSent as exc:
        return [f"*{'Partly done' if done else 'Not sent'}*: {'; '.join(done) + '. ' if done else ''}{exc}"]
    except Exception as exc:                   # whatever it was, say so under the post
        return [f"⚠️ {'; '.join(done) + '. ' if done else ''}I couldn't confirm the rest went out "
                f"({type(exc).__name__}). Check Sent in Phoebe's Gmail before sending by hand."]
    return [f"*Done* (✅ from <@{choice['by']}>): {' and '.join(done)}."]


def apply(state: Path, now: datetime, desk: dict, config: approvals.Config, slack: DeskSlack,
          reader_factory, sender_factory) -> list[str]:
    """One pass over the open posts. Returns problems that stopped a post being checked."""
    if not config.allows(KIND):
        return []
    problems = []
    for path in sorted(folder(state, "open").glob("*.json")):
        try:
            item = json.loads(path.read_text())
            done_path = folder(state, "done") / path.name
            if datetime.fromisoformat(item["expires"]) <= now:
                _save(done_path, {"gmail_id": item["gmail_id"], "outcome": "expired"})
                path.unlink()
                continue
            choice = decide(slack.thread(item["channel"], item["ts"]), item, config)
            if choice and choice.get("edited"):
                if item.get("warned") != choice["edited"]:
                    slack.post(item["channel"], "*Not sent*: that `Reply:` message was edited. Post it again "
                                                "as a new message and ✅ that one.", item["ts"])
                    _save(path, {**item, "warned": choice["edited"]})
                continue
            if not choice or not (choice["reply"] or choice["forward"]):
                continue
            # Recorded as done before anything is sent: a crash must never send twice.
            _save(done_path, {"gmail_id": item["gmail_id"], "by": choice["by"], "at": now.isoformat(),
                              "replied": bool(choice["reply"]), "forwarded": choice["forward"]})
            path.unlink()
            for said in act(item, choice, desk, reader_factory(), sender_factory()):
                slack.post(item["channel"], scrub(said), item["ts"])
        except Exception as exc:                       # one bad post must not block the others
            problems.append(type(exc).__name__ if not isinstance(exc, (ValueError, RuntimeError)) else str(exc))
    return problems


def model_key() -> str:
    return require(["OPENROUTER_API_KEY"], file_var="MODEL_ENV_FILE")["OPENROUTER_API_KEY"]


def main() -> int:
    from servers.gmail.inbox_job import load_settings
    state = Path(os.environ.get("PHOEBE_STATE_DIR", "/opt/data/phoebe-state"))
    try:
        if not any(folder(state, "open").glob("*.json")):
            return 0
        desk = settings_for(load_settings(state))
        if not desk:
            return 0
        problems = apply(state, datetime.now(timezone.utc), desk, approvals.load_config(),
                         DeskSlack.from_env(), GmailClient.from_env, GmailSender.from_env)
    except Exception as exc:
        problems = [type(exc).__name__]
    if problems:
        print(problems[0], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
