"""Job B: the scripture reading doc. Google and Planning Center are faked; everyone is made up."""
import json
from datetime import datetime, timezone

import httpx
import pytest

from servers.pco import reading
from servers.workspace import reading_doc
from servers.workspace.client import GoogleClient, WorkspaceError
from shared import reading_doc_text
from tests.test_pco import make_client
from tests.test_readiness import CONV, fake_pco, plan
from tests.test_workspace import FakeGoogle

WED = datetime(2026, 11, 18, 16, 0, tzinfo=timezone.utc)
GROUP = "office@redeemer.faith"


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    return tmp_path


def sunday(**changes):
    return {"sunday": "2026-11-22", "passages": ["Genesis 4:17-5:32"], "readers": ["Pat Doe"],
            "problem": None, **changes}


# ---- reading the plan ----

def from_pco(detail):
    return reading.read_reading(make_client(fake_pco({"10": ("2026-11-22T17:00:00Z", detail)})), CONV, WED)


def test_the_passage_and_reader_come_from_sundays_plan():
    got = from_pco(plan(reading="Scripture Reading: Genesis 4.17-5.32"))
    assert (got["sunday"], got["passages"], got["readers"], got["problem"]) == \
        ("2026-11-22", ["Genesis 4:17-5:32"], ["Pat Doe"], None)


def test_a_declined_reader_is_not_named():
    assert from_pco(plan(team=[("Pat Doe", "Scripture Reading", "declined")]))["readers"] == []


def test_no_passage_or_no_plan_is_said():
    assert "no scripture reading" in from_pco(plan(reading="Scripture Reading: TBD"))["problem"]
    none = reading.read_reading(make_client(fake_pco({})), CONV, WED)
    assert "no plan" in none["problem"]


# ---- the doc ----

class FakeDrive:
    """Just enough of Drive: files with app properties, one folder's permissions."""

    def __init__(self, fail_log=False):
        self.files, self.permissions, self.requests, self.fail_log = [], [], [], fail_log

    def __call__(self, request):
        self.requests.append(request)
        path, params = request.url.path, dict(request.url.params)
        if path.endswith("/permissions"):
            if request.method == "POST":
                self.permissions.append(json.loads(request.content))
            return httpx.Response(200, json={"permissions": self.permissions})
        if request.method == "GET":
            wanted = [c.split("'") for c in params["q"].split(" and appProperties has ")[1:]]
            found = [f for f in reversed(self.files)
                     if all(f["appProperties"].get(c[1]) == c[3] for c in wanted)]
            return httpx.Response(200, json={"files": found})
        if request.method == "PATCH":
            if self.fail_log:
                return httpx.Response(500, json={})
            self.by_id(path.rsplit("/", 1)[1])["html"] = request.content.decode()
            return httpx.Response(200, json={})
        if path == "/upload/drive/v3/files":
            parts = request.content.decode().split("\r\n")
            meta, html = json.loads(parts[3]), parts[7]
        else:
            meta, html = json.loads(request.content), ""
        made = {"id": f"f{len(self.files)}", "webViewLink": f"https://docs.example/{len(self.files)}",
                "appProperties": meta["appProperties"], "name": meta["name"], "html": html}
        self.files.append(made)
        return httpx.Response(200, json={"id": made["id"], "webViewLink": made["webViewLink"]})

    def by_id(self, file_id):
        return next(f for f in self.files if f["id"] == file_id)

    def named(self, role):
        return [f for f in self.files if f["appProperties"]["role"] == role]


def drive_for(fake):
    google = GoogleClient("r", "i", "s", transport=httpx.MockTransport(FakeGoogle()))
    return reading_doc.Drive(google, transport=httpx.MockTransport(fake))


def test_first_week_makes_a_folder_a_doc_and_a_log():
    fake = FakeDrive()
    post = reading_doc.make(drive_for(fake), sunday(), GROUP)
    assert post.splitlines() == [
        "*Scripture reading · Sun Nov 22*",
        "Genesis 4:17-5:32",
        "<https://docs.example/1|Open the doc>, paste the ESV text, print it, and set it on the pulpit.",
    ]
    assert "Pat" not in post
    (doc,) = fake.named("scripture_reading")
    assert "Reader: Pat Doe" in doc["html"] and reading_doc_text.PASTE_HERE in doc["html"]
    assert fake.permissions == [{"type": "group", "role": "writer", "emailAddress": GROUP}]
    assert "Genesis 4:17-5:32" in fake.named("scripture_log")[0]["html"]


def test_a_second_run_makes_nothing_new_and_never_touches_the_doc():
    fake = FakeDrive()
    reading_doc.make(drive_for(fake), sunday(), GROUP)
    before = [dict(f) for f in fake.files]
    post = reading_doc.make(drive_for(fake), sunday(), GROUP)
    assert "already made" in post and len(fake.files) == len(before) and len(fake.permissions) == 1
    assert fake.named("scripture_reading")[0] == before[1]


def test_a_changed_passage_makes_a_second_doc_and_says_so():
    fake = FakeDrive()
    reading_doc.make(drive_for(fake), sunday(), GROUP)
    post = reading_doc.make(drive_for(fake), sunday(passages=["Psalm 63"]), GROUP)
    assert "changed from Genesis 4:17-5:32" in post and len(fake.named("scripture_reading")) == 2
    log = fake.named("scripture_log")[0]["html"]
    assert "Psalm 63" in log and "Genesis" not in log          # one entry a Sunday


def test_no_reader_and_a_failed_log_are_each_one_line():
    fake = FakeDrive(fail_log=True)
    reading_doc.make(drive_for(fake), sunday(), GROUP)
    post = reading_doc.make(drive_for(fake), sunday(sunday="2026-11-29", readers=[]), GROUP)
    assert "No one is assigned to read yet" in post and "log wasn't updated" in post


def test_a_problem_writes_nothing():
    fake = FakeDrive()
    post = reading_doc.make(drive_for(fake), sunday(problem="there is no plan in Planning Center yet"), GROUP)
    assert post == "⚠️ No scripture reading doc for Sunday, November 22: there is no plan in Planning Center yet."
    assert fake.requests == []


def test_only_a_church_address_can_be_given_the_folder():
    fake = FakeDrive()
    with pytest.raises(WorkspaceError, match="church address"):
        reading_doc.make(drive_for(fake), sunday(), "someone@example.com")
    assert fake.requests == []


def test_nothing_is_deleted_and_names_are_escaped():
    fake = FakeDrive()
    reading_doc.make(drive_for(fake), sunday(readers=["<b>Pat</b>"]), GROUP)
    assert {r.method for r in fake.requests} <= {"GET", "POST", "PATCH"}
    assert "&lt;b&gt;Pat" in fake.named("scripture_reading")[0]["html"]


def test_the_esv_link():
    assert reading_doc_text.esv_link("1 Corinthians 13:1–13") == "https://www.esv.org/1+Corinthians+13:1-13/"


def test_the_script_prints_a_warning_when_step_one_saved_nothing(capsys):
    assert reading_doc.main() == 1
    assert capsys.readouterr().out.startswith("⚠️ The scripture reading doc wasn't made: ")


def test_show_names_no_one():
    assert "Pat" not in reading.summary(sunday()) and "readers assigned: 1" in reading.summary(sunday())
