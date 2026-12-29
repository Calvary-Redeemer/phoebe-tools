"""The ✅ gate: a change Phoebe proposes is made only after a person approves it in Slack.

How it works, start to finish:

1. A scheduled check (the Sunday readiness check, the SermonAudio listing check) finds
   something it knows exactly how to fix. It calls `propose`, which saves the change, old
   value and new value, as a small file and returns a short code such as P-7K2D. The check's
   Slack post ends with "✅ this post and I'll …  (P-7K2D)".
2. Every few minutes a script with no AI in it asks Slack for the channel's recent messages
   (shared/slack_read.py) and calls `find_approvals`: a proposal is approved when a person
   has put a ✅ on the check's own post, meaning Phoebe's first message carrying the code
   after a check made or renewed the proposal. Anything that repeats the code later, a
   chat reply from Phoebe included, doesn't count.
3. The step that holds that system's credentials reads the approved file and makes the
   change, checking first that the old value is still there, and reads it back.

What that buys:
- The ✅ only says yes to a code. What gets changed is the saved file, written by the
  check's code, so nothing typed in Slack, an email, or a chat can alter it.
- Phoebe's own bot user can never approve. Anyone else in the channel can (or only the
  people listed under approvals.approvers, if that is ever narrowed).
- A proposal is applied once, and never after it expires (72 hours unless changed).
- approvals.enabled: false turns the whole gate off: nothing is proposed, nothing applied.

Files, under $PHOEBE_STATE_DIR/approvals/ (on the NAS: /opt/data/phoebe-state/approvals/):
    open/P-7K2D.json       waiting for a ✅
    approved/P-7K2D.json   a person approved it; not applied yet
    done/P-7K2D.json       applied, with what happened
    closed/P-7K2D.json     expired, or replaced by a newer proposal for the same thing
    ledger.json            one entry per change made

Settings: the `approvals:` block of conventions.yaml (see config/conventions.example.yaml).
No proposal ever holds a person's contact details; song and sermon titles are public.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

import yaml

STATE_DIR_VAR = "PHOEBE_STATE_DIR"
CONFIG_VARS = ("APPROVALS_CONFIG_FILE", "PCO_CONVENTIONS_FILE")
DIR, LEDGER = "approvals", "ledger.json"
OPEN, APPROVED, DONE, CLOSED = "open", "approved", "done", "closed"
CHECK_MARK = "white_check_mark"                     # Slack's name for ✅
KINDS = {"song_quotes": "pco", "listing_add_passage": "sermonaudio",     # kind of change -> the system it changes
         "youtube_video": "youtube"}
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no 0/O or 1/I, so a code reads clearly
_CODE = re.compile(r"^P-[A-HJ-NP-Z2-9]{4}$")
_SLACK_ID = re.compile(r"^[UWB][A-Z0-9]{6,}$")
# A check's post lands this soon after the time the check recorded (the early side is clock drift).
_POST_EARLY, _POST_LATE = timedelta(minutes=2), timedelta(minutes=15)
KINDS["website_sermon"] = "churchco"     # Job H: servers/churchco, run in its own container
KINDS["info_mail"] = "gmail"             # info@ replies and forwards: servers/gmail/desk.py
KINDS["member_date"] = "pco"             # join and end dates: servers/pco/people_dates.py
KINDS["plan_details"] = "pco"            # blank sermon and reading items: servers/pco/approved.py
KINDS["mail_draft"] = "mailchimp"        # a draft only, never sent: servers/workspace/body_mail.py


class ApprovalError(RuntimeError):
    """The gate can't do what was asked, and why. Message is safe to show in Slack."""


@dataclass(frozen=True)
class Config:
    enabled: bool = False
    channel: str = ""
    bot_user: str = ""                       # Phoebe's own Slack user ID: her posts, and never an approver
    bot_id: str = ""                         # Phoebe's Slack bot ID, a second way her posts are marked
    approvers: tuple[str, ...] | None = None     # None: anyone in the channel
    expires_hours: int = 72
    kinds: dict[str, bool] = field(default_factory=dict)

    def allows(self, kind: str) -> bool:
        return self.enabled and self.kinds.get(kind) is True


