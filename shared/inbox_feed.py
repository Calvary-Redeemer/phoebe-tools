"""The info@ status feed: who wants what, and whether someone should answer.

It names people, so it is never handed to Hermes. It goes straight to a Slack channel that
Phoebe is not in, through that channel's webhook, and the job prints nothing. That keeps it
away from the hosted AI model: a reply under it wakes nobody.

Names and phone numbers come from the email by plain code. The local model only supplies a
short topic and an action, and neither is used for pastoral, money-help or leadership mail.
"""
from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from servers.gmail.summarize import Summary
from servers.gmail.triage import CATEGORIES, KEYWORDS, QUIET, Mail, Rules, mentions_any
from shared.inbox_report import NO_ACTION, when
from shared.safe_text import plain, scrub

MAX_LINES = 20
NEVER_IGNORE = ("account", "bill", "government", "contact_form", "voicemail", "building")
# Said instead of the model's words, and instead of the subject, so no detail gets through.
SENSITIVE = {
    "pastoral": ("a possible pastoral need", "*Can a pastor or elder follow up?*"),
    "help": ("a request for financial help", "*Can someone follow up?*"),
    "leadership": ("a legal or leadership matter", "*Can an elder follow up?*"),
}
ASKS = {"reply": "*Can someone write back?*", "call_back": "*Can someone call back?*",
        "pay": "*Looks like a bill. Check the sender before paying.*", "check": "Someone should take a look.",
        "none": "No reply needed."}
# Asking for money or a password is how scams read. A flag, not a verdict.
SCAM = ("gift card", "gift cards", "wire transfer", "routing number", "new account", "bank account",
        "direct deposit", "crypto", "bitcoin", "verify your password", "verify your account",
        "account is suspended", "account has been suspended", "keep this confidential", "keep it quiet")
_PHONE = re.compile(r"(?<![\d])(?:\+?1[-. ]?)?\(?([2-9]\d\d)\)?[-. ]?(\d{3})[-. ]?(\d{4})(?!\d)")
_FROM_PHONE = re.compile(r"(?i)\bfrom\b[^\n]{0,40}?" + _PHONE.pattern)


@dataclass
class Item:
    category: str
    mail: Mail | None
    summary: Summary | None


def caller(mail: Mail) -> str:
    """The caller's number: one written after "from", else one in the subject. "" if neither."""
    found = _FROM_PHONE.search(mail.subject) or _FROM_PHONE.search(mail.body) or _PHONE.search(mail.subject)
    return "({}) {}-{}".format(*found.groups()[-3:]) if found else ""


def sensitive_kind(category: str, mail: Mail | None, rules: Rules = Rules()) -> str | None:
    """By category, or by the same words (the built-in ones and inbox.yaml's) anywhere in the mail."""
    if category in SENSITIVE:
        return category
    if mail is None:
        return None
    return next((kind for kind in SENSITIVE
                 if mentions_any(mail, kind, KEYWORDS[kind] + tuple(rules.keywords.get(kind, ())))), None)


def line(item: Item, now: datetime, mentions: dict[str, str], rules: Rules = Rules()) -> str:
    mail = item.mail
    if mail is None:
        return "• An email couldn't be read. Please look in info@."
    name = plain(mail.name, 40) or "Someone"
    if item.category == "voicemail":
        who = f"Voicemail from {caller(mail) or 'an unknown number'}"
    else:
        who = f"{name} emailed"
    stamp = when(mail.arrived, now).replace(", arrived ", "")
    who += f" ({stamp})" if stamp else ""

    kind = sensitive_kind(item.category, mail, rules)
    if kind:
        topic, ask = SENSITIVE[kind]
    else:
        summary = item.summary
        topic = summary.topic if summary else ""
        if re.match(r"(?i)(a|an|the|inquiry|request|update|question|confirmation|notification)\b", topic):
            topic = topic[0].lower() + topic[1:]
        if not topic:
            subject = plain(mail.subject, 60)
            topic = f"subject “{subject}”" if subject else "couldn't summarize it"
        action = summary.action if summary else "check"
        # The model read a stranger's words, so it can't order a payment or wave serious mail off.
        if action == "pay" and item.category != "bill":
            action = "check"
        if action == "none" and item.category in NEVER_IGNORE:
            action = "check"
        if item.category == "voicemail" and action in ("reply", "check"):
            action = "call_back"
        ask = ASKS[action]
    text = f"• {who}: {topic}. {ask}"
    if mentions_any(mail, "scam", SCAM):
        text = f"• ⚠️ *Be careful, this may be a scam.* {who}: {topic}. Don't pay or click until someone has checked."
    tag = mentions.get(kind or item.category)
    return f"{text} {tag}" if tag else text


def post(items: list[Item], now: datetime, mentions: dict[str, str], rules: Rules = Rules()) -> str | None:
    listed = [item for item in items if item.category not in QUIET]
    if not listed:
        return None
    listed.sort(key=lambda item: not sensitive_kind(item.category, item.mail, rules))     # urgent ones first
    lines = [f"*info@ · {now:%a %b} {now.day}, {now:%-I:%M %p}*"]
    lines += [line(item, now, mentions, rules) for item in listed[:MAX_LINES]]
    # Mail past the cap is still named by kind and still tags people, so a flood can't bury it.
    hidden = [sensitive_kind(i.category, i.mail, rules) or i.category for i in listed[MAX_LINES:]]
    if hidden:
        shown = "\n".join(lines)
        kinds = []
        for kind in dict.fromkeys(hidden):
            text = f"{hidden.count(kind)} {CATEGORIES[kind]}"
            tag = mentions.get(kind)
            kinds.append(f"{text} {tag}" if tag and tag not in shown else text)
        lines.append(f"• and {len(hidden)} more in info@: {'; '.join(kinds)}")
    quiet = [f"{n} {label}" for n, label in
             ((sum(1 for item in items if item.category in kinds), label) for label, kinds in NO_ACTION) if n]
    if quiet:
        lines.append(f"Also: {', '.join(quiet)}.")
    return scrub("\n".join(lines))


def webhook(path: str | Path | None) -> str:
    """The channel's webhook address, or "" when none is set up."""
    try:
        url = Path(path).read_text().strip() if path else ""
    except OSError:
        return ""
    return url if url.startswith("https://hooks.slack.com/services/") else ""


def send(url: str, text: str) -> None:
    request = urllib.request.Request(url, data=json.dumps({"text": text, "unfurl_links": False,
                                                           "unfurl_media": False}).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            response.read()
    except OSError:                       # the error text would hold the secret address
        raise ValueError("Slack didn't accept the info@ summary; it will be tried again.") from None
