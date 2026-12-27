"""Make outside text (a sender's name, a model's words) safe to put in a post.

Two dangers beyond ordinary markup: a Slack mention or link, and Hermes's "MEDIA:/path" marker,
which makes it upload that file from the NAS. Everything here works from a short list of
allowed characters, so there is no colon, slash, angle bracket or "@" to build either from.
"""
from __future__ import annotations

import re
import unicodedata

ALLOWED = " ,.'’&()-?"
_LINK = re.compile(r"(?i)\b(?:https?|www)\b\S*|\b[\w-]+\.(?:com|org|net|io|co|us|info|biz|ly|me|ru|xyz)\b\S*")
# Spaced out, odd-cased or with a full-width colon. Used on a whole post as a last check.
_MEDIA = re.compile(r"(?i)m[\W_]*e[\W_]*d[\W_]*i[\W_]*a(\s*)[:︓﹕：]")


def plain(text: str, limit: int) -> str:
    text = " ".join(unicodedata.normalize("NFKC", str(text)).split())
    text = _LINK.sub(" ", text)
    text = "".join(c for c in text if c.isalnum() or c in ALLOWED)
    text = " ".join(text.split()).strip(" .,-")
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0]
    return text


def scrub(post: str) -> str:
    """Take the colon off any "media:" in a finished post, however it is spelled."""
    return _MEDIA.sub(lambda m: m.group(0)[:-1], post)