def parse_config(raw: dict | None) -> Config:
    """The `approvals:` block. Missing altogether means the gate is off."""
    if raw is None:
        return Config()
    if not isinstance(raw, dict):
        raise ApprovalError("approvals in conventions.yaml should be a mapping of settings.")
    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ApprovalError("approvals.enabled should be true or false.")
    channel, bot_user, bot_id = (str(raw.get(k) or "").strip() for k in ("channel", "bot_user", "bot_id"))
    approvers = raw.get("approvers", "channel")
    if approvers in ("channel", None):
        allowed = None
    elif isinstance(approvers, list) and approvers and all(_SLACK_ID.match(str(a)) for a in approvers):
        allowed = tuple(str(a) for a in approvers)
    else:
        raise ApprovalError("approvals.approvers should be the word channel, or a list of Slack member IDs.")
    hours = raw.get("expires_hours", 72)
    if not isinstance(hours, int) or isinstance(hours, bool) or not 1 <= hours <= 24 * 14:
        raise ApprovalError("approvals.expires_hours should be a whole number of hours, 1 to 336.")
    kinds = raw.get("kinds") or {}
    if not isinstance(kinds, dict) or any(not isinstance(v, bool) for v in kinds.values()):
        raise ApprovalError("approvals.kinds should map each kind of change to true or false.")
    unknown = sorted(set(kinds) - set(KINDS))
    if unknown:
        raise ApprovalError(f"approvals.kinds names {', '.join(unknown)}, which Phoebe doesn't know how to make.")
    if enabled:
        if not channel or not _SLACK_ID.match(bot_user):
            raise ApprovalError("approvals.enabled is true, so approvals.channel and approvals.bot_user "
                                "(Phoebe's Slack user ID) are both needed.")
        if allowed and bot_user in allowed:
            raise ApprovalError("Phoebe's own bot user is listed under approvals.approvers; she can never approve.")
    return Config(enabled=enabled, channel=channel, bot_user=bot_user, bot_id=bot_id, approvers=allowed,
                  expires_hours=hours, kinds={str(k): v for k, v in kinds.items()})


def load_config(path: str | os.PathLike | None = None) -> Config:
    """Read the approvals block from conventions.yaml. No file named, or no block: the gate is off."""
    path = path or next((os.environ[v] for v in CONFIG_VARS if os.environ.get(v)), None)
    if not path:
        return Config()
    try:
        raw = yaml.safe_load(Path(path).read_text())
    except OSError as exc:
        raise ApprovalError(f"Could not read the approvals settings ({type(exc).__name__}).") from exc
    except yaml.YAMLError as exc:
        raise ApprovalError("conventions.yaml is not valid YAML, so the approvals settings can't be read.") from exc
    return parse_config((raw or {}).get("approvals") if isinstance(raw, dict) else None)


# ---- the files ----

def _dir(sub: str | None = None) -> Path:
    state = os.environ.get(STATE_DIR_VAR)
    if not state:
        raise ApprovalError(f"{STATE_DIR_VAR} is not set, so there is nowhere to keep proposals.")
    return Path(state) / DIR / sub if sub else Path(state) / DIR


