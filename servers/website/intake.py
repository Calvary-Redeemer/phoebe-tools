"""Job H, step 2, in Hermes: propose what the folder holds, and report what was published.

    python -m servers.website.intake             post a new proposal or a result, else nothing
    python -m servers.website.intake --remind    also say what is still missing

Holds no password or token. Reads the manifest and results written by the phoebe-website
container and the heading written by servers/pco/website_heading.py. Whatever it prints is
posted to the channel. Needs PHOEBE_STATE_DIR and PCO_CONVENTIONS_FILE (approvals block).
"""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from shared import approvals, website

_FIELD_NAMES = {"slides_sunday": "the slides link on This Sunday", "slides_sermons": "the slides link on Sermons",
                "heading": "the questions heading", "questions": "the questions"}


def _safe(text: str) -> str:
    """Text from a file, shown in Slack: one line, no links or mentions, and nothing that reads
    as a proposal code. A code gets a non-breaking hyphen: it looks the same to a person, but
    the ✅ gate can't mistake this post for that proposal's."""
    text = re.sub(r"(?i)\bP-(?=[A-Z0-9]{4})", "P\u2011", " ".join(str(text).split()))
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_changes(manifest: dict, heading: dict | None) -> tuple[list[dict], list[str]]:
    """The old and new values for everything in the folder that the site doesn't show yet."""
    current = manifest.get("current") or {}
    changes, problems = [], []

    def change(field: str, old: str, new: str) -> None:
        changes.append({"system": website.SYSTEM, "field": field, "sunday": manifest["sunday"],
                        "old": old, "new": new})

    slides = manifest.get("slides")
    if slides:
        published = (manifest.get("published") or {}).get(slides["sha256"])
        for field in ("slides_sunday", "slides_sermons"):
            old = current.get(field) or ""
            if old and old != published:
                change(field, old, f"sha256:{slides['sha256']} {slides['name']}")
                changes[-1]["file_id"] = slides["id"]
                if slides.get("source_sha256"):     # shrunk: what the folder must still hold at publish
                    changes[-1]["source_sha256"] = slides["source_sha256"]
    questions = manifest.get("questions")
    if questions:
        if not heading or heading.get("sunday") != manifest["sunday"] or not heading.get("heading"):
            why = (heading or {}).get("problem") or "the plan wasn't read"
            problems.append(f"I can't post the questions yet: {why}.")
        else:
            old_heading, old_list = current.get("heading") or "", current.get("questions") or []
            same_heading = website.flat(old_heading) == website.flat(heading["heading"])
            same_list = [website.flat(q) for q in old_list] == [website.flat(q) for q in questions["items"]]
            if old_heading and not same_heading:
                change("heading", old_heading, heading["heading"])
            if old_list and not same_list:
                change("questions", json.dumps(old_list, ensure_ascii=False),
                       json.dumps(questions["items"], ensure_ascii=False))
    return changes, problems


def proposal_post(code: str, manifest: dict, changes: list[dict]) -> list[str]:
    sunday = date.fromisoformat(manifest["sunday"])
    fields = {c["field"]: c for c in changes}
    lines = [f"*Website · Sun {sunday:%b} {sunday.day}*"]
    if any(f.startswith("slides") for f in fields):
        slides = manifest["slides"]
        pages = f", {slides['pages']} pages" if slides.get("pages") else ""
        lines.append(f"Slides: <https://drive.google.com/file/d/{slides['id']}/view|{_safe(slides['name'])}>{pages}")
        if slides.get("source_sha256"):
            sizes = [f"{max(1, round(slides[k] / 1_000_000))} MB" for k in ("original_bytes", "bytes")]
            note = " Its pictures were recompressed, so check they still look right." if slides.get("recompressed") else ""
            lines.append(f"Too big for ChurchCo at {sizes[0]}, so I'll upload a {sizes[1]} copy.{note}")
    if "heading" in fields:
        lines.append(f"Heading: {_safe(fields['heading']['new'])}")
    if "questions" in fields:
        lines.extend(_safe(q) for q in json.loads(fields["questions"]["new"]))
    what = []
    if any(f.startswith("slides") for f in fields):
        what.append("slides")
    if "heading" in fields or "questions" in fields:
        what.append("questions")
    lines.append(f"✅ this post and I'll put the {' and '.join(what)} on the website. ({code})")
    return lines


def results(now: datetime) -> list[str]:
    """One post for each new result the container left, and the approval marked finished."""
    outbox, seen = website.state_dir() / "website" / "outbox", website.state_dir() / "website-job" / "reported"
    lines: list[str] = []
    for path in sorted(outbox.glob("*.json")) if outbox.is_dir() else []:
        marker = seen / path.name
        result = website.read_file(path)
        if marker.exists() or not result or result.get("status") == "started":
            continue
        code, made = result.get("code", path.stem), result.get("applied") or []
        approved = next((p for p in approvals.approved_for(website.SYSTEM, now) if p["code"] == code), None)
        names = ", ".join(_FIELD_NAMES.get(c.get("field"), "?") for c in made)
        problems = [_safe(p) for p in result.get("problems") or []]
        who = (approved or {}).get("approved", {}).get("by")
        by = f", ✅ from <@{who}>" if who else ""
        if code == "canary":
            lines.append("⚠️ Website check: " + " ".join(problems))
        elif problems:
            lines.append(f"⚠️ Website ({code}{by}): " + " ".join(problems))
            lines.append(f"Changed: {names or 'nothing'}.")
            lines.extend(f"Before, {_FIELD_NAMES.get(c.get('field'), '?')} was: {_safe(c.get('old', ''))}" for c in made)
        else:
            lines.append(f"*Done* ({code}{by}): the website now has new content for {names}.")
        if approved:
            approvals.finish(approved, {"applied": made, "skipped": [], "problems": result.get("problems") or [],
                                        "upload_failed": bool(result.get("upload_failed"))}, now)
        website.write_file(marker, {"at": now.isoformat(timespec="seconds")})
        if code == "canary":                      # the next failed check is news again
            marker.unlink()
            path.unlink()
    return lines


