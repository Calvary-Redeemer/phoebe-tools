"""Publishing against the stand-in site, in a real browser. Skipped where Playwright isn't installed."""
import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from servers.churchco import site as site_module  # noqa: E402
from servers.churchco import worker  # noqa: E402
from shared import website  # noqa: E402
from tests.fake_churchco import SETTINGS, FakeSite, sha  # noqa: E402

NOW = datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc)       # Thursday before Sun Jan 3
PDF = b"%PDF-new slides"


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("WEBSITE_TEST_CHROMIUM"))
        yield browser
        browser.close()


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(site_module, "TIMEOUT", 3000)
    monkeypatch.setattr(site_module, "SETTLE", 400)
    folder = tmp_path / "website" / "inbox" / "2027-01-03"
    folder.mkdir(parents=True)
    switch = tmp_path / "conventions.yaml"
    switch.write_text("approvals:\n  enabled: true\n  channel: C1\n  bot_user: U0PHOEBE\n"
                      "  kinds:\n    website_sermon: true\n")
    monkeypatch.setenv("APPROVALS_CONFIG_FILE", str(switch))
    (folder / f"2027-01-03-slides-{sha(PDF)[:8]}.pdf").write_bytes(PDF)
    return tmp_path


@pytest.fixture
def fake():
    return FakeSite()


@pytest.fixture
def open_site(browser, fake, monkeypatch):
    # Playwright's own download request isn't routed to the stand-in, so the file is looked up there.
    monkeypatch.setattr(site_module.Site, "file_hash", lambda self, url: sha(fake.files[url]))

    @contextmanager
    def opener(signed_in):
        context = browser.new_context()
        fake.route(context)
        try:
            yield site_module.Site(context.new_page(), SETTINGS, "phoebe@example.org", "pw")
        finally:
            context.close()
    return opener


class FakeDrive:
    """The folder as it was posted: the slides, and whatever questions were approved."""

    def __init__(self):
        self.slides, self.questions = PDF, None

    def files(self):
        found = []
        if self.slides is not None:
            found.append({"id": "d1", "name": "2027-01-03 slides.pdf", "mimeType": "application/pdf"})
        if self.questions is not None:
            found.append({"id": "d2", "name": "2027-01-03 questions.txt", "mimeType": "text/plain"})
        return found

    def download(self, record):
        return self.slides if record["id"] == "d1" else "\n".join(self.questions).encode()


@pytest.fixture
def folder():
    return FakeDrive()


@pytest.fixture
def run(folder, open_site):
    def publish(now=NOW):
        return worker.publish_approved(open_site, now, lambda: folder)
    return publish


def proposal(fake, questions=("1. New one?", "2. New two?", "3. New three?"), slides=True, code="P-AAAA"):
    changes = []
    if slides:
        changes += [{"system": "churchco", "field": f"slides_{k}", "sunday": "2027-01-03", "old": fake.pages[k],
                     "new": f"sha256:{sha(PDF)} 2027-01-03 slides.pdf", "file_id": "d1"} for k in ("sunday", "sermons")]
    if questions:
        changes += [
            {"system": "churchco", "field": "heading", "sunday": "2027-01-03", "old": fake.heading,
             "new": 'Luke 2.8-20: "Good News"'},
            {"system": "churchco", "field": "questions", "sunday": "2027-01-03",
             "old": json.dumps(fake.questions), "new": json.dumps(list(questions))}]
    return {"code": code, "kind": "website_sermon", "system": "churchco", "changes": changes,
            "approved": {"by": "U0PERSON"}, "expires": (NOW + timedelta(days=3)).isoformat()}


def approve(state, item, folder=None):
    wanted = next((c["new"] for c in item["changes"] if c["field"] == "questions"), None)
    if folder is not None and wanted:
        folder.questions = json.loads(wanted)
    website.write_file(state / "approvals" / "approved" / f"{item['code']}.json", item)


@pytest.mark.parametrize("selects", [True, False])
def test_an_approved_change_is_published_and_read_back(state, fake, run, folder, selects):
    fake.upload_selects = selects
    approve(state, proposal(fake), folder)
    [result] = run()
    assert result["problems"] == [] and len(result["applied"]) == 4
    assert fake.saves == ["questions", "sunday", "sermons"]
    assert fake.heading == 'Luke 2.8-20: "Good News"' and fake.questions[0] == "1. New one?"
    assert fake.pages["sunday"] == fake.pages["sermons"] and fake.files[fake.pages["sunday"]] == PDF
    assert website.read_file(state / "website" / "published.json") == {sha(PDF): fake.pages["sunday"]}
    assert run() == [] and len(fake.saves) == 3       # once only


