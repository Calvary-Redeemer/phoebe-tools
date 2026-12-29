"""The Life in the Body doc becomes a Mailchimp draft when a person ✅s the post about it.

A volunteer fills the doc and ✅s Phoebe's post. A script with no AI in it copies the doc as it
then reads into a new draft campaign. It never sends: a person does that in Mailchimp. While the
doc still has [brackets] in it, she says so once and waits. Off unless
approvals.kinds.mail_draft is true.

    python -m servers.workspace.body_mail

Needs WORKSPACE_TOKEN_FILE, MAILCHIMP_ENV_FILE (key, audience, from name, reply-to),
PHOEBE_STATE_DIR, APPROVALS_CONFIG_FILE, SLACK_ENV_FILE.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from servers.workspace.client import GoogleClient
from servers.workspace.reading_doc import Drive
from shared import approvals
from shared.desk_slack import DeskSlack
from shared.mailchimp import Mailchimp
from shared.safe_text import scrub
from shared.secrets import require

KIND = "mail_draft"
YES = "white_check_mark"
OPEN_FOR = timedelta(days=6)
HOW = ("When the doc is ready, ✅ this post and I'll make the Mailchimp draft. "
       "I won't send it; you do that in Mailchimp.")


def folder(state: Path) -> Path:
    return state / "body_mail"


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


def remember(state: Path, channel: str, ts: str, doc: str, week: str, now: datetime) -> None:
    """One watched post a week; a newer post for the same week replaces the older one."""
    _save(folder(state) / f"{week}.json",
          {"channel": channel, "ts": ts, "doc": doc, "week": week, "expires": (now + OPEN_FOR).isoformat()})


def post_for_draft(post: str, doc: dict | None, week: str, state: Path, now: datetime, *,
                   slack: DeskSlack | None = None) -> bool:
    """With drafts turned on, Phoebe posts this herself so she can watch it for the ✅.
    False means it wasn't posted and the caller should print it as before."""
    try:
        config = approvals.load_config()
        if not config.allows(KIND) or not doc:
            return False
        ts = (slack or DeskSlack.from_env()).post(config.channel, scrub(f"{post}\n{HOW}"))
    except Exception:
        return False
    try:
        remember(state, config.channel, ts, doc["id"], week, now)
    except OSError:
        print("⚠️ I posted the draft link but can't watch it for a ✅.")
    return True


def unfilled(page: str) -> int:
    text = html.unescape(re.sub(r"(?s)<(style|script)\b.*?</\1>|<[^>]+>", "", page))
    return len(re.findall(r"\[[^\]]*\]", text))


def settings() -> dict[str, str]:
    return require(["MAILCHIMP_AUDIENCE_ID", "MAILCHIMP_FROM_NAME", "MAILCHIMP_REPLY_TO"],
                   file_var="MAILCHIMP_ENV_FILE")


def apply(state: Path, now: datetime, config: approvals.Config, slack: DeskSlack, drive_factory,
          chimp_factory, mail: dict | None = None) -> list[str]:
    """One pass over the watched posts. Returns problems that stopped a post being checked."""
    if not config.allows(KIND):
        return []
    problems = []
    for path in sorted(folder(state).glob("*.json")):
        try:
            item = json.loads(path.read_text())
            if datetime.fromisoformat(item["expires"]) <= now:
                path.unlink()
                continue
            post = (slack.thread(item["channel"], item["ts"]) or [{}])[0]
            by = [u for r in post.get("reactions") or [] if r.get("name") == YES for u in r.get("users") or []
                  if u != config.bot_user and (config.approvers is None or u in config.approvers)]
            if str(post.get("ts")) != item["ts"] or not by:
                continue
            page = drive_factory().export_html(item["doc"])
            blanks = unfilled(page)
            if blanks:
                if item.get("warned") != blanks:
                    slack.post(item["channel"], f"*Not yet*: the doc still has {blanks} part(s) in [brackets]. "
                                                "I'll make the draft once they're filled or removed.", item["ts"])
                    _save(path, {**item, "warned": blanks})
                continue
            values = mail or settings()
            week = date.fromisoformat(item["week"])
            # Removed before Mailchimp is asked: one ✅ makes one draft, even if this crashes.
            path.unlink()
            try:
                link = chimp_factory().make_draft(
                    values["MAILCHIMP_AUDIENCE_ID"], f"Life in the Body · {week:%B} {week.day}",
                    values["MAILCHIMP_FROM_NAME"], values["MAILCHIMP_REPLY_TO"], page)
                said = (f"*Draft made* (✅ from <@{by[0]}>): <{link}|check it and send it in Mailchimp>. "
                        "Later edits to the doc aren't copied over.")
            except RuntimeError as exc:
                _save(path, {**item, "failed": True})
                said = None if item.get("failed") else f"*No draft*: {exc} I'll keep trying."
            if said:
                slack.post(item["channel"], scrub(said), item["ts"])
        except Exception as exc:                       # one bad post must not block the others
            problems.append(str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)
    return problems


def main() -> int:
    state = Path(os.environ.get("PHOEBE_STATE_DIR", "/opt/data/phoebe-state"))
    try:
        if not any(folder(state).glob("*.json")):
            return 0
        problems = apply(state, datetime.now(timezone.utc), approvals.load_config(), DeskSlack.from_env(),
                         lambda: Drive(GoogleClient.from_env()), Mailchimp.from_env)
    except Exception as exc:
        problems = [str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__]
    if problems:
        print(problems[0], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
