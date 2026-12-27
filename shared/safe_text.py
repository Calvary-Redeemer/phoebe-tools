"""Make outside text (a sender's name, a model's words) safe to put in a post.

Two dangers beyond ordinary markup: a Slack mention or link, and Hermes's "MEDIA:/path" marker,
which makes it upload that file from the NAS. Everything here works from a short list of
allowed characters, so there is no colon, slash, angle bracket or "@" to build either from.
"""
from __future__ import annotations

import re
import unicodedata

ALLOWED = " ,.'’&()-?"
# Spaced out, odd-cased or with a full-width colon. Used on a whole post as a last check.
_MEDIA = re.compile(r"(?i)m[\W_]*e[\W_]*d[\W_]*i[\W_]*a(\s*)[:︓﹕：]")


# Other characters that show nothing and so can split a word (fillers, joiners, variation selectors).
_UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\uffa0\ufe00-\ufe0f\U000e0000-\U000e0fff]")


def fold(text: str) -> str:
    """NFKC, without invisible characters (zero-width and the like) that split words."""
    text = unicodedata.normalize("NFKC", str(text))
    return "".join(c for c in text if unicodedata.category(c) != "Cf" and not _UNSEEN.match(c))


def plain(text: str, limit: int) -> str:
    text = " ".join(fold(text).split())
    text = "".join(c for c in text if c.isalnum() or c in ALLOWED)
    text = re.sub(r"(?i)\b(?:https?|www)\S*", " ", text)
    # Done after filtering, so nothing can rejoin: without "x.y" there is no link to click.
    text = re.sub(r"(?<=\w)\.+(?=\w)", " ", text)
    text = " ".join(text.split()).strip(" .,-")
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0]
    return text


def scrub(post: str) -> str:
    """Take the colon off any "media:" in a finished post, however it is spelled."""
    return _MEDIA.sub(lambda m: m.group(0)[:-1], post)
