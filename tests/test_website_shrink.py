"""Shrinking an oversized slides PDF, with the limits turned down so test files stay small."""
import hashlib
import io
import os
import random
import subprocess
from datetime import datetime, timezone

import pytest

pikepdf = pytest.importorskip("pikepdf")
pytest.importorskip("yaml")

from servers.churchco import shrink as shrinker  # noqa: E402
from shared import website  # noqa: E402

NOW = datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc)       # Thursday before Sun Jan 3
SIDE = 400


def deck(pages=5, *, same=True) -> bytes:
    """A PDF whose pages each embed their own copy of a background, as Canva's do."""
    pdf = pikepdf.new()
    noise = random.Random(1)
    background = noise.randbytes(SIDE * SIDE * 3)
    for _ in range(pages):
        page = pdf.add_blank_page(page_size=(SIDE, SIDE))
        image = pikepdf.Stream(pdf, background if same else noise.randbytes(SIDE * SIDE * 3))
        image.Type, image.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
        image.Width, image.Height, image.BitsPerComponent = SIDE, SIDE, 8
        image.ColorSpace = pikepdf.Name.DeviceRGB
        page.Resources = pikepdf.Dictionary(XObject=pikepdf.Dictionary(Bg=image))
        page.Contents = pdf.make_stream(f"q {SIDE} 0 0 {SIDE} 0 0 cm /Bg Do Q".encode())
    out = io.BytesIO()
    pdf.save(out, compress_streams=False)
    return out.getvalue()


def test_repeated_backgrounds_are_merged_without_changing_a_pixel():
    data = deck()
    small, recompressed = shrinker.shrink(data, len(data) // 3)
    assert not recompressed
    with pikepdf.open(io.BytesIO(data)) as before, pikepdf.open(io.BytesIO(small)) as after:
        images = [page.Resources.XObject.Bg for page in after.pages]
        assert len(images) == 5 and len({image.objgen for image in images}) == 1
        assert images[0].read_bytes() == before.pages[4].Resources.XObject.Bg.read_bytes()
    assert shrinker.shrink(data, len(data) // 3)[0] == small          # same input, same bytes


def test_different_pictures_are_recompressed_only_when_merging_is_not_enough():
    data = deck(same=False)
    small, recompressed = shrinker.shrink(data, len(data) * 4 // 5)
    assert recompressed and len(small) <= len(data) * 4 // 5
    with pikepdf.open(io.BytesIO(small)) as after:
        assert len({page.Resources.XObject.Bg.objgen for page in after.pages}) == 5
    assert shrinker.shrink(data, 1000) is None


class Site:
    def current(self):
        return {}


class Drive:
    def __init__(self, data):
        self.data, self.downloads = data, 0

    def files(self):
        return [{"id": "d1", "name": "2027-01-03 slides.pdf", "mimeType": "application/pdf",
                 "size": str(len(self.data)), "modifiedTime": "2026-12-30T12:00:00Z"}]

    def download(self, record):
        self.downloads += 1
        return self.data


def test_the_job_publishes_a_shrunk_copy_and_still_checks_the_original(tmp_path, monkeypatch):
    worker = pytest.importorskip("servers.churchco.worker")
    from servers.website import intake
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    data = deck()
    monkeypatch.setattr(website, "SHRINK_OVER_BYTES", len(data) // 3)
    monkeypatch.setattr(website, "MAX_SLIDES_BYTES", len(data) // 3)
    drive = Drive(data)

    manifest = worker.fetch(drive, Site(), NOW)
    slides = manifest["slides"]
    copy = (tmp_path / "website" / "inbox" / slides["file"]).read_bytes()
    assert hashlib.sha256(copy).hexdigest() == slides["sha256"] and len(copy) < len(data) // 3
    assert slides["source_sha256"] == hashlib.sha256(data).hexdigest() and slides["pages"] == 5
    assert worker.fetch(drive, Site(), NOW)["slides"] == slides and drive.downloads == 1

    changes, _ = intake.build_changes(
        {**manifest, "current": {"slides_sunday": "https://m/old.pdf", "slides_sermons": "https://m/old.pdf"}}, None)
    post = intake.proposal_post("P-TEST", manifest, changes)
    assert any("I'll upload a" in line for line in post)
    approved = {c["field"]: c for c in changes}
    assert worker._folder_changed(drive, approved) is None
    # A file swapped into the inbox and named in the proposal is not one made from the original.
    forged = {k: {**c, "new": f"sha256:{hashlib.sha256(deck(pages=2)).hexdigest()} {slides['name']}"}
              for k, c in approved.items()}
    assert "changed or was removed" in worker._folder_changed(drive, forged)
    drive.data = deck(pages=4)
    assert "changed or was removed" in worker._folder_changed(drive, approved)


def test_objects_referred_to_many_times_are_hashed_once():
    pdf = pikepdf.new()
    node = pdf.make_indirect(pikepdf.Array([1]))
    for _ in range(60):                     # 2**60 paths if each reference were walked again
        node = pdf.make_indirect(pikepdf.Array([node, node]))
    assert len(shrinker._fingerprint(node, {})) == 64


def test_a_file_that_takes_too_long_or_cannot_be_read_fails_in_its_own_process(monkeypatch):
    with pytest.raises(RuntimeError, match="shrinking stopped"):
        shrinker.shrink(b"%PDF-not really", 10)
    monkeypatch.setattr(shrinker, "_SECONDS", 0.001)
    with pytest.raises(subprocess.TimeoutExpired):
        shrinker.shrink(deck(), 10)
