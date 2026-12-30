"""Job F, step 3: make this week's Life in the Body draft as a Google Doc and print the post.

    python -m servers.workspace.body_doc

Reads the church Google Calendar and what steps 1 and 2 saved. The doc goes in a folder of
Phoebe's own, shared with one church address (drive.file: only files she made). A doc is made
once a week and never rewritten, so a person's edits are safe. Nothing is emailed.

Needs WORKSPACE_TOKEN_FILE, WORKSPACE_CONFIG_FILE, PHOEBE_STATE_DIR, BODY_SHARE_WITH.
"""
from __future__ import annotations

import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from servers.workspace import body_mail

from servers.workspace.client import GoogleClient, WorkspaceError
from servers.workspace.config import load_config
from servers.workspace.reading_doc import CHURCH_DOMAINS, FILES, FOLDER, Drive
from shared import body_text as text
from shared.cache import read_json

FOLDER_NAME = "Life in the Body drafts (Phoebe)"
ZONE = ZoneInfo("America/Denver")


def google_events(google: GoogleClient, calendar_id: str, now: datetime) -> list[dict]:
    end = now + timedelta(days=49)
    _, items = google.calendar_events(calendar_id, now.isoformat(timespec="seconds"),
                                      end.isoformat(timespec="seconds"), what="the church calendar", limit=250)
    found = []
    for item in items:
        name, start = (item.get("summary") or "").strip(), item.get("start") or {}
        if not name or item.get("status") == "cancelled" or item.get("visibility") in ("private", "confidential"):
            continue
        if start.get("date"):
            found.append({"name": name, "date": start["date"], "time": None})
        elif start.get("dateTime"):
            when = datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00")).astimezone(ZONE)
            found.append({"name": name, "date": when.date().isoformat(), "time": when.strftime("%H:%M")})
    return found


def send_date(today: date) -> date:
    """The Tuesday the email goes out: the draft is made the Monday before."""
    return today + timedelta(days=1 - today.weekday())


def _folder(drive: Drive) -> dict:
    folders = drive.find(role="body_folder")
    if folders:
        return folders[-1]
    return drive._send("POST", FILES, "making the folder", params={"fields": "id,webViewLink"},
                       json={"name": FOLDER_NAME, "mimeType": FOLDER, "appProperties": {"role": "body_folder"}})


def make(drive: Drive, today: date, events: list[dict], pco: dict, cfc: dict | None,
         problems: list[str], share_with: str) -> str:
    if not share_with.casefold().endswith(CHURCH_DOMAINS):
        raise WorkspaceError("BODY_SHARE_WITH must be a church address.")
    send = send_date(today)
    week = send.isoformat()
    head = f"*Life in the Body draft · for {text.day(week)}*"
    folder = _folder(drive)
    drive.ensure_shared(folder["id"], share_with)
    made = drive.find(role="body_draft", week=week)
    if made:
        return f"{head}\n<{made[0]['webViewLink']}|This week's doc> is already made."

    finance_week, cfc_week = send.day <= 7, 8 <= send.day <= 14
    html = text.doc_html(send, events, pco["sermon"], cfc_week=cfc_week, cfc=cfc, finance_week=finance_week)
    doc = drive.create_doc(f"Life in the Body {week}", folder["id"], html,
                           {"role": "body_draft", "week": week})
    lines = [head, f"I've started this week's email. <{doc['webViewLink']}|Open the draft> and fill in the [brackets]."]
    if finance_week:
        lines.append("Treasurer's monthly financial update is due for this one.")
    if cfc_week and not cfc:
        lines.append("I didn't find CFC's monthly email, so that section is blank.")
    lines.append("I can't see BAND, so please add anything from there.")
    lines += [f"⚠️ {p}." for p in problems]
    return "\n".join(lines)


def _watched(drive: Drive, post: str, now: datetime) -> bool:
    """Post it herself and watch for the ✅ that asks for a Mailchimp draft, when that is on."""
    week = send_date(now.date()).isoformat()
    state = os.environ.get("PHOEBE_STATE_DIR")
    try:
        docs = drive.find(role="body_draft", week=week)
    except RuntimeError:
        return False
    return bool(state) and body_mail.post_for_draft(post, docs[0] if docs else None, week, Path(state), now)


def main() -> int:
    try:
        now = datetime.now(ZONE)
        pco, reason = read_json("body_pco.json", what="Planning Center's details", rerun="servers.pco.body_facts")
        if pco is None:
            raise WorkspaceError(reason)
        saved, _ = read_json("body_cfc.json", what="CFC's email", rerun="servers.gmail.cfc")
        google = GoogleClient.from_env()
        problems = list(pco.get("problems") or [])
        try:
            events = google_events(google, load_config().calendar("church")[1], now)
        except RuntimeError as exc:
            events, problems = [], problems + [f"The Google calendar wasn't read ({exc})"]
        if not events and not pco["events"] and problems:
            raise WorkspaceError("neither calendar could be read")
        drive = Drive(google)
        post = make(drive, now.date(), text.merge(events, pco["events"]), pco,
                    (saved or {}).get("email"), problems, os.environ.get("BODY_SHARE_WITH", "").strip())
        if not _watched(drive, post, now):
            print(post)
    except Exception as exc:
        safe = isinstance(exc, RuntimeError)
        print(f"⚠️ The Life in the Body draft wasn't made: {exc if safe else type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