def _write(path: Path, data) -> None:
    """Atomically: a reader sees the old file or the new one, never half of one."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".approval-", suffix=".tmp")
        with os.fdopen(fd, "w") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except OSError as exc:
        raise ApprovalError(f"Could not save {path.name} ({type(exc).__name__}).") from exc


def _load(sub: str) -> list[dict]:
    """Every proposal in one folder, oldest first. A file that can't be read stops everything:
    guessing at a damaged proposal is how a change gets made twice or made wrong."""
    folder = _dir(sub)
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("P-*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise ApprovalError(f"The proposal file {sub}/{path.name} couldn't be read. Nothing was changed.") from exc
        if not isinstance(data, dict) or data.get("code") != path.stem or not _CODE.match(path.stem):
            raise ApprovalError(f"The proposal file {sub}/{path.name} isn't a proposal. Nothing was changed.")
        found.append(data)
    return sorted(found, key=lambda p: str(p.get("made")))


def _move(proposal: dict, source: str, target: str, **extra) -> dict:
    moved = {**proposal, **extra}
    _write(_dir(target) / f"{proposal['code']}.json", moved)
    try:
        (_dir(source) / f"{proposal['code']}.json").unlink()
    except FileNotFoundError:
        pass
    return moved


def _when(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text))
    except ValueError:
        return None


def expire(now: datetime) -> list[dict]:
    """Close every proposal whose time is up, approved or not. Returns the ones closed."""
    closed = []
    for sub in (OPEN, APPROVED):
        for proposal in _load(sub):
            until = _when(proposal.get("expires"))
            if until is None or until <= now:
                closed.append(_move(proposal, sub, CLOSED, closed={"why": "expired", "at": now.isoformat(timespec="seconds")}))
    return closed


def _new_code() -> str:
    taken = {p.stem for sub in (OPEN, APPROVED, DONE, CLOSED) for p in _dir(sub).glob("P-*.json")}
    for _ in range(200):
        code = "P-" + "".join(secrets.choice(_ALPHABET) for _ in range(4))
        if code not in taken:
            return code
    raise ApprovalError("Could not make a new proposal code.")


def _check_changes(kind: str, changes: list[dict]) -> None:
    system = KINDS.get(kind)
    if system is None:
        raise ApprovalError(f"\"{kind}\" is not a kind of change Phoebe makes.")
    if not isinstance(changes, list) or not 1 <= len(changes) <= 25:
        raise ApprovalError("A proposal holds between 1 and 25 changes.")
    for change in changes:
        if (not isinstance(change, dict) or change.get("system") != system
                or not isinstance(change.get("old"), str) or not isinstance(change.get("new"), str)
                or not change["new"].strip() or change["old"] == change["new"]):
            raise ApprovalError(f"A {kind} proposal has a change that isn't an old value and a new one for {system}.")


def propose(kind: str, about: str, changes: list[dict], made_by: str, now: datetime, config: Config) -> str | None:
    """Save a proposed change and return its code, or None when the gate is off for this kind.

    Asking again for exactly the same changes (Wednesday's check, then Friday's) returns the
    same code with a fresh expiry, so a ✅ on either post counts. Asking for different changes
    about the same thing closes the older proposal: its code stops working.
    """
    if not config.allows(kind):
        return None
    _check_changes(kind, changes)
    expire(now)
    until = (now + timedelta(hours=config.expires_hours)).isoformat(timespec="seconds")
    for existing in _load(OPEN):
        if existing.get("kind") != kind:
            continue
        if existing.get("changes") == changes:
            _write(_dir(OPEN) / f"{existing['code']}.json", {
                **existing, "expires": until,
                "proposed_at": [*_proposed_at(existing), now.isoformat(timespec="seconds")]})
            return existing["code"]
        if existing.get("about") == about:
            _move(existing, OPEN, CLOSED, closed={"why": "replaced", "at": now.isoformat(timespec="seconds")})
    code = _new_code()
    _write(_dir(OPEN) / f"{code}.json", {
        "code": code, "kind": kind, "system": KINDS[kind], "about": about, "made_by": made_by,
        "made": now.isoformat(timespec="seconds"), "proposed_at": [now.isoformat(timespec="seconds")],
        "expires": until, "changes": changes})
    return code


def waiting(now: datetime) -> list[dict]:
    """Proposals still waiting for a ✅, after closing any whose time is up."""
    expire(now)
    return _load(OPEN)


def withdraw(kind: str, keep: list[dict], now: datetime) -> list[str]:
    """Close waiting proposals of one kind whose changes are no longer `keep`, so a ✅ on the
    old post does nothing. Returns the codes closed."""
    stale = [p for p in waiting(now) if p.get("kind") == kind and p.get("changes") != keep]
    for proposal in stale:
        _move(proposal, OPEN, CLOSED, closed={"why": "withdrawn", "at": now.isoformat(timespec="seconds")})
    return [p["code"] for p in stale]


def anything_pending() -> bool:
    """Is there any proposal waiting or approved? Cheap: the every-5-minutes run asks this first."""
    try:
        return any(any(_dir(sub).glob("P-*.json")) for sub in (OPEN, APPROVED))
    except ApprovalError:
        return False


# ---- step 2: who approved ----

def _is_phoebes(message: dict, config: Config) -> bool:
    return bool(config.bot_user and message.get("user") == config.bot_user) or bool(
        config.bot_id and message.get("bot_id") == config.bot_id)


def _carries(message: dict, code: str) -> bool:
    text = str(message.get("text") or "") + json.dumps(message.get("blocks") or [], ensure_ascii=False)
    return f"({code})" in text


def _proposed_at(proposal: dict) -> list[str]:
    """Each time a check made or renewed this proposal, and so posted it."""
    return list(proposal.get("proposed_at") or [proposal.get("made")])


def _check_posts(proposal: dict, mine: list[dict]) -> list[dict]:
    """The messages a ✅ counts on: for each time a check proposed this, the first of
    Phoebe's messages carrying the code just afterwards. `mine` is oldest first."""
    carrying = [m for m in mine if _carries(m, proposal.get("code", ""))]
    posts: list[dict] = []
    for run in filter(None, map(_when, _proposed_at(proposal))):
        start, end = (run - _POST_EARLY).timestamp(), (run + _POST_LATE).timestamp()
        first = next((m for m in carrying if start <= float(m.get("ts") or 0) <= end), None)
        if first is not None and first not in posts:
            posts.append(first)
    return posts


