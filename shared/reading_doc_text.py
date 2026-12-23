"""The words of Job B's scripture reading doc, its log, and its Slack post."""
from __future__ import annotations

from datetime import date
from html import escape
from urllib.parse import quote_plus

PASTE_HERE = "[Paste the ESV text here]"


def long_day(sunday: str) -> str:
    day = date.fromisoformat(sunday)
    return f"Sunday, {day:%B} {day.day}, {day.year}"


def esv_link(passage: str) -> str:
    plain = passage.replace("–", "-").replace("—", "-")
    return f"https://www.esv.org/{quote_plus(plain, safe=':-')}/"


def _page(body: list[str]) -> str:
    return ("<html><head><meta charset=\"utf-8\"></head>"
            "<body style=\"font-family:Georgia,serif;font-size:18pt;line-height:1.5\">"
            + "".join(body) + "</body></html>")


def reading_html(sunday: str, passages: list[str], readers: list[str]) -> str:
    body = [f"<p style=\"font-size:14pt\">Scripture Reading · {long_day(sunday)}</p>"]
    who = ", ".join(readers) if readers else "________________"
    body.append(f"<p style=\"font-size:14pt\">Reader: {escape(who)}</p>")
    for passage in passages:
        body.append(f"<h1 style=\"font-size:26pt\">{escape(passage)} (ESV)</h1>")
        body.append(f"<p style=\"font-size:11pt\"><a href=\"{escape(esv_link(passage))}\">Open on esv.org</a></p>")
        body.append(f"<p>{PASTE_HERE}</p>")
    return _page(body)


def log_html(entries: list[dict]) -> str:
    rows = [f"<p>{escape(long_day(e['sunday']))}: {escape(e['passage'])}</p>"
            for e in sorted(entries, key=lambda e: e["sunday"], reverse=True)]
    return _page(["<h1>Scripture readings log</h1>",
                  "<p style=\"font-size:11pt\">Phoebe rewrites this page each week, newest first. "
                  "Edits made here are not kept.</p>", *rows])


def post(sunday: str, passages: list[str], links: str, *, already: bool, readers: list[str],
         old_passage: str | None = None) -> str:
    day = date.fromisoformat(sunday)
    lines = [f"*Scripture reading · Sun {day:%b} {day.day}*", "; ".join(passages)]
    if already:
        lines.append(f"<{links}|The doc> is already made.")
    else:
        lines.append(f"<{links}|Open the doc>, paste the ESV text, print it, and set it on the pulpit.")
    if old_passage:
        lines.append(f"The passage changed from {old_passage}, so this is a new doc. Don't print the old one.")
    if not readers:
        lines.append("No one is assigned to read yet; the doc leaves the name blank.")
    return "\n".join(lines)