@pytest.mark.parametrize("questions", [["1. Only one?"], ["1. A?", "2. B?", "3. C?", "4. D?", "5. E?"]])
def test_fewer_or_more_questions_delete_or_duplicate_lines(state, fake, run, folder, questions):
    approve(state, proposal(fake, questions, slides=False), folder)
    [result] = run()
    assert result["problems"] == [] and fake.questions == questions


@pytest.mark.parametrize("broken", ["button", "two-buttons"])
def test_a_changed_layout_stops_before_anything_is_saved(state, fake, run, folder, broken):
    fake.broken = {broken}
    approve(state, proposal(fake), folder)
    [result] = run()
    assert fake.saves == [] and result["applied"] == [] and "Sermon Slides button" in result["problems"][0]
    assert len(fake.files) == 1                                                        # nothing uploaded


def test_a_page_someone_edited_since_the_post_is_left_alone(state, fake, run, folder):
    item = proposal(fake)
    fake.questions = ["1. Edited by hand?"]
    approve(state, item, folder)
    [result] = run()
    assert fake.saves == [] and "changed since the post" in result["problems"][0]


def test_a_save_that_does_not_stick_stops_and_says_so(state, fake, run, folder):
    fake.broken = {"save-ignored"}
    approve(state, proposal(fake), folder)
    [result] = run()
    assert fake.saves == ["questions"] and result["applied"] == []
    assert "didn't keep the new text" in result["problems"][0]


def test_a_swapped_slides_file_is_never_uploaded(state, fake, run, folder):
    next((state / "website" / "inbox" / "2027-01-03").glob("*.pdf")).write_bytes(b"%PDF-other")
    approve(state, proposal(fake), folder)
    [result] = run()
    assert fake.saves == [] and len(fake.files) == 1 and "isn't the one" in result["problems"][0]


@pytest.mark.parametrize("later", [timedelta(days=4), timedelta(days=30)])
def test_an_old_approval_publishes_nothing(state, fake, run, folder, later):
    approve(state, proposal(fake), folder)
    [result] = run(NOW + later)
    assert fake.saves == [] and "didn't publish" in result["problems"][0]


def test_an_interrupted_run_is_reported_not_repeated(state, fake, run, folder):
    approve(state, proposal(fake), folder)
    website.write_file(state / "website" / "outbox" / "P-AAAA.json",
                       {"code": "P-AAAA", "status": "started", "applied": [], "problems": []})
    assert run() == [] and fake.saves == []
    assert "interrupted" in website.read_file(state / "website" / "outbox" / "P-AAAA.json")["problems"][0]


def test_the_check_signs_in_reads_and_changes_nothing(state, fake, open_site):
    fake.signed_in = False
    assert worker.check(open_site) == []
    assert fake.signed_in and fake.saves == []
    fake.broken = {"button"}
    assert [p.split(":")[0] for p in worker.check(open_site)] == ["sunday", "sermons"]


def test_a_wrong_password_is_said_plainly(state, fake, open_site):
    fake.signed_in, fake.password = False, "different"
    assert "sign-in didn't go through" in worker.check(open_site)[0]


def test_a_page_this_login_cannot_edit_is_said_plainly(state, fake, open_site, monkeypatch):
    monkeypatch.setattr("servers.churchco.site.TIMEOUT", 1500)
    fake._editor_page = lambda page: "<h1>So Sorry</h1><p>There's nothing here.</p>"
    problems = worker.check(open_site)
    assert len(problems) == 3 and "may not be allowed" in problems[0]


@pytest.mark.parametrize("what", ["slides-replaced", "slides-removed", "questions-edited", "questions-removed"])
def test_a_folder_that_changed_after_the_post_publishes_nothing(state, fake, run, folder, what):
    approve(state, proposal(fake), folder)
    if what == "slides-replaced":
        folder.slides = b"%PDF-corrected"
    elif what == "slides-removed":
        folder.slides = None
    elif what == "questions-edited":
        folder.questions = ["1. Something else?"]
    else:
        folder.questions = None
    [result] = run()
    assert fake.saves == [] and len(fake.files) == 1 and "changed or was removed" in result["problems"][0]


