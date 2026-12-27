import hashlib
import io
import json
import os
from datetime import date, datetime, timezone

import httpx
import pytest
from PIL import Image

from servers.pco.sunday_facts import facts
from servers.youtube import approved, chapters, slides, stream_job, thumbnail, transcribe
from servers.youtube.client import YouTubeClient, YouTubeError, check_text
from shared import approvals
from shared.cache import write_json

CHANNEL = "UC_test_channel"
VIDEO = "abcdefghijk"
NOW = datetime(2027, 1, 3, 22, 0, tzinfo=timezone.utc)          # Sun Jan 3, 3 pm Mountain
FACTS = {"sunday": "2027-01-03", "passage": "Genesis 4:1-16", "title": "Cain's Sin & God's Mercy",
         "preacher": "Pat Preacher", "series": "Beginnings", "reading": "Genesis 4:1-16", "communion": True}


def talk(start, seconds, text="we trust jesus and his grace to us today."):
    return [[start + i, start + i + 5, text] for i in range(0, seconds, 5)]


SEGMENTS = ([[0, 30, "la la"], [400, 405, "Our reading is Genesis chapter four."]]
            + talk(600, 1800)
            + [[2600, 2605, "Come to the table and take the bread."], [3000, 3004, "Receive this benediction."]])


class Fake:
    """A stand-in for YouTube that keeps one video's snippet."""

    def __init__(self, channel=CHANNEL, scope="https://www.googleapis.com/auth/youtube.force-ssl"):
        self.scope, self.calls = scope, []
        self.video = {"id": VIDEO, "snippet": {"channelId": channel, "title": "Live", "description": "",
                                               "categoryId": "29", "tags": ["church"]},
                      "liveStreamingDetails": {"actualStartTime": "2027-01-03T17:00:00Z",
                                               "actualEndTime": "2027-01-03T18:00:00Z"}}

    def handler(self, request):
        path = request.url.path
        self.calls.append((request.method, path))
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "t", "scope": self.scope})
        if path.endswith("thumbnails/set"):
            return httpx.Response(200, json={})
        if request.method == "PUT":
            self.video["snippet"].update(json.loads(request.content)["snippet"])
            return httpx.Response(200, json={})
        if path.endswith("channels"):
            return httpx.Response(200, json={"items": [{"id": CHANNEL, "contentDetails": {
                "relatedPlaylists": {"uploads": "UU"}}}]})
        if path.endswith("playlistItems"):
            return httpx.Response(200, json={"items": [{"contentDetails": {"videoId": VIDEO}}]})
        return httpx.Response(200, json={"items": [self.video]})

    def client(self):
        return YouTubeClient("r", "i", "s", CHANNEL, transport=httpx.MockTransport(self.handler))


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("PHOEBE_STATE_DIR", str(tmp_path))
    config = tmp_path / "conventions.yaml"
    config.write_text("approvals:\n  enabled: true\n  channel: C1\n  bot_user: U0BOT1234\n"
                      "  kinds:\n    youtube_video: true\n")
    monkeypatch.setenv("APPROVALS_CONFIG_FILE", str(config))
    write_json("sunday_facts.json", {"generated_at": NOW.isoformat(), **FACTS})
    return tmp_path


def record(state, name="2027-01-03 10-00-00.mkv", started="2027-01-03T10:00:00-07:00"):
    write_json("youtube_transcript.json", {"sunday": "2027-01-03", "recording": name, "size": 1,
                                           "started": started, "duration": 3600, "segments": SEGMENTS})


def test_chapters_from_a_service():
    found = chapters.in_video(chapters.chapters(SEGMENTS, FACTS), 0, 3600)
    assert [label.split(":")[0] for _, label in found] == [
        "Welcome", "Scripture Reading", "Sermon", "Response", "Communion", "Benediction"]
    assert found[0][0] == 0 and found[2][0] == 600


def test_no_sermon_means_no_chapters_or_clips():
    assert chapters.chapters([[0, 10, "hello there friends"]], FACTS) == []
    assert chapters.clips([]) == []


def test_clips_are_short_and_apart():
    picks = chapters.clips(SEGMENTS)
    assert picks and all(30 <= b - a <= 60 for a, b in picks)
    assert all(later[0] - earlier[0] > 300 for earlier, later in zip(picks, picks[1:]))


