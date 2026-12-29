"""Job G as a script: print the weekly People data post.

    python -m servers.pco.people_job            the post, then remember it for next week
    python -m servers.pco.people_job --counts   numbers only; remembers nothing (safe to paste)

Runs from a Hermes "--no-agent" job, so what it prints is the Slack post and no AI sees it.
It always prints something: a ⚠️ line when the check can't run. Needs PCO_ENV_FILE,
PCO_CONVENTIONS_FILE, and PHOEBE_STATE_DIR. It only reads from Planning Center.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

from servers.pco.client import PCOClient
from servers.pco.conventions import load_conventions
from servers.pco.people import find_problems, read_people
from shared import cache, people_report
from shared.safe_text import scrub


def run(counts: bool = False, *, client: PCOClient | None = None, now: datetime | None = None) -> str:
    conventions = load_conventions()
    rules = conventions.people
    now = (now or datetime.now(timezone.utc)).astimezone(conventions.zone)
    if not counts:
        cache.cache_path(people_report.STATE_FILE)        # fail before reading if nowhere to save
    problems = find_problems(read_people(client or PCOClient.from_env(), rules), rules, now)
    if counts:
        return people_report.render_counts(problems)
    post = people_report.render(problems, rules, now, people_report.load_previous())
    try:
        people_report.save(problems, now)
    except cache.CacheError as exc:
        post += f"\n⚠️ {exc} Next week's post won't mark what's new."
    return post


def main(argv: list[str]) -> int:
    if argv not in ([], ["--counts"]):
        print("usage: python -m servers.pco.people_job [--counts]", file=sys.stderr)
        return 2
    try:
        print(scrub(run(counts=bool(argv))))         # it names people as Planning Center has them
    except Exception as exc:
        # Only the messages this code writes are safe to post; anything else could carry data.
        safe = isinstance(exc, RuntimeError)
        print(f"⚠️ The People data check didn't run: {exc if safe else type(exc).__name__}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
