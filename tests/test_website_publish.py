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
    folder = tmp_path / "website" / "inbox" / "2027-01-03"
    folder.mkdir(parents=True)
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


def proposal(fake, questions=("1. New one?", "2. New two?", "3. New three?"), slides=True, code="P-AAAA"):
    changes = []
    if slides:
        changes += [{"system": "churchco", "field": f"slides_{k}", "sunday": "2027-01-03", "old": fake.pages[k],
                     "new": f"sha256:{sha(PDF)} 2027-01-03 slides.pdf"} for k in ("sunday", "sermons")]
    if questions:
        changes += [
            {"system": "churchco", "field": "heading", "sunday": "2027-01-03", "old": fake.heading,
             "new": 'Luke 2.8-20: "Good News"'},
            {"system": "churchco", "field": "questions", "sunday": "2027-01-03",
             "old": json.dumps(fake.questions), "new": json.dumps(list(questions))}]
    return {"code": code, "kind": "website_sermon", "system": "churchco", "changes": changes,
            "approved": {"by": "U0PERSON"}, "expires": (NOW + timedelta(days=3)).isoformat()}


def approve(state, item):
    website.write_file(state / "approvals" / "approved" / f"{item['code']}.json", item)


@pytest.mark.parametrize("selects", [True, False])
def test_an_approved_change_is_published_and_read_back(state, fake, open_site, selects):
    fake.upload_selects = selects
    approve(state, proposal(fake))
    [result] = worker.publish_approved(open_site, NOW)
    assert result["problems"] == [] and len(result["applied"]) == 4
    assert fake.saves == ["questions", "sunday", "sermons"]
    assert fake.heading == 'Luke 2.8-20: "Good News"' and fake.questions[0] == "1. New one?"
    assert fake.pages["sunday"] == fake.pages["sermons"] and fake.files[fake.pages["sunday"]] == PDF
    assert website.read_file(state / "website" / "published.json") == {sha(PDF): fake.pages["sunday"]}
    assert worker.publish_approved(open_site, NOW) == [] and len(fake.saves) == 3       # once only


@pytest.mark.parametrize("questions", [["1. Only one?"], ["1. A?", "2. B?", "3. C?", "4. D?", "5. E?"]])
def test_fewer_or_more_questions_delete_or_duplicate_lines(state, fake, open_site, questions):
    approve(state, proposal(fake, questions, slides=False))
    [result] = worker.publish_approved(open_site, NOW)
    assert result["problems"] == [] and fake.questions == questions


@pytest.mark.parametrize("broken", ["button", "two-buttons"])
def test_a_changed_layout_stops_before_anything_is_saved(state, fake, open_site, broken):
    fake.broken = {broken}
    approve(state, proposal(fake))
    [result] = worker.publish_approved(open_site, NOW)
    assert fake.saves == [] and result["applied"] == [] and "Sermon Slides button" in result["problems"][0]
    assert len(fake.files) == 1                                                        # nothing uploaded


def test_a_page_someone_edited_since_the_post_is_left_alone(state, fake, open_site):
    item = proposal(fake)
    fake.questions = ["1. Edited by hand?"]
    approve(state, item)
    [result] = worker.publish_approved(open_site, NOW)
    assert fake.saves == [] and "changed since the post" in result["problems"][0]


def test_a_save_that_does_not_stick_stops_and_says_so(state, fake, open_site):
    fake.broken = {"save-ignored"}
    approve(state, proposal(fake))
    [result] = worker.publish_approved(open_site, NOW)
    assert fake.saves == ["questions"] and result["applied"] == []
    assert "didn't keep the new text" in result["problems"][0]


def test_a_swapped_slides_file_is_never_uploaded(state, fake, open_site):
    next((state / "website" / "inbox" / "2027-01-03").glob("*.pdf")).write_bytes(b"%PDF-other")
    approve(state, proposal(fake))
    [result] = worker.publish_approved(open_site, NOW)
    assert fake.saves == [] and len(fake.files) == 1 and "isn't the one" in result["problems"][0]


@pytest.mark.parametrize("later", [timedelta(days=4), timedelta(days=30)])
def test_an_old_approval_publishes_nothing(state, fake, open_site, later):
    approve(state, proposal(fake))
    [result] = worker.publish_approved(open_site, NOW + later)
    assert fake.saves == [] and "didn't publish" in result["problems"][0]


def test_an_interrupted_run_is_reported_not_repeated(state, fake, open_site):
    approve(state, proposal(fake))
    website.write_file(state / "website" / "outbox" / "P-AAAA.json",
                       {"code": "P-AAAA", "status": "started", "applied": [], "problems": []})
    assert worker.publish_approved(open_site, NOW) == [] and fake.saves == []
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