def test_preview_then_approval_then_publish(state):
    fake = Fake()
    record(state)
    post = stream_job.run(fake.client(), NOW, {"link": "https://example.org/s"}, last=False)
    assert "Genesis 4:1-16 | Cain's Sin & God's Mercy | Pat Preacher" in post
    assert "10:00 Sermon" in post and "✅ this post" in post
    assert "table and take the bread" not in post              # nothing said in the room is posted
    assert {m for m, p in fake.calls if "youtube" in p} == {"GET"}
    assert stream_job.run(fake.client(), NOW, {}, last=True) is None
    proposal = approvals.waiting(NOW)[0]
    approvals.approve(proposal, "U1PERSON1", "1.0", NOW)
    lines = approved.apply_approved(fake.client, NOW, approvals.load_config(), state)
    assert lines[0].startswith("*Done*") and fake.video["snippet"]["title"].startswith("Genesis")
    assert fake.video["snippet"]["tags"] == ["church"]
    assert ("POST", "/upload/youtube/v3/thumbnails/set") in fake.calls
    assert approved.apply_approved(fake.client, NOW, approvals.load_config(), state) == []


def test_a_hand_edit_after_the_preview_is_left_alone(state):
    fake = Fake()
    stream_job.run(fake.client(), NOW, {}, last=True)
    approvals.approve(approvals.waiting(NOW)[0], "U1PERSON1", "1.0", NOW)
    fake.video["snippet"]["title"] = "Typed by a person"
    lines = approved.apply_approved(fake.client, NOW, approvals.load_config(), state)
    assert lines[0].startswith("*Not done*") and fake.video["snippet"]["title"] == "Typed by a person"


def test_waits_for_a_recording_until_three(state):
    early = datetime(2027, 1, 3, 20, 0, tzinfo=timezone.utc)
    write_json("sunday_facts.json", {"generated_at": early.isoformat(), **FACTS})
    assert stream_job.run(Fake().client(), early, {}, last=False) is None
    write_json("sunday_facts.json", {"generated_at": NOW.isoformat(), **FACTS})
    assert "no recording" in stream_job.run(Fake().client(), NOW, {}, last=False)


def test_a_late_recording_gets_a_second_preview(state):
    fake = Fake()
    assert "no recording" in stream_job.run(fake.client(), NOW, {}, last=True)
    record(state)
    assert "Sermon:" in stream_job.run(fake.client(), NOW, {}, last=True)
    assert len(approvals.waiting(NOW)) == 1


def test_recording_from_another_time_gives_no_chapters(state):
    record(state, started="2027-01-03T06:00:00-07:00")
    assert "doesn't line up" in stream_job.run(Fake().client(), NOW, {}, last=True)


def test_another_channels_video_and_wide_tokens_are_refused():
    with pytest.raises(YouTubeError, match="different channel"):
        Fake(channel="other").client().update_video_text(VIDEO, "t", "d")
    with pytest.raises(YouTubeError, match="never hold"):
        Fake(scope="https://www.googleapis.com/auth/youtube.force-ssl x/youtubepartner").client().video(VIDEO)
    with pytest.raises(YouTubeError):
        check_text("x" * 101, "")


def test_finding_the_recording(tmp_path):
    old, new = tmp_path / "2026-12-27 10-00-00.mkv", tmp_path / "2027-01-03 10-00-00.mkv"
    for path in (old, new, tmp_path / "._2027-01-03 10-00-00.mkv"):
        path.write_bytes(b"x")
    later = new.stat().st_mtime + 3600
    assert transcribe.find_recording(tmp_path, date(2027, 1, 3), later) == new
    assert transcribe.find_recording(tmp_path, date(2027, 1, 3), new.stat().st_mtime) is None
    assert transcribe.find_recording(tmp_path / "missing", date(2027, 1, 3), later) is None


def test_thumbnail_is_a_small_png():
    png = thumbnail.render({**FACTS, "title": "A very long sermon title " * 4}, church="Calvary Redeemer")
    assert png.startswith(b"\x89PNG") and len(png) < 2_000_000


