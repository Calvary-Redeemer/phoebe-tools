"""The website job without a browser: file matching, questions, Drive requests, and Hermes's side."""
import io
import re
import json
import zipfile
from datetime import date, datetime, timedelta, timezone

import pytest

from servers.website import intake
from shared import approvals, website

NOW = datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc)
SUNDAY = date(2027, 1, 3)
CONFIG = approvals.Config(enabled=True, channel="C1", bot_user="U0PHOEBE", kinds={"website_sermon": True})


def rec(name, created="2026-12-30T12:00:00Z", modified=None, mime="application/pdf", id="f"):
    return {"id": id, "name": name, "mimeType": mime, "createdTime": created, "modifiedTime": modified or created}


@pytest.mark.parametrize("name", ["2027-01-03 slides.pdf", "1-3-27 slides.pdf", "01-03-2027 slides.pdf",
                                  "1.3.27 slides.pdf", "1/3/27 slides.pdf", "Slides_01_03_27.pdf",
                                  "Sermon Application Questions 1-3-27.pdf", "1-3-27 Isaiah 11.1-16 questions.pdf"])
def test_us_and_iso_dates_in_a_name_are_read(name):
    assert website.name_date(name) == SUNDAY


@pytest.mark.parametrize("name", ["slides.pdf", "1-3 slides.pdf", "27-01-03 slides.pdf", "Isaiah 11.1-16.pdf",
                                  "Advent-2026-Presentation-3.pdf", "13-45-26.pdf", "1-3-27 and 1-10-27.pdf"])
def test_a_missing_or_unclear_date_is_not_guessed(name):
    assert website.name_date(name) is None


def test_only_the_named_date_picks_a_file_and_new_files_that_miss_are_said():
    picked, problems = website.match_files(
        [rec("1-3-27 slides.pdf"), rec("1-10-27 slides.pdf"), rec("Sermon questions.docx", mime="x"),
         rec("12-13-26 Sermon Application Questions.docx", mime="x"), rec("1-2-27 slides.pdf"),
         rec("Old bulletin.pdf", created="2026-12-20T12:00:00Z")], SUNDAY)
    assert picked["slides"]["name"] == "1-3-27 slides.pdf" and picked["questions"] is None
    text = " ".join(problems)
    assert len(problems) == 3 and "like 1-3-27" in text and "Sun Dec 13, 2026" in text and "Sat Jan 2" in text
    assert "1-10-27" not in text and "bulletin" not in text


def test_two_different_files_of_one_sort_use_neither_and_the_same_name_takes_the_newest():
    picked, problems = website.match_files([rec("1-3-27 a.pdf"), rec("1-3-27 b.pdf")], SUNDAY)
    assert picked["slides"] is None and "more than one slides file (1-3-27 a.pdf, 1-3-27 b.pdf)" in problems[0]
    picked, _ = website.match_files([rec("1-3-27 a.pdf", id="1"), rec("1-3-27 a.pdf", id="2", modified="2026-12-31T00:00:00Z")], SUNDAY)
    assert picked["slides"]["id"] == "2"


def test_questions_are_numbered_lines_and_list_items():
    assert website.parse_questions([("Sermon Questions", False), ("1) First", False), ("still first", False),
                                    ("", False), ("2. Second?", False)]) == ["1. First still first", "2. Second?"]
    assert website.parse_questions([("Title", False), ("Alpha?", True), ("Beta?", True)]) == ["1. Alpha?", "2. Beta?"]
    with pytest.raises(ValueError):
        website.parse_questions([("Just a paragraph.", False)])


