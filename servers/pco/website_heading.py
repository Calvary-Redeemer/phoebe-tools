"""Job H, step 1: the heading for this Sunday's questions page, from the plan's title.

    python -m servers.pco.website_heading

Prints nothing. Saves website-job/heading.json for servers/website/intake.py, which holds no
Planning Center key. Needs PCO_ENV_FILE, PCO_CONVENTIONS_FILE, PHOEBE_STATE_DIR.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

from servers.pco.client import PCOClient
from servers.pco.conventions import Conventions, load_conventions
from servers.pco.readiness import plan_date
from shared import website
from shared.passages import drop_label


def read_heading(client: PCOClient, conv: Conventions, now: datetime) -> dict:
    sunday = website.coming_sunday(now)
    result = {"sunday": sunday.isoformat(), "heading": None, "problem": None}
    wanted = conv.service_type_name.strip().casefold()
    types = [t for t in client.get_all("/services/v2/service_types")
             if (t.get("attributes", {}).get("name") or "").strip().casefold() == wanted]
    if not types:
        raise RuntimeError(f"No Planning Center service type is named \"{conv.service_type_name}\".")
    plans = client.get_all(f"/services/v2/service_types/{types[0]['id']}/plans",
                           {"filter": "future", "order": "sort_date", "per_page": 6}, limit=6)
    plan = next((p for p in plans if plan_date(p.get("attributes", {}), conv) == sunday), None)
    match = conv.plan_title.match(drop_label(plan["attributes"].get("title"))) if plan else None
    if match:
        result["heading"] = website.heading_for(match.group("passage"), match.group("title"))
    else:
        result["problem"] = ("there is no plan in Planning Center yet" if plan is None else
                             "the plan title isn't in the form Passage | Sermon Title")
    return result


def main() -> int:
    try:
        result = read_heading(PCOClient.from_env(), load_conventions(), datetime.now(timezone.utc))
        website.write_file(website.state_dir() / "website-job" / "heading.json", result)
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