def put_slides(state, colour=(200, 30, 30), size=(1440, 810), data=None, sunday="2027-01-03"):
    """What Job H leaves behind: the PDF and a manifest naming it."""
    if data is None:
        out = io.BytesIO()
        Image.new("RGB", size, colour).save(out, "PDF", resolution=72,
                                            save_all=True, append_images=[Image.new("RGB", size, "white")])
        data = out.getvalue()
    inbox = state / "website" / "inbox"
    (inbox / sunday).mkdir(parents=True, exist_ok=True)
    (inbox / sunday / "s.pdf").write_bytes(data)
    (inbox / "manifest.json").write_text(json.dumps({"sunday": sunday, "slides": {
        "id": "abc_1-2", "name": "1-3-27 Sermon Slides.pdf", "file": f"{sunday}/s.pdf",
        "sha256": hashlib.sha256(data).hexdigest()}}))


def proposed_picture(state):
    return Image.open(state / "youtube" / f"{VIDEO}.png").convert("RGB")


def test_thumbnail_is_page_one_of_the_slides(state):
    put_slides(state)
    fake = Fake()
    post = stream_job.run(fake.client(), NOW, {}, last=True)
    assert "the first slide of <https://drive.google.com/file/d/abc_1-2/view|1-3-27 Sermon Slides.pdf>" in post
    picture = proposed_picture(state)
    r, g, b = picture.getpixel((640, 360))
    assert picture.size == (1280, 720) and r > 180 and g < 60 and b < 60
    approvals.approve(approvals.waiting(NOW)[0], "U1PERSON1", "1.0", NOW)
    assert approved.apply_approved(fake.client, NOW, approvals.load_config(), state)[0].startswith("*Done*")


def test_a_photo_like_slide_stays_under_youtubes_limit(state):
    noise = Image.frombytes("RGB", (1280, 720), os.urandom(1280 * 720 * 3))
    out = io.BytesIO()
    noise.save(out, "PDF", resolution=72, quality=95)
    put_slides(state, data=out.getvalue())
    png = slides.render(slides.find(state, date(2027, 1, 3))["path"])
    assert png.startswith(b"\x89PNG") and len(png) < 2_000_000


def test_no_usable_slides_means_the_plain_card(state):
    put_slides(state, sunday="2026-12-27")                       # last week's
    assert "I had no slides" in stream_job.run(Fake().client(), NOW, {}, last=True)
    (state / "youtube" / "state.json").unlink()
    put_slides(state, data=b"%PDF-1.7 not really")
    assert "I couldn't draw the first slide" in stream_job.run(Fake().client(), NOW, {}, last=True)


def test_slides_that_arrive_later_replace_the_plain_card_once(state):
    fake = Fake()
    stream_job.run(fake.client(), NOW, {}, last=True)
    old = approvals.waiting(NOW)[0]["code"]
    put_slides(state)
    post = stream_job.run(fake.client(), NOW, {}, last=True)
    assert "first slide" in post and "replaces my earlier post" in post
    assert [p["code"] for p in approvals.waiting(NOW)] != [old] and len(approvals.waiting(NOW)) == 1
    assert stream_job.run(fake.client(), NOW, {}, last=True) is None
    (state / "website" / "inbox" / "manifest.json").unlink()      # slides gone: say nothing
    assert stream_job.run(fake.client(), NOW, {}, last=True) is None


def test_the_post_attaches_only_the_thumbnail(state):
    write_json("sunday_facts.json", {"generated_at": NOW.isoformat(), **FACTS,
                                     "title": "Grace MEDIA:/opt/secrets/youtube.token"})
    post = stream_job.run(Fake().client(), NOW, {"footer": "media:/etc/hosts"}, last=True)
    lines = post.split("\n")
    assert lines[-1] == f"MEDIA:{state / 'youtube' / f'{VIDEO}.png'}"
    assert "media:" not in "\n".join(lines[:-1]).lower()


def test_facts_need_the_plan_to_agree():
    from servers.pco.conventions import load_conventions
    conv = load_conventions("config/conventions.example.yaml")
    assert facts(date(2027, 1, 3), None, conv)["problem"]


def test_install_check_only_reads(state):
    fake = Fake()
    assert "Sun Jan 03 10:00  Live" in stream_job.check(fake.client())
    assert {m for m, p in fake.calls if "youtube" in p} == {"GET"}
    assert not (state / "youtube").exists()
