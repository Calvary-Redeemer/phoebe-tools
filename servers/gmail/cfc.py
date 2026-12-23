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
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from servers.gmail.client import GmailClient
from servers.gmail.triage import read_message
from shared.cache import write_json

FILE = "body_cfc.json"
EXCERPT = 1500
_SENDER = re.compile(r"^[A-Za-z0-9._+-]*@?[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def latest(client: GmailClient, sender: str) -> dict | None:
    if not _SENDER.match(sender):
        raise ValueError("life_in_body.cfc_from should be an email address or a domain")
    ids = client.list_ids(f"from:{sender} newer_than:40d")
    if not ids:
        return None
    mail = read_message(client.message(ids[0]))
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
