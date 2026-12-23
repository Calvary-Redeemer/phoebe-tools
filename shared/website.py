"""The website job (Job H): the rules shared by its two sides. Standard library only.

The work is split so that no one part holds everything:

  phoebe-website container  holds the ChurchCo login and the Drive key. It downloads the
                            week's files into website/inbox/, reads the public pages, and
                            publishes an approved change. It can read approvals/approved/
                            and cannot write there.
  Hermes (script job)       holds neither. It reads the manifest the container wrote, saves a
                            proposal for the ✅ gate, and posts what the container reports.

Files under $PHOEBE_STATE_DIR:
    website/inbox/manifest.json     what is in the folder and what the site shows now
    website/inbox/<sunday>/*.pdf    the slides, named by their hash
    website/outbox/<code>.json      what publishing did
    website-job/                    Hermes's own notes (the heading, what was posted)
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

KIND, SYSTEM = "website_sermon", "churchco"
ZONE = ZoneInfo("America/Denver")
PAGE_TITLE = "Sermon Application Questions"
MAX_QUESTIONS, MAX_QUESTION_LENGTH = 12, 700
MAX_SLIDES_BYTES = 25 * 1024 * 1024
_DATED = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\b")
_NUMBERED = re.compile(r"^\s*(\d{1,2})\s*[.)]\s+(.*)$")
_QUESTION_TYPES = (".docx", ".txt", ".pdf")
GOOGLE_DOC = "application/vnd.google-apps.document"


def coming_sunday(now: datetime) -> date:
    """Today if it is Sunday in Mountain time, otherwise the next one."""
    today = now.astimezone(ZONE).date()
    return today + timedelta(days=(6 - today.weekday()) % 7)


def match_files(files: list[dict], sunday: date) -> tuple[dict, list[str]]:
    """Pick this Sunday's slides and questions from a folder listing.

    `files` are Drive records (id, name, mimeType, createdTime, modifiedTime). A date at the
    start of a name decides which Sunday a file is for. A file with no date counts for the
    coming Sunday if it was added after noon on the Sunday before. Two files of one sort
    with different names: neither is used. Returns ({"slides": record or None, "questions":
    record or None}, problems). Each picked record gains "matched_by".
    """
    cutoff = datetime.combine(sunday - timedelta(days=7), time(12), ZONE)
    found: dict[str, list[dict]] = {"slides": [], "questions": []}
    for record in files:
        name = str(record.get("name") or "")
        dated = _DATED.match(name)
        if dated:
            if dated.group(1) != sunday.isoformat():
                continue
            how = "name"
        else:
            try:
                created = datetime.fromisoformat(str(record.get("createdTime")).replace("Z", "+00:00"))
            except ValueError:
                continue
            if created < cutoff:
                continue
            how = "upload time"
        lower = name.casefold()
        is_pdf = lower.endswith(".pdf") or record.get("mimeType") == "application/pdf"
        if "question" in lower:
            if record.get("mimeType") == GOOGLE_DOC or lower.endswith(_QUESTION_TYPES):
                found["questions"].append({**record, "matched_by": how})
        elif is_pdf:
            found["slides"].append({**record, "matched_by": how})
    picked, problems = {}, []
    for sort, records in found.items():
        names = sorted({str(r.get("name")).casefold() for r in records})
        if len(names) > 1:
            listed = ", ".join(sorted(str(r.get("name")) for r in records))
            problems.append(f"There is more than one {sort} file ({listed}), so I used neither. Keep one.")
            picked[sort] = None
        else:
            picked[sort] = max(records, key=lambda r: str(r.get("modifiedTime")), default=None)
    return picked, problems


def parse_questions(lines: list[tuple[str, bool]]) -> list[str]:
    """Numbered questions from a document's lines, renumbered "1. …".

    Each line is (text, is_list_item); Word keeps list numbers outside the text, so a list
    item counts as numbered. Lines before the first question are headings and are skipped.
    A following unnumbered line continues the question above. Raises ValueError when there is
    nothing numbered or something is far too long, rather than publish a guess.
    """
    questions: list[str] = []
    for text, is_item in lines:
        text = " ".join(str(text).split())
        if not text:
            continue
        numbered = _NUMBERED.match(text)
        if numbered:
            questions.append(numbered.group(2).strip())
        elif is_item:
            questions.append(text)
        elif questions:
            questions[-1] = f"{questions[-1]} {text}"
    if not questions:
        raise ValueError("no numbered questions were found")
    if len(questions) > MAX_QUESTIONS or any(not q or len(q) > MAX_QUESTION_LENGTH for q in questions):
        raise ValueError("the questions don't look like a short numbered list")
    return [f"{n}. {q}" for n, q in enumerate(questions, 1)]


def heading_for(passage: str, title: str) -> str:
    """The line under the questions page's title: Isaiah 11.1-16: "The Reign of …"."""
    return f"{passage.strip()}: \"{title.strip().strip(chr(34))}\""


def flat(text: str | None) -> str:
    """For comparing what two pages show: spacing and non-breaking spaces don't count."""
    return " ".join(str(text or "").replace("\xa0", " ").split())


# ---- files ----

def state_dir() -> Path:
    state = os.environ.get("PHOEBE_STATE_DIR")
    if not state:
        raise RuntimeError("PHOEBE_STATE_DIR is not set.")
    return Path(state)


def read_file(path: Path) -> dict | None:
    """A saved JSON object, None if there isn't one. A damaged file raises."""
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise RuntimeError(f"{path.name} isn't what was expected.")
    return data


def write_file(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".website-", suffix=".tmp")
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)
