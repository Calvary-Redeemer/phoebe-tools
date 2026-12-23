"""Job B, step 1: read this Sunday's scripture reading from Planning Center and save it.

    python -m servers.pco.reading          save it; prints nothing
    python -m servers.pco.reading --show   also print the Sunday, passage, and how many readers

Without --show it prints nothing. Saves cache/scripture_reading.json (the Sunday, its passages, who is reading,
or why there is nothing to make) for servers/workspace/reading_doc.py, which holds the Google
token and no Planning Center key. Needs PCO_ENV_FILE, PCO_CONVENTIONS_FILE, PHOEBE_STATE_DIR.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

from servers.pco.client import PCOClient
from servers.pco.conventions import Conventions, load_conventions
from servers.pco.readiness import _people, plan_date, upcoming_sundays
from shared.cache import write_json
from shared.passages import find_passage, with_colons

READING_FILE = "scripture_reading.json"


def read_reading(client: PCOClient, conv: Conventions, now: datetime) -> dict:
    if conv.reading_title is None:
        raise RuntimeError("conventions.yaml has no scripture_reading_item.title_pattern.")
    today = now.astimezone(conv.zone).date()
    sunday = upcoming_sundays(today, 1)[0]
    result = {"generated_at": now.isoformat(), "sunday": sunday.isoformat(),
              "passages": [], "readers": [], "problem": None}

    wanted = conv.service_type_name.strip().casefold()
    types = [t for t in client.get_all("/services/v2/service_types")
             if (t.get("attributes", {}).get("name") or "").strip().casefold() == wanted]
    if not types:
        raise RuntimeError(f"No Planning Center service type is named \"{conv.service_type_name}\".")
    base = f"/services/v2/service_types/{types[0]['id']}/plans"
    plans = client.get_all(base, {"filter": "future", "order": "sort_date", "per_page": 6}, limit=6)
    plan = next((p for p in plans if plan_date(p.get("attributes", {}), conv) == sunday), None)
    if plan is None:
        result["problem"] = "there is no plan in Planning Center yet"
        return result

    items = sorted(client.get_all(f"{base}/{plan['id']}/items"),
                   key=lambda i: i.get("attributes", {}).get("sequence") or 0)
    for item in items:
        match = conv.reading_title.match((item.get("attributes", {}).get("title") or "").strip())
        passage = find_passage(match.groupdict().get("passage")) if match else None
        if passage:
            result["passages"].append(with_colons(passage))
    if not result["passages"]:
        result["problem"] = "the plan has no scripture reading with a passage"

    team = client.get_all(f"{base}/{plan['id']}/team_members", {"filter": "not_deleted"})
    detail = {"team": [{"name": t.get("attributes", {}).get("name"),
                        "position": t.get("attributes", {}).get("team_position_name"),
                        "status": "declined" if t.get("attributes", {}).get("status") == "D" else "unconfirmed"}
                       for t in team]}
    result["readers"] = _people(detail, conv.reader_position)["unconfirmed"]     # everyone not declined
    return result


def summary(result: dict) -> str:
    """What --show prints: no names."""
    return (f"Sunday {result['sunday']}   passage: {'; '.join(result['passages']) or 'none'}   "
            f"readers assigned: {len(result['readers'])}   problem: {result['problem'] or 'none'}")


def main(argv: list[str] = []) -> int:
    try:
        result = read_reading(PCOClient.from_env(), load_conventions(), datetime.now(timezone.utc))
        write_json(READING_FILE, result)
        if "--show" in argv:
            print(summary(result))
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
