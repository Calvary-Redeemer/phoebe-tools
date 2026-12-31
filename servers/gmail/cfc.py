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
from email.utils import getaddresses
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from servers.gmail.client import GmailClient
from servers.gmail.triage import read_message
from shared.cache import write_json

FILE = "body_cfc.json"
EXCERPT = 1500
_SENDER = re.compile(r"^[A-Za-z0-9._+-]*@?[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def _matches(address: str, wanted: str) -> bool:
    local, _, domain = wanted.lower().rpartition("@")
    if local:
        return address == wanted.lower()
    found = address.rpartition("@")[2]
    return found == domain or found.endswith("." + domain)


def _results(header: str) -> list[str]:
    """An Authentication-Results header split at ";", lowercased, with quoted text and comments
    removed first, since a sender can influence what is in them. [] if any of either is left over."""
    text = re.sub(r'"(?:\\.|[^"\\])*"', " ", header.lower())
    removed = 1
    while removed:
        text, removed = re.subn(r"\([^()]*\)", " ", text)
    return [] if any(c in text for c in '()"') else text.split(";")


def dmarc_passed(header: str, domain: str) -> bool:
    """Does Google's Authentication-Results header say DMARC passed for this From domain?"""
    server, *results = _results(header) or [""]
    verdicts = [r.split() for r in results if r.strip().startswith("dmarc=")]
    return (server.strip() == "mx.google.com" and len(verdicts) == 1
            and verdicts[0][0] == "dmarc=pass" and f"header.from={domain}" in verdicts[0][1:])


_SEAL_TAGS = {"i", "a", "b", "cv", "d", "s", "t"}


def _seal(value: str) -> dict[str, str]:
    """An ARC-Seal's tags, read strictly: {} if any part is malformed, unknown or repeated. Tag
    names are case-sensitive, so "D=" is not "d=" and is refused rather than guessed at."""
    tags: dict[str, str] = {}
    parts = value.split(";")
    for part in parts[:-1] if not parts[-1].strip() else parts:
        name, equals, content = part.partition("=")
        name = name.strip()
        if not equals or name not in _SEAL_TAGS or name in tags:
            return {}
        tags[name] = content.strip()
    return tags


def relayed_by_google(values: dict[str, list[str]], domain: str) -> bool:
    """For mail that reached us through the info@ group, which makes DMARC fail on the last hop:
    did Google itself see DMARC pass when the mail first arrived, and vouch for that record since?

    All three must hold: Google says the ARC chain checks out, every seal in the chain is Google's
    (anyone can seal a chain under their own domain and claim whatever they like), and the first
    link's record says DMARC passed for this From domain."""
    seals = [_seal(v) for v in values["arc-seal"]]
    if not seals or any(seal.get("d", "").lower() != "google.com" for seal in seals):
        return False
    if sorted(seal.get("i", "") for seal in seals) != sorted(str(n) for n in range(1, len(seals) + 1)):
        return False
    server, *results = _results(values["authentication-results"][0]) or [""]
    chain = [r.split()[0] for r in results if r.strip().startswith("arc=")]
    if server.strip() != "mx.google.com" or chain != ["arc=pass"]:
        return False
    first = [m.group(1) for v in values["arc-authentication-results"]
             if (m := re.match(r"(?is)\s*i=1\s*;(.*)", v))]
    return len(first) == 1 and dmarc_passed(first[0], domain)


def genuine(raw: dict, sender: str) -> bool:
    """Is this really from the configured sender? Not spam or trash, one From address that
    matches, and Google verified that domain (DMARC), either on arrival here or, for mail relayed by
    the info@ group, when Google first received it. Anything unsure is refused and the draft
    keeps a blank. That includes mail the info@ group rewrote to its own address: the headers
    naming the original sender can be written by anyone, so they are never read."""
    if {"SPAM", "TRASH"} & set(raw.get("labelIds") or []):
        return False
    headers = (raw.get("payload") or {}).get("headers") or []
    values = {name: [h.get("value", "") for h in headers if h.get("name", "").lower() == name]
              for name in ("from", "authentication-results", "arc-seal", "arc-authentication-results")}
    if len(values["from"]) != 1 or not values["authentication-results"]:
        return False
    addresses = getaddresses(values["from"])
    if len(addresses) != 1:
        return False
    address = addresses[0][1].lower()
    # The first copy is the one added last, by the receiving side.
    domain = address.rpartition("@")[2]
    return _matches(address, sender) and (dmarc_passed(values["authentication-results"][0], domain)
                                          or relayed_by_google(values, domain))


def latest(client: GmailClient, sender: str) -> dict | None:
    if not _SENDER.match(sender):
        raise ValueError("life_in_body.cfc_from should be an email address or a domain")
    ids = client.list_ids(f"from:{sender} -in:spam -in:trash newer_than:40d")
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