def _already(changes: list[dict], now: datetime) -> bool:
    """Is this exact change already waiting, approved, or done? Then there is nothing new to say."""
    if any(p.get("changes") == changes for p in approvals.waiting(now)):
        return True
    if any(p.get("changes") == changes for p in approvals.approved_for(website.SYSTEM, now)):
        return True
    # A change that failed partway or not at all is offered again, for a fresh ✅.
    for path in (website.state_dir() / "approvals" / "done").glob("P-*.json"):
        proposal = website.read_file(path) or {}
        outcome = proposal.get("done") or {}
        complete = not outcome.get("problems") or len(outcome.get("applied") or []) == len(changes)
        if proposal.get("changes") == changes and complete:
            return True
    return False


def _upload_failed(changes: list[dict]) -> list[dict]:
    """The slides changes whose file already failed to upload. A replaced file is a new change."""
    def key(change):
        return change.get("field"), change.get("new"), change.get("file_id")

    failed = set()
    for path in (website.state_dir() / "approvals" / "done").glob("P-*.json"):
        proposal = website.read_file(path) or {}
        if (proposal.get("done") or {}).get("upload_failed"):
            made = {key(c) for c in proposal["done"].get("applied") or []}
            failed |= {key(c) for c in proposal.get("changes") or [] if c.get("field", "").startswith("slides")} - made
    return [c for c in changes if key(c) in failed]


def intake(now: datetime, config: approvals.Config, remind: bool = False) -> list[str]:
    if not config.allows(website.KIND):
        return []
    root = website.state_dir()
    manifest = website.read_file(root / "website" / "inbox" / "manifest.json")
    sunday = website.coming_sunday(now).isoformat()
    if not manifest or manifest.get("sunday") != sunday:
        return ["⚠️ Website: I haven't been able to look in the Sermon Website Uploads folder this week."] if remind else []
    heading = website.read_file(root / "website-job" / "heading.json")
    checked = datetime.fromisoformat(manifest["checked_at"])
    if remind and now - checked > timedelta(hours=2):
        return [f"⚠️ Website: I haven't been able to look in the folder since {checked.astimezone(website.ZONE):%a %H:%M}."]
    changes, problems = build_changes(manifest, heading)
    failed = _upload_failed(changes)
    if failed:
        changes = [c for c in changes if c not in failed]
        problems.append(f"{manifest['slides']['name']} didn't upload, so I won't offer it again. "
                        "Put a new export in the folder to try again.")
    lines: list[str] = []
    stale = approvals.withdraw(website.KIND, changes, now)
    if stale and not changes:
        lines.append(f"Website: what's in the folder changed, so a ✅ on {', '.join(stale)} no longer does anything.")
    if changes and not _already(changes, now):
        code = approvals.propose(website.KIND, f"website {sunday}", changes, "website", now, config)
        if code:
            lines.extend(proposal_post(code, manifest, changes))

    # Problems are said once; a reminder says them and what is missing again.
    problems = [_safe(p) for p in [*(manifest.get("problems") or []), *problems]]
    missing = [name for name in ("slides", "questions")                # a refused file is there: its
               if not manifest.get(name) and name not in (manifest.get("refused") or [])]  # problem says why
    said = root / "website-job" / "said.json"
    before = (website.read_file(said) or {}).get("problems")
    if remind and missing:
        lines.append(f"Website: nothing yet in Sermon Website Uploads for Sunday's {' or '.join(missing)}. "
                     "Last week's stays on the site.")
    if problems and (remind or problems != before):
        lines.extend(f"⚠️ Website: {p}" for p in problems)
    website.write_file(said, {"problems": problems})
    return lines


def prune_silent_runs(now: datetime, root: Path) -> None:
    """Hermes saves a file for every run, silent ones too; drop this job's day-old silent ones."""
    for path in root.glob("*/*.md"):
        try:
            info = path.stat()
            if info.st_mtime < now.timestamp() - 86400 and info.st_size <= 400:
                text = path.read_text()
                if text.startswith("# Cron Job: website") and "silent" in text.lower():
                    path.unlink()
        except (OSError, UnicodeDecodeError):
            continue


def main(argv: list[str]) -> int:
    try:
        now = datetime.now(timezone.utc)
        lines = results(now) + intake(now, approvals.load_config(), remind="--remind" in argv)
        prune_silent_runs(now, Path("/opt/data/cron/output"))
        if lines:
            print("\n".join(lines))
    except Exception as exc:
        print(f"{type(exc).__name__}: {_safe(exc)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