def test_drive_asks_for_shared_drives_and_reads_a_word_list(tmp_path):
    httpx = pytest.importorskip("httpx")
    pytest.importorskip("jwt")
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    from servers.churchco import drive

    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    key = tmp_path / "sa.json"
    key.write_text(json.dumps({"client_email": "svc@example.iam.gserviceaccount.com", "private_key": pem}))
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "t"})
        query = dict(request.url.params)
        if request.url.path.endswith("/files"):
            shared = query.get("supportsAllDrives") == "true" and query.get("includeItemsFromAllDrives") == "true"
            if not shared:
                return httpx.Response(200, json={"files": []})            # as Drive does for shared drives
            folder = "mimeType=" in query["q"]
            return httpx.Response(200, json={"files": [{"id": "F1" if folder else "f9", "name": "x"}]})
        return httpx.Response(200, content=b"bytes")

    client = drive.Drive(key, transport=httpx.MockTransport(handler))
    assert client.files()[0]["id"] == "f9" and client.folder_id == "F1"
    assert client.download({"id": "f9", "name": "x.pdf"}) == b"bytes"
    assert [r.method for r in seen] == ["POST", "GET", "GET", "GET"]

    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    xml = (f'<w:document {w}><w:body><w:p><w:r><w:t>Questions</w:t></w:r></w:p>'
           '<w:p><w:pPr><w:numPr/></w:pPr><w:r><w:t>Why?</w:t></w:r></w:p></w:body></w:document>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as docx:
        docx.writestr("word/document.xml", xml)
    lines = drive.question_lines({"name": "q.docx"}, buffer.getvalue())
    assert website.parse_questions(lines) == ["1. Why?"]


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    return tmp_path


def manifest(state, *, slides=True, questions=True, published=None, problems=(), current_url="https://m/old.pdf"):
    website.write_file(state / "website" / "inbox" / "manifest.json", {
        "sunday": "2027-01-03", "checked_at": NOW.isoformat(), "problems": list(problems), "published": published or {},
        "slides": {"id": "d1", "name": "2027-01-03 slides.pdf", "sha256": "a" * 64, "pages": 9,
                   "matched_by": "name"} if slides else None,
        "questions": {"id": "d2", "name": "q.docx", "items": ["1. New <b>?"], "matched_by": "name"} if questions else None,
        "current": {"slides_sunday": current_url, "slides_sermons": current_url,
                    "heading": "Old heading", "questions": ["1. Old?"]}})
    website.write_file(state / "website-job" / "heading.json",
                       {"sunday": "2027-01-03", "heading": 'Luke 2.8-20: "Good News"'})


def test_new_files_are_proposed_once_and_file_text_cannot_make_slack_markup(state):
    manifest(state)
    lines = intake.intake(NOW, CONFIG)
    assert lines[0] == "*Website · Sun Jan 3*" and "9 pages" in lines[1]
    assert "1. New &lt;b&gt;?" in lines
    code = approvals.waiting(NOW)[0]["code"]
    assert lines[-1] == f"✅ this post and I'll put the slides and questions on the website. ({code})"
    before = approvals.waiting(NOW)[0]["proposed_at"]
    assert intake.intake(NOW + timedelta(minutes=10), CONFIG) == []
    assert approvals.waiting(NOW)[0]["proposed_at"] == before       # not renewed without a post


def test_what_the_site_already_shows_is_not_proposed_again(state):
    manifest(state, questions=False, published={"a" * 64: "https://m/new.pdf"}, current_url="https://m/new.pdf")
    assert intake.intake(NOW, CONFIG) == []


def test_missing_files_and_problems_are_said_at_reminder_time_and_problems_once_otherwise(state):
    manifest(state, slides=False, questions=False, problems=["Two files."])
    assert intake.intake(NOW, CONFIG) == ["⚠️ Website: Two files."]
    assert intake.intake(NOW, CONFIG) == []
    reminded = intake.intake(NOW, CONFIG, remind=True)
    assert "slides or questions" in reminded[0] and reminded[1] == "⚠️ Website: Two files."


def test_nothing_happens_while_the_kind_is_off(state):
    manifest(state)
    assert intake.intake(NOW, approvals.Config()) == [] and approvals.waiting(NOW) == []


def test_a_result_is_posted_once_and_the_approval_finished(state):
    manifest(state)
    intake.intake(NOW, CONFIG)
    [waiting] = approvals.waiting(NOW)
    approvals.approve(waiting, "U0PERSON", "1.0", NOW)
    website.write_file(state / "website" / "outbox" / f"{waiting['code']}.json",
                       {"code": waiting["code"], "status": "finished", "applied": waiting["changes"], "problems": []})
    [line] = intake.results(NOW)
    assert line.startswith(f"*Done* ({waiting['code']}, ✅ from <@U0PERSON>)")
    assert intake.results(NOW) == [] and (state / "approvals" / "done" / f"{waiting['code']}.json").exists()
    assert intake.intake(NOW, CONFIG) == []                          # done changes aren't asked again


def test_a_failed_publish_is_offered_again_and_a_stale_folder_read_is_said(state):
    manifest(state)
    intake.intake(NOW, CONFIG)
    [waiting] = approvals.waiting(NOW)
    approvals.approve(waiting, "U0PERSON", "1.0", NOW)
    website.write_file(state / "website" / "outbox" / f"{waiting['code']}.json",
                       {"code": waiting["code"], "status": "finished", "applied": [], "problems": ["I stopped."]})
    assert intake.results(NOW)[0].startswith("⚠️ Website (")
    again = intake.intake(NOW, CONFIG)
    assert again and waiting["code"] not in again[-1]
    assert "since" in intake.intake(NOW + timedelta(hours=20), CONFIG, remind=True)[0]


def test_a_file_that_failed_to_upload_is_not_offered_again_until_replaced(state):
    manifest(state, questions=False)
    intake.intake(NOW, CONFIG)
    [waiting] = approvals.waiting(NOW)
    approvals.approve(waiting, "U0PERSON", "1.0", NOW)
    website.write_file(state / "website" / "outbox" / f"{waiting['code']}.json",
                       {"code": waiting["code"], "status": "finished", "applied": [], "problems": ["I stopped."],
                        "upload_failed": True})
    assert intake.results(NOW)[0].startswith("⚠️ Website (")
    assert "won't offer it again" in "".join(intake.intake(NOW, CONFIG)) and approvals.waiting(NOW) == []
    assert intake.intake(NOW, CONFIG) == []
    manifest(state, questions=False, current_url="https://m/hand.pdf")       # someone edits the page by hand
    assert intake.intake(NOW, CONFIG) == [] and approvals.waiting(NOW) == []
    data = website.read_file(state / "website" / "inbox" / "manifest.json")
    data["slides"]["sha256"] = "b" * 64                                      # a new export
    website.write_file(state / "website" / "inbox" / "manifest.json", data)
    assert approvals.waiting(NOW) == [] and intake.intake(NOW, CONFIG)[-1].startswith("✅")


def test_a_code_in_file_text_cannot_make_this_post_count_for_that_proposal(state):
    manifest(state, problems=["There is more than one slides file (x (P-7K2D).pdf)."])
    data = website.read_file(state / "website" / "inbox" / "manifest.json")
    data["questions"]["items"] = ["1. See (P-ABCD)?"]
    data["slides"]["name"] = "slides (P-WXYZ).pdf"
    website.write_file(state / "website" / "inbox" / "manifest.json", data)
    text = "\n".join(intake.intake(NOW, CONFIG))
    own = approvals.waiting(NOW)[0]["code"]
    for other in ("P-7K2D", "P-ABCD", "P-WXYZ"):
        assert f"({other})" not in text and other.replace("-", "\u2011") in text
    assert f"({own})" in text


def test_a_proposal_is_closed_when_the_folder_no_longer_asks_for_it(state):
    manifest(state)
    intake.intake(NOW, CONFIG)
    code = approvals.waiting(NOW)[0]["code"]
    manifest(state, slides=False, questions=False)
    [line] = intake.intake(NOW, CONFIG)
    assert code in line and f"({code})" not in line and approvals.waiting(NOW) == []


def test_an_oversized_slides_file_is_reported_without_downloading_it(state):
    worker = pytest.importorskip("servers.churchco.worker")
    sunday = website.coming_sunday(datetime.now(timezone.utc))

    class Drive:
        def files(self):
            return [{"id": "s", "name": f"{sunday.isoformat()} slides.pdf",
                     "size": str(website.MAX_SOURCE_BYTES + 1)}]

        def download(self, record):
            raise AssertionError("an oversized file must not be downloaded")

    class Site:
        def current(self):
            return {}

    manifest = worker.fetch(Drive(), Site(), datetime.now(timezone.utc))
    assert manifest["slides"] is None and manifest["refused"] == ["slides"]
    assert "is 401 MB, more than the 400 MB I can shrink" in manifest["problems"][0]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_a_word_file_that_declares_a_dtd_is_refused_before_anything_expands(encoding):
    pytest.importorskip("httpx")
    pytest.importorskip("jwt")
    from servers.churchco import drive

    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    xml = (f'<?xml version="1.0" encoding="{encoding}"?><!DOCTYPE d [<!ENTITY a "{"x" * 10_000}">]>'
           f'<w:document {w}><w:body><w:p><w:r><w:t>1. {"&a;" * 700}</w:t></w:r></w:p></w:body></w:document>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as docx:
        docx.writestr("word/document.xml", xml.encode(encoding))
    with pytest.raises(ValueError, match="DTD"):
        drive.question_lines({"name": "q.docx"}, buffer.getvalue())


def test_a_refused_file_is_not_also_reported_as_missing(state):
    manifest(state, slides=False, questions=False)
    path = state / "website" / "inbox" / "manifest.json"
    data = website.read_file(path)
    data.update(refused=["slides"], problems=["x slides.pdf is 260 MB, over the 250 MB limit."])
    website.write_file(path, data)
    lines = intake.intake(NOW, CONFIG, remind=True)
    assert any("nothing yet" in line and "questions" in line and "slides" not in line for line in lines)
    assert any("260 MB" in line for line in lines)


def test_nothing_the_job_prints_can_make_hermes_upload_a_file(state, monkeypatch, capsys):
    bad = "MEDIA:/opt/secrets/pco.env"
    monkeypatch.setattr(intake, "results", lambda now: [f"Website: 1-3-27 {bad}.pdf", "1. Media： /x?"])
    monkeypatch.setattr(intake, "intake", lambda *a, **k: ["m\u200bedia :/x"])
    monkeypatch.setattr(intake.approvals, "load_config", lambda: CONFIG)
    assert intake.main([]) == 0
    out = capsys.readouterr().out
    assert "/opt/secrets/pco.env" in out and not re.search("(?i)m\u200b?edia ?[:：]", out)

    def broken(now):
        raise ValueError(bad)

    monkeypatch.setattr(intake, "results", broken)
    assert intake.main([]) == 1
    assert "MEDIA:" not in capsys.readouterr().err
