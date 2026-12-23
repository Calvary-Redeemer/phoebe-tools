"""Step 1 of Job E: save what Planning Center says about last Sunday's service, so the
YouTube step (which holds no Planning Center token) can name the video from it. Reads only.

    python -m servers.pco.sunday_facts          (prints nothing)
"""
from __future__ import annotations

import sys
from datetime import date, datetime

from servers.pco import server
from servers.pco.conventions import Conventions, load_conventions
from servers.pco.listing import last_sunday, plan_says
from servers.pco.readiness import _loose, plan_date
from shared.cache import write_json
from shared.passages import passage_key

FILE = "sunday_facts.json"


def facts(sunday: date, detail: dict | None, conv: Conventions) -> dict:
    """The sermon's passage, title, preacher and series. `problem` says why they can't be used."""
    out: dict = {"sunday": sunday.isoformat()}
    if detail is None:
        return {**out, "problem": "there's no Sunday plan in Planning Center"}
    says = plan_says(detail, conv)
    item, title = says["sermon_item"], says["plan_title"]
    best = item or title
    if not best:
        return {**out, "problem": "the plan has no readable passage and sermon title"}
    if item and title and (passage_key(item["passage"]) != passage_key(title["passage"])
                           or _loose(item["title"]) != _loose(title["title"])):
        return {**out, "problem": "the plan title and the sermon item disagree"}
    preacher = (item or {}).get("preacher") or (says["position"][0] if len(says["position"]) == 1 else "")
    if not preacher:
        return {**out, "problem": "the plan doesn't name one preacher"}
    reading = None
    for row in detail.get("items", []):
        match = conv.reading_title.match(row.get("title") or "") if conv.reading_title else None
        if match:
            reading = match.group("passage").strip()
    communion = any(t.casefold() in (row.get("title") or "").casefold()
                    for t in conv.communion_terms for row in detail.get("items", []))
    return {**out, "passage": best["passage"], "title": best["title"], "preacher": preacher,
            "series": says["series"], "reading": reading, "communion": communion}


def read_sunday(sunday: date, conv: Conventions) -> dict | None:
    c = server.client()
    types = server._fetch(c.get_all, "/services/v2/service_types")
    wanted = conv.service_type_name.strip().casefold()
    match = [t for t in types if (t.get("attributes", {}).get("name") or "").strip().casefold() == wanted]
    if not match:
        raise RuntimeError(f"No Planning Center service type is named \"{conv.service_type_name}\".")
    base = f"/services/v2/service_types/{match[0]['id']}/plans"
    rows = (server._fetch(c.get_all, base, {"filter": "past", "order": "-sort_date", "per_page": 6}, limit=6)
            + server._fetch(c.get_all, base, {"filter": "future", "order": "sort_date", "per_page": 3}, limit=3))
    for row in rows:
        if plan_date(row.get("attributes", {}), conv) == sunday:
            return server._plan_detail(match[0]["id"], row["id"])
    return None


def main() -> int:
    try:
        conv = load_conventions()
        now = datetime.now(conv.zone)
        sunday = last_sunday(now.date())
        write_json(FILE, {"generated_at": now.isoformat(timespec="seconds"),
                          **facts(sunday, read_sunday(sunday, conv), conv)})
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
