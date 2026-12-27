"""The phoebe-website container's loop (Job H).

    python -m servers.churchco.worker           run
    python -m servers.churchco.worker --check   open all three editors, change nothing, report

Every minute it publishes anything a person approved. Every ten minutes, Thursday to Sunday
9:00, it reads the Drive folder and the public pages and writes the manifest. Wednesdays it
runs the check. It posts nothing itself: servers/website/intake.py does.

Nothing is published unless approvals.kinds.website_sermon is on in conventions.yaml, or
unless the Drive folder still holds what was approved.

Environment: PHOEBE_STATE_DIR, APPROVALS_CONFIG_FILE (conventions.yaml, read only; without
it nothing is published), WEBSITE_SECRETS_DIR (churchco.env, drive-sa.json, session.json),
optionally WEBSITE_FOLDER_ID and WEBSITE_PAGES_FILE.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

from servers.churchco import drive as drive_module
from servers.churchco.site import LayoutChanged, Site
from shared import approvals, website
from shared.secrets import load_env_file

PAGES_FILE = Path(__file__).with_name("pages.yaml")


def settings() -> dict:
    return yaml.safe_load(Path(os.environ.get("WEBSITE_PAGES_FILE") or PAGES_FILE).read_text())


def secrets_dir() -> Path:
    return Path(os.environ.get("WEBSITE_SECRETS_DIR", "/opt/website-secrets"))


def box(name: str) -> Path:
    return website.state_dir() / "website" / name


@contextmanager
def browser_site(signed_in: bool):
    """A fresh browser. Only the editor's browser loads or keeps the signed-in session."""
    from playwright.sync_api import sync_playwright
    session = secrets_dir() / "session.json"
    creds = load_env_file(secrets_dir() / "churchco.env") if signed_in else {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            context = browser.new_context(
                viewport={"width": 1400, "height": 1000},
                storage_state=str(session) if signed_in and session.exists() else None)
            yield Site(context.new_page(), settings(), creds.get("CHURCHCO_EMAIL", ""),
                       creds.get("CHURCHCO_PASSWORD", ""))
            if signed_in:
                context.storage_state(path=str(session))
                session.chmod(0o600)
        finally:
            browser.close()


# ---- the folder ----

def _published() -> dict[str, str]:
    """{hash: address} for slides this worker has put on the site."""
    return website.read_file(box("published.json")) or {}


def _version(record: dict) -> list:
    return [record.get("modifiedTime"), record.get("size")]


def _shrunk_before(record: dict) -> dict | None:
    """Last time's entry, if it was shrunk from this same version of the file. It saves
    downloading and shrinking a large file every ten minutes."""
    slides = (website.read_file(box("inbox") / "manifest.json") or {}).get("slides") or {}
    if not record.get("modifiedTime") or not slides.get("source_sha256") or slides.get("id") != record["id"] \
            or slides.get("version") != _version(record) or slides.get("name") != record["name"] \
            or not (box("inbox") / slides["file"]).is_file() \
            or hashlib.sha256((box("inbox") / slides["file"]).read_bytes()).hexdigest() != slides.get("sha256"):
        return None
    return slides


def _prepare_slides(record: dict, drive, sunday: date, problems: list[str]) -> dict | None:
    """Download the slides, shrink a copy if ChurchCo would refuse it, and save what to publish.
    None, with the reason added to `problems`, if there is nothing that can be published."""
    name, kept = record["name"], "so last week's slides stay on the site"
    limit, source_limit = website.MAX_SLIDES_BYTES, website.MAX_SOURCE_BYTES
    data = drive.download(record) if int(record.get("size") or 0) <= source_limit else None
    size = max(int(record.get("size") or 0), len(data or b""))
    if size > source_limit:
        problems.append(f"{name} is {-(-size // 1048576)} MB, more than the {source_limit // 1048576} MB I can "
                        f"shrink, {kept}. A smaller export in its place will be picked up.")
        return None
    if not data.startswith(b"%PDF"):
        problems.append(f"{name} isn't a PDF, {kept}.")
        return None
    extra = {}
    if size > website.SHRINK_OVER_BYTES:
        try:
            from servers.churchco import shrink
            smaller = shrink.shrink(data, website.SHRINK_OVER_BYTES)
        except Exception as exc:
            print(f"shrink: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            smaller = None
        if smaller:
            extra = {"source_sha256": hashlib.sha256(data).hexdigest(), "version": _version(record),
                     "original_bytes": size, "bytes": len(smaller[0]), "recompressed": smaller[1]}
            data = smaller[0]
        elif size > limit:
            problems.append(f"{name} is {-(-size // 1048576)} MB and I couldn't get it under ChurchCo's "
                            f"{limit // 1048576} MB limit, {kept}. A smaller export in its place will be picked up.")
            return None
    digest = hashlib.sha256(data).hexdigest()
    target = box("inbox") / sunday.isoformat() / f"{sunday.isoformat()}-slides-{digest[:8]}.pdf"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"id": record["id"], "name": name, "sha256": digest, "file": str(target.relative_to(box("inbox"))),
            "pages": drive_module.pdf_pages(data), **extra}


def fetch(drive, site: Site, now: datetime) -> dict:
    """Download this Sunday's files and write the manifest."""
    sunday = website.coming_sunday(now)
    picked, problems = website.match_files(drive.files(), sunday)
    manifest = {"checked_at": now.isoformat(timespec="seconds"), "sunday": sunday.isoformat(),
                "slides": None, "questions": None, "refused": [], "problems": problems, "published": _published()}
    record = picked["slides"]
    if record:
        manifest["slides"] = _shrunk_before(record) or _prepare_slides(record, drive, sunday, problems)
        if not manifest["slides"]:
            manifest["refused"].append("slides")
    record = picked["questions"]
    if record:
        try:
            items = website.parse_questions(drive_module.question_lines(record, drive.download(record)))
        except drive_module.DriveError:
            raise
        except Exception as exc:
            manifest["refused"].append("questions")
            problems.append(f"I couldn't read the questions in {record['name']}: {exc}.")
        else:
            manifest["questions"] = {"id": record["id"], "name": record["name"], "items": items}
    manifest["current"] = site.current()
    website.write_file(box("inbox") / "manifest.json", manifest)
    return manifest


# ---- publishing ----

def _refusal(proposal: dict, now: datetime) -> str | None:
    """Why an approved file must not be published, or None."""
    changes = proposal.get("changes") or []
    fields = [c.get("field") for c in changes]
    if proposal.get("kind") != website.KIND or not changes or len(set(fields)) != len(fields) \
            or not set(fields) <= {"slides_sunday", "slides_sermons", "heading", "questions"} \
            or not (proposal.get("approved") or {}).get("by"):
        return "the approved file isn't a website change."
    try:
        if datetime.fromisoformat(proposal["expires"]) <= now:
            return "the approval is too old."
        if date.fromisoformat(changes[0]["sunday"]) < now.astimezone(website.ZONE).date():
            return "that Sunday has passed."
    except (KeyError, ValueError, TypeError):
        return "the approved file has no usable date."
    return None


def switch_on() -> bool:
    """The off switch, read fresh each time. Anything unreadable or out of date means off."""
    path = os.environ.get("APPROVALS_CONFIG_FILE")
    try:
        if not path or switch_replaced():
            return False
        return approvals.load_config(path).allows(website.KIND)
    except (OSError, approvals.ApprovalError):
        return False


def switch_replaced() -> bool:
    """Was conventions.yaml saved as a new file since the container mounted it? The mount then
    still shows the old one, which has no name left (no links)."""
    path = os.environ.get("APPROVALS_CONFIG_FILE")
    return bool(path) and os.path.exists(path) and os.stat(path).st_nlink == 0


def _made_from(original: bytes, approved: set[str]) -> bool:
    """Is the approved file the folder's file, or the copy shrunk from it? The shrink is done
    again here: the inbox and the proposal are outside this container's control, Drive isn't."""
    def named(data):
        return {f"sha256:{hashlib.sha256(data).hexdigest()} "}

    if approved == named(original):
        return True
    if len(original) <= website.SHRINK_OVER_BYTES:
        return False
    from servers.churchco import shrink
    smaller = shrink.shrink(original, website.SHRINK_OVER_BYTES)
    return bool(smaller) and approved == named(smaller[0])


def _folder_changed(drive, changes: dict) -> str | None:
    """Why the folder no longer holds what was approved, or None. People approve what the post
    showed and what its Drive link opens; this stops anything else going out."""
    slides = [c for f, c in changes.items() if f.startswith("slides")]
    if not slides and "questions" not in changes:
        return None
    sunday = date.fromisoformat(next(iter(changes.values()))["sunday"])
    picked, _ = website.match_files(drive.files(), sunday)
    if slides:
        record = picked["slides"]
        if not record or any(c.get("file_id") != record["id"] for c in slides) \
                or not _made_from(drive.download(record), {c["new"][:72] for c in slides}):
            return "the slides file in the folder changed or was removed after the post."
    if "questions" in changes:
        record = picked["questions"]
        try:
            items = website.parse_questions(drive_module.question_lines(record, drive.download(record))) \
                if record else None
        except drive_module.DriveError:
            raise
        except Exception:
            items = None
        if items != json.loads(changes["questions"]["new"]):
            return "the questions file in the folder changed or was removed after the post."
    return None


def _slides_file(new: str) -> Path:
    match = re.match(r"^sha256:([0-9a-f]{64}) ", new)
    if match:
        for path in box("inbox").glob(f"*/*-{match.group(1)[:8]}.pdf"):
            if hashlib.sha256(path.read_bytes()).hexdigest() == match.group(1):
                return path
    raise LayoutChanged("The approved slides file isn't the one I downloaded. Nothing was uploaded for it.")


def publish(proposal: dict, open_site, now: datetime, make_drive) -> dict:
    """Make one approved change. Check every page first; save page by page; read the public site back."""
    code = proposal["code"]
    out = box("outbox") / f"{code}.json"
    result = {"code": code, "status": "started", "applied": [], "problems": []}
    refused = _refusal(proposal, now)
    if refused:
        result.update(status="finished", problems=[f"I didn't publish it: {refused}"])
        website.write_file(out, result)
        return result
    website.write_file(out, result)            # from here a crash is reported, never repeated
    changes = {c["field"]: c for c in proposal["changes"]}
    slides = {k: changes[f"slides_{k}"] for k in ("sunday", "sermons") if f"slides_{k}" in changes}
    wants_text = "heading" in changes or "questions" in changes
    step = "checking the folder"
    try:
        moved = _folder_changed(make_drive(), changes)
        if moved:
            result.update(status="finished", problems=[f"I didn't publish it: {moved}"])
            website.write_file(out, result)
            return result
        step = "checking the pages"
        with open_site(True) as site:
            pdf = _slides_file(next(iter(slides.values()))["new"]) if slides else None
            text = None
            # 1. Every page is read before any page is touched.
            if wants_text:
                site.open_editor("questions")
                heading, items = site.editor_questions()
                if "heading" in changes and website.flat(changes["heading"]["old"]) != heading:
                    raise LayoutChanged("The questions heading changed since the post. I left everything alone.")
                if "questions" in changes and [website.flat(q) for q in json.loads(changes["questions"]["old"])] != items:
                    raise LayoutChanged("The questions changed since the post. I left everything alone.")
                text = (changes["heading"]["new"] if "heading" in changes else heading,
                        json.loads(changes["questions"]["new"]) if "questions" in changes else items)
            for key, change in slides.items():
                site.open_editor(key)
                if site.editor_slides() != change["old"]:
                    raise LayoutChanged(f"The slides link on {key} changed since the post. I left everything alone.")
            # 2. Questions, then each slides link. One save per page.
            if text:
                step = "saving the questions"
                site.open_editor("questions")
                site.set_questions(*text)
                site.save()
                site.open_editor("questions")
                if site.editor_questions() != (website.flat(text[0]), [website.flat(q) for q in text[1]]):
                    raise LayoutChanged("The questions page didn't keep the new text after saving.")
                result["applied"] += [changes[f] for f in ("heading", "questions") if f in changes]
                website.write_file(out, result)
            url = None
            for key, change in slides.items():
                step = f"saving the slides link on {key}"
                site.open_editor(key)
                if url is not None and site.editor_slides() == url:
                    result["applied"].append(change)        # already there: nothing to save
                    website.write_file(out, result)
                    continue
                if url is None:
                    try:
                        url = site.upload_and_link(pdf)
                    except LayoutChanged:
                        result["upload_failed"] = True      # intake won't offer this file again
                        raise
                else:
                    site.set_slides(url)
                site.save()
                site.open_editor(key)
                if site.editor_slides() != url:
                    raise LayoutChanged(f"The {key} page didn't keep the new link after saving.")
                result["applied"].append(change)
                website.write_file(out, result)
        # 3. The public site, without signing in.
        step = "checking the public site"
        with open_site(False) as public:
            if text and public.public_questions() != (website.flat(text[0]), [website.flat(q) for q in text[1]]):
                result["problems"].append("Saved, but the public questions page doesn't show the new text yet.")
            for key, change in slides.items():
                link = public.public_slides(key)
                if f"sha256:{public.file_hash(link)} " != change["new"][:72]:
                    result["problems"].append(f"Saved, but the public {key} page doesn't serve the new slides yet.")
                else:
                    website.write_file(box("published.json"), {**_published(), change["new"][7:71]: link})
    except (LayoutChanged, drive_module.DriveError) as exc:
        result["problems"].append(f"I stopped while {step}: {exc}")
    except Exception as exc:
        result["problems"].append(f"I stopped while {step} ({type(exc).__name__}). Check the pages.")
    result["status"] = "finished"
    website.write_file(out, result)
    return result


def publish_approved(open_site, now: datetime, make_drive) -> list[dict]:
    """Publish each approved website change that has no result yet."""
    done = []
    folder = website.state_dir() / "approvals" / "approved"
    for path in sorted(folder.glob("P-*.json")) if folder.is_dir() else []:
        proposal = website.read_file(path)
        if not proposal or proposal.get("system") != website.SYSTEM or proposal.get("code") != path.stem:
            continue
        earlier = website.read_file(box("outbox") / path.name)
        if earlier:
            if earlier.get("status") == "started":
                earlier.update(status="finished", problems=["I was interrupted partway. Check the pages."])
                website.write_file(box("outbox") / path.name, earlier)
            continue
        if switch_on():
            done.append(publish(proposal, open_site, now, make_drive))
    return done


def check(open_site) -> list[str]:
    """Open all three editors and read them. Changes nothing."""
    problems = []
    with open_site(True) as site:
        for key in ("questions", "sunday", "sermons"):
            try:
                site.open_editor(key)
                site.editor_questions() if key == "questions" else site.editor_slides()
            except LayoutChanged as exc:
                problems.append(f"{key}: {exc}")
    return problems


# ---- the loop ----

def fetch_window(now: datetime) -> bool:
    local = now.astimezone(website.ZONE)
    return local.weekday() in (3, 4, 5) or (local.weekday() == 6 and local.hour < 9)


def tick(now: datetime, memory: dict, open_site, make_drive) -> None:
    if publish_approved(open_site, now, make_drive):
        memory.pop("fetched", None)          # the site changed: read it again before anything is proposed
    local = now.astimezone(website.ZONE)
    if fetch_window(now) and now - memory.get("fetched", now - timedelta(days=1)) >= timedelta(minutes=10):
        memory["fetched"] = now
        with open_site(False) as site:
            fetch(make_drive(), site, now)
    if local.weekday() == 2 and local.hour >= 10 and memory.get("checked") != local.date():
        memory["checked"] = local.date()
        problems = check(open_site)
        if problems:
            website.write_file(box("outbox") / "canary.json",
                               {"code": "canary", "status": "finished", "applied": [], "problems": problems})


def make_drive():
    return drive_module.Drive(secrets_dir() / "drive-sa.json", os.environ.get("WEBSITE_FOLDER_ID", ""))


def main(argv: list[str]) -> int:
    if "--check" in argv:
        problems = check(browser_site)
        print("\n".join(problems) or "All three editors read as expected. Nothing was changed.")
        return 1 if problems else 0
    memory: dict = {}
    while True:
        if switch_replaced():
            return 0                         # Docker restarts the container, which mounts the new file
        try:
            tick(datetime.now(timezone.utc), memory, browser_site, make_drive)
        except Exception as exc:             # keep running; the reminder post says when nothing was read
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        time.sleep(60)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
