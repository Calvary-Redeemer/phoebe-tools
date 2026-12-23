"""Job F, step 2 (optional): save the start of CFC's latest monthly email, found by its sender.
Reads Gmail only; no AI. The text goes into the church's own draft doc and nowhere else.

    python -m servers.gmail.cfc          (prints nothing; does nothing until a sender is set)

The sender comes from `life_in_body.cfc_from` in conventions.yaml.
"""
from __future__ import annotations

import os
import re
import sys
from datetime import datetime
from email.utils import parseaddr
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from servers.gmail.client import GmailClient
from servers.gmail.triage import read_message
from shared.cache import write_json

FILE = "body_cfc.json"
EXCERPT = 1500
_SENDER = re.compile(r"^[A-Za-z0-9._+-]*@?[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


GROUP = ("info@redeemercolorado.com", "info@redeemer.faith")


def _matches(value: str, wanted: str) -> bool:
    address = parseaddr(value)[1].lower()
    local, _, domain = wanted.lower().rpartition("@")
    if local:
        return address == wanted.lower()
    found = address.rpartition("@")[2]
    return found == domain or found.endswith("." + domain)


def genuine(raw: dict, sender: str) -> bool:
    """Is this really from the configured sender? Not spam or trash, and Google says the
    sender's domain was verified (DMARC). Anything unsure is refused: the draft keeps a blank.

    Only the first copy of each header counts, which is the one added last, by the receiving
    side; a sender can't put theirs above it. Reply-To is never trusted."""
    if {"SPAM", "TRASH"} & set(raw.get("labelIds") or []):
        return False
    first: dict[str, str] = {}
    for header in (raw.get("payload") or {}).get("headers") or []:
        first.setdefault(header.get("name", "").lower(), header.get("value", ""))
    shown, checked = first.get("from", ""), first.get("authentication-results", "")
    if not _matches(shown, sender):
        # The info@ group rewrites some senders to its own address and keeps the real one.
        if parseaddr(shown)[1].lower() not in GROUP:
            return False
        shown = first.get("x-original-from", "")
        checked = first.get("x-original-authentication-results", "")
        if not _matches(shown, sender):
            return False
    checked = checked.strip().lower()
    return checked.startswith("mx.google.com;") and bool(re.search(r"\bdmarc=pass\b", checked))


def latest(client: GmailClient, sender: str) -> dict | None:
    if not _SENDER.match(sender):
        raise ValueError("life_in_body.cfc_from should be an email address or a domain")
    senders = " ".join(f"from:{a}" for a in (sender, *GROUP))
    ids = client.list_ids(f"{{{senders}}} -in:spam -in:trash newer_than:40d")
    raw = next((m for m in map(client.message, ids[:50]) if genuine(m, sender)), None)
    if raw is None:
        return None
    mail = read_message(raw)
    text = re.sub(r"\s*\n\s*", "\n", re.sub(r"[ \t\r\xa0]+", " ", mail.body)).strip()
    return {"subject": mail.subject[:150], "excerpt": text[:EXCERPT]}


def main() -> int:
    try:
        settings = yaml.safe_load(Path(os.environ["PCO_CONVENTIONS_FILE"]).read_text()) or {}
        sender = str((settings.get("life_in_body") or {}).get("cfc_from") or "").strip()
        found = latest(GmailClient.from_env(), sender) if sender else None
        write_json(FILE, {"generated_at": datetime.now(ZoneInfo("America/Denver")).isoformat(timespec="seconds"),
                          "email": found})
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)      # no detail: it could quote a message
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
