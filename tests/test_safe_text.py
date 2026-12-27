import pytest

from servers.gmail.summarize import clean_topic
from shared.safe_text import plain, scrub

HOSTILE = [
    "MEDIA:/opt/secrets/gmail.token", "media: /opt/secrets/pco.env", "MeDiA\n:/etc/passwd",
    "M E D I A : /opt/secrets/x", "ＭＥＤＩＡ：／opt／secrets", "MEDIA﹕/opt/x", "m-e-d-i-a:/opt/x",
    "<!channel> <http://bad.example|click> @here *bold* `code`", "see bad.example.com/x now",
]


@pytest.mark.parametrize("hostile", HOSTILE)
def test_outside_text_cannot_carry_a_marker_mention_or_link(hostile):
    for got in (plain(hostile, 90), clean_topic(hostile, hostile)):
        for bad in (":", "/", "<", ">", "@", "*", "`", "\n", "bad.example"):
            assert bad not in got


def test_ordinary_words_survive():
    assert plain("Pat O'Neil-Smith (Scouts)", 40) == "Pat O'Neil-Smith (Scouts)"


@pytest.mark.parametrize("text", ["MEDIA:/x", "Media :/x", "m e d i a: /x", "MEDIA：/x", "social media: hi"])
def test_a_finished_post_is_checked_once_more(text):
    assert "media:" not in scrub(text).lower().replace(" ", "").replace("：", ":")


@pytest.mark.parametrize("text", ["evil.:com", "evil.<>com", "evil.\u200bcom", "evil..xyz", "pay.evil.top/now"])
def test_filtering_cannot_put_a_link_together(text):
    import re
    assert not re.search(r"\w\.\w", plain(text, 90))
    assert not re.search(r"\w\.\w", clean_topic(text, text))


@pytest.mark.parametrize("hidden", ["\u034f", "\ufe0f", "\u3164", "\U000e0100"])
def test_unseen_characters_do_not_split_a_word(hidden):
    assert plain(f"gi{hidden}ft cards", 90) == "gift cards"
