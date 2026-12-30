"""Job C: read new info@ mail and say what needs a person. Run by phoebe-job-c.sh with no AI.

    python -m servers.gmail.inbox_job                  post what is new since the last run
    python -m servers.gmail.inbox_job --counts [--days N]
                                                       numbers per category only; remembers nothing

Reads Gmail only. Remembers Gmail message IDs, and nothing else, in
$PHOEBE_STATE_DIR/cache/inbox_seen.json. Silent when nothing new needs a person.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from servers.gmail import desk as info_desk
from servers.gmail.client import GmailClient
from servers.gmail.triage import CATEGORIES, QUIET, Rules, classify, read_message
from servers.gmail.summarize import summarize
from shared import approvals, inbox_feed, inbox_report
from shared.desk_slack import DeskSlack

GROUP = ("info@redeemercolorado.com", "info@redeemer.faith")
FIRST_RUN_DAYS = 2
LOOK_BACK_DAYS = 7          # how far a later run looks, so a few days' outage loses nothing
KEEP_IDS = 2000


def load_settings(state: Path) -> dict[str, Any]:
    """Optional inbox.yaml beside conventions.yaml."""
    path = state / "inbox.yaml"
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise ValueError("inbox.yaml is not a list of settings")
    return data


def rules_from(settings: dict[str, Any]) -> Rules:
    def table(key: str) -> dict[str, tuple[str, ...]]:
        entries = settings.get(key) or {}
        unknown = set(entries) - set(CATEGORIES)
        if unknown:
            raise ValueError(f"inbox.yaml: no category called {sorted(unknown)[0]}")
        return {name: tuple(str(v) for v in values) for name, values in entries.items()}

    return Rules(keywords=table("keywords"), senders=table("senders"))


def query(addresses: list[str], days: int) -> str:
    terms = []
    for address in addresses:
        local, _, domain = address.partition("@")
        terms += [f"to:{address}", f"cc:{address}", f"deliveredto:{address}", f"list:{local}.{domain}"]
    return "{" + " ".join(terms) + "} -in:trash newer_than:" + f"{days}d"


def headers_of(raw: dict) -> list[tuple[str, str]]:
    return [(str(h.get("name", "")).lower(), str(h.get("value", "")))
            for h in (raw.get("payload") or {}).get("headers") or []]


def sent_from_here(raw: dict) -> bool:
    """Mail Phoebe herself sent. Gmail's `from:me` can't tell: once she may send as info@, it
    also matches every outside sender the group relabels as info@."""
    return "SENT" in (raw.get("labelIds") or []) and not any(n == "list-id" for n, _ in headers_of(raw))


def is_mailing(raw: dict) -> bool:
    """A mailing's own unsubscribe header. The group adds one of its own to everything."""
    return any(n == "list-unsubscribe" and "+unsubscribe@" not in v for n, v in headers_of(raw))


def seen_file(state: Path) -> Path:
    return state / "cache" / "inbox_seen.json"


def load_seen(state: Path) -> list[str] | None:
    """None on the first run."""
    try:
        return list(json.loads(seen_file(state).read_text())["ids"])
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError):
        return None


def save_seen(state: Path, ids: list[str]) -> None:
    path = seen_file(state)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(json.dumps({"ids": ids[-KEEP_IDS:]}))
    os.replace(part, path)


# Hermes may stop a script after two minutes. Mail past this budget is listed by subject.
SUMMARY_SECONDS = 60


def feed_items(mails: list[tuple[str, Any]], settings: dict[str, Any],
               rules: Rules) -> list[inbox_feed.Item]:
    """Summarize, on the NAS, only mail that will get a line and isn't sensitive."""
    items, started = [], time.monotonic()
    for category, mail in mails:
        summary = None
        if (mail and category not in QUIET and not inbox_feed.sensitive_kind(category, mail, rules)
                and time.monotonic() - started < SUMMARY_SECONDS):
            summary = summarize(mail.subject, mail.body, model=str(settings["summary_model"]),
                                url=str(settings.get("model_url") or "http://ollama:11434"),
                                voicemail=category == "voicemail")
        items.append(inbox_feed.Item(category, mail, summary))
    return items


def run(client: GmailClient, state: Path, now: datetime, *, counts_days: int | None = None,
        webhook: str = "") -> str | None:
    """With a webhook and a model set, the summary is sent there and nothing is returned,
    so Hermes (and the hosted model behind it) never sees it."""
    settings = load_settings(state)
    rules = rules_from(settings)
    addresses = [str(a) for a in settings.get("addresses") or GROUP]
    seen = None if counts_days else load_seen(state)
    days = counts_days or (FIRST_RUN_DAYS if seen is None else LOOK_BACK_DAYS)
    known = set(seen or [])
    new = [i for i in client.list_ids(query(addresses, days)) if i not in known]
    found, mails, desk_mail = [], [], []
    for message_id in reversed(new):              # oldest first
        raw = client.message(message_id)          # a failed read stops the run; it is tried again
        if sent_from_here(raw):
            continue
        try:
            mail = read_message(raw)
            found.append((classify(mail, rules), mail.message_id, mail.arrived))
            mails.append((found[-1][0], mail))
            bulk = is_mailing(raw) or "CATEGORY_PROMOTIONS" in mail.labels
            desk_mail.append((message_id, str(raw.get("threadId") or ""), found[-1][0], mail, bulk))
        except Exception:                          # one odd message must not block all the others
            found.append(("look", "", None))
            mails.append(("look", None))
            desk_mail.append((message_id, "", "look", None, False))
    if counts_days:
        return inbox_report.counts(found)
    mentions = {str(k): str(v) for k, v in (settings.get("mentions") or {}).items()}
    desk = info_desk.settings_for(settings)
    if desk:
        config = approvals.load_config(state / "conventions.yaml")
        desk = info_desk.with_footer(desk, state / "conventions.yaml")
        info_desk.propose(desk_mail, state, now, desk, rules, mentions, config=config,
                          slack=DeskSlack.from_env(), key=info_desk.model_key())   # raises: tried again
        text = None
    elif webhook and settings.get("summary_model"):
        feed = inbox_feed.post(feed_items(mails, settings, rules), now, mentions, rules)
        if feed:
            inbox_feed.send(webhook, feed)        # raises, so unsent mail is tried again
        text = None
    else:
        text = inbox_report.post(found, now, mentions, str(settings.get("open_as") or "").strip())
    save_seen(state, (seen or []) + list(reversed(new)))
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--counts", action="store_true")
    parser.add_argument("--days", type=int, default=FIRST_RUN_DAYS)
    args = parser.parse_args(argv)
    state = Path(os.environ.get("PHOEBE_STATE_DIR", "/opt/data/phoebe-state"))
    try:
        client = GmailClient.from_env()
        now = datetime.now(ZoneInfo("America/Denver"))
        text = run(client, state, now, counts_days=max(1, args.days) if args.counts else None,
                   webhook=inbox_feed.webhook(os.environ.get("INBOX_WEBHOOK_FILE")))
    except Exception as exc:
        # Only our own messages are printed: another error's text could quote a message.
        from servers.gmail.client import GmailError
        reason = str(exc) if isinstance(exc, (GmailError, ValueError)) else type(exc).__name__
        print(reason, file=sys.stderr)
        return 1
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