def find_approvals(proposals: list[dict], messages: list[dict], config: Config,
                   full_reactions: Callable[[str], list[dict]] | None = None) -> dict[str, dict]:
    """Which waiting proposals a person has approved: {code: {"by": user ID, "message_ts": …}}.

    A proposal is approved when the check's own post (see `_check_posts`) carries its code in
    brackets and a ✅ on that post came from someone other than Phoebe (and, if approvers is a list, from
    someone on it). A person's message that quotes the code counts for nothing. When Slack has
    shortened the list of who reacted, `full_reactions(ts)` fetches the whole list.
    """
    approved: dict[str, dict] = {}
    mine = sorted((m for m in messages if _is_phoebes(m, config)), key=lambda m: float(m.get("ts") or 0))
    for proposal in proposals:
        code = proposal.get("code", "")
        for message in _check_posts(proposal, mine):
            if code in approved:
                break
            reactions = message.get("reactions") or []
            if full_reactions and any(r.get("name") == CHECK_MARK and r.get("count", 0) > len(r.get("users") or [])
                                      for r in reactions):
                reactions = full_reactions(str(message.get("ts")))
            for reaction in reactions:
                if reaction.get("name") != CHECK_MARK:
                    continue
                people = [u for u in reaction.get("users") or [] if u != config.bot_user
                          and (config.approvers is None or u in config.approvers)]
                if people:
                    approved[code] = {"by": people[0], "message_ts": str(message.get("ts"))}
                    break
    return approved


def record_approvals(reader, now: datetime, config: Config) -> list[str]:
    """Step 2 in one call: ask Slack, and mark every waiting proposal a person has approved.

    `reader` is a shared.slack_read.SlackReader (anything with history and reactions). Nothing
    is asked of Slack when the gate is off or nothing is waiting. Returns the codes approved."""
    if not config.enabled:
        return []
    pending = waiting(now)
    if not pending:
        return []
    since = (min((_when(p.get("made")) or now) for p in pending) - _POST_EARLY).timestamp()
    messages = reader.history(config.channel, since)
    found = find_approvals(pending, messages, config, lambda ts: reader.reactions(config.channel, ts))
    for proposal in pending:
        if proposal["code"] in found:
            approve(proposal, found[proposal["code"]]["by"], found[proposal["code"]]["message_ts"], now)
    return sorted(found)


def approve(proposal: dict, by: str, message_ts: str, now: datetime) -> dict:
    """Record that a person approved a waiting proposal. The steps that make changes read this."""
    return _move(proposal, OPEN, APPROVED,
                 approved={"by": by, "message_ts": message_ts, "at": now.isoformat(timespec="seconds")})


# ---- step 3: the system's own step applies it ----

def approved_for(system: str, now: datetime) -> list[dict]:
    """Approved proposals for one system, after closing any whose time is up."""
    expire(now)
    return [p for p in _load(APPROVED) if p.get("system") == system and KINDS.get(p.get("kind")) == system]


def read_ledger() -> list[dict]:
    path = _dir() / LEDGER
    if not path.exists():
        return []
    try:
        entries = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ApprovalError("The record of approved changes couldn't be read. Nothing was changed.") from exc
    if not isinstance(entries, list):
        raise ApprovalError("The record of approved changes isn't a list. Nothing was changed.")
    return entries


def finish(proposal: dict, outcome: dict, now: datetime) -> dict:
    """Record what happened to an approved proposal. `outcome` has applied (the changes made),
    skipped and problems (sentences). Each change made is added to the ledger."""
    at = now.isoformat(timespec="seconds")
    made = [{"at": at, "code": proposal["code"], "kind": proposal.get("kind"),
             "by": (proposal.get("approved") or {}).get("by"),
             **{k: v for k, v in change.items()}} for change in outcome.get("applied") or []]
    if made:
        _write(_dir() / LEDGER, read_ledger() + made)
    return _move(proposal, APPROVED, DONE, done={"at": at, **outcome})