@pytest.mark.parametrize("switch", ["off", "damaged", "missing", "unset"])
def test_nothing_is_published_unless_the_switch_is_on(state, fake, run, folder, monkeypatch, switch):
    approve(state, proposal(fake), folder)
    path = state / "conventions.yaml"
    if switch == "off":
        path.write_text(path.read_text().replace("website_sermon: true", "website_sermon: false"))
    elif switch == "damaged":
        path.write_text("approvals: [")
    elif switch == "missing":
        path.unlink()
    else:
        monkeypatch.delenv("APPROVALS_CONFIG_FILE")
    assert run() == [] and fake.saves == []
    assert not (state / "website" / "outbox" / "P-AAAA.json").exists()


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="needs Linux, like the container")
def test_a_switch_file_saved_as_a_new_file_counts_as_off(state, monkeypatch):
    path = state / "conventions.yaml"
    held = os.open(path, os.O_RDONLY)          # what a single-file mount keeps showing
    try:
        path.unlink()
        monkeypatch.setenv("APPROVALS_CONFIG_FILE", f"/proc/self/fd/{held}")
        assert worker.switch_replaced() and not worker.switch_on()
    finally:
        os.close(held)


def library(fake, data, number=9):
    """A file already in the media library under the name this upload would use."""
    url = f"https://media.thechurchcoassets.com/accounts/1/{number}-./2027-01-03-slides-{sha(PDF)[:8]}.pdf"
    fake.files[url] = data
    return url


def test_slides_already_in_the_library_are_linked_without_another_upload(state, fake, run, folder):
    existing = library(fake, PDF)
    library(fake, b"%PDF-same name, other bytes", number=10)          # newer, so looked at first
    approve(state, proposal(fake), folder)
    [result] = run()
    assert result["problems"] == [] and fake.uploads == 0
    assert fake.pages["sunday"] == fake.pages["sermons"] == existing


@pytest.mark.parametrize("selects", [True, False])
def test_another_file_with_the_same_name_is_never_linked(state, fake, run, folder, selects):
    fake.upload_selects = selects
    other = library(fake, b"%PDF-same name, other bytes")
    approve(state, proposal(fake), folder)
    [result] = run()
    assert result["problems"] == [] and fake.uploads == 1
    assert fake.pages["sunday"] != other and fake.files[fake.pages["sunday"]] == PDF


def slides_only(fake, code):
    item = proposal(fake, code=code)
    item["changes"] = [c for c in item["changes"] if c["field"].startswith("slides")]
    return item


def test_a_retry_after_a_failed_save_does_not_upload_again(state, fake, run, folder):
    fake.upload_selects, fake.broken = False, {"save-ignored"}
    approve(state, slides_only(fake, "P-AAAA"))
    [result] = run()
    assert result["applied"] == [] and fake.uploads == 1
    fake.broken = set()
    approve(state, slides_only(fake, "P-BBBB"))
    [result] = run()
    assert result["problems"] == [] and fake.uploads == 1
    assert fake.files[fake.pages["sunday"]] == PDF and fake.pages["sunday"] == fake.pages["sermons"]


def test_a_refused_upload_is_said_at_once_and_marked(state, fake, run, folder):
    fake.broken = {"too-large"}
    approve(state, slides_only(fake, "P-AAAA"))
    [result] = run()
    assert result["upload_failed"] and fake.saves == [] and fake.uploads == 0
    assert "ChurchCo refused the slides file: File is larger than 150 MB." in result["problems"][0]


def test_two_names_for_one_page_save_it_once(state, fake, run, folder):
    class OnePage(dict):                       # as in the test-page run: sunday and sermons are one page
        def __setitem__(self, key, value):
            for name in ("sunday", "sermons"):
                super().__setitem__(name, value)

    fake.pages = OnePage(fake.pages)
    approve(state, proposal(fake, questions=()), folder)
    [result] = run()
    assert result["problems"] == [] and fake.saves == ["sunday"]
    assert [c["field"] for c in result["applied"]] == ["slides_sunday", "slides_sermons"]
