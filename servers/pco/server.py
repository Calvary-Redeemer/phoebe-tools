"""Planning Center MCP server for Phoebe (read-only, Week 2).

Run by Hermes as a stdio subprocess:

    uv --directory /opt/tools run --frozen python -m servers.pco.server

Environment (set in Hermes's config.yaml under mcp_servers.pco.env):
    PCO_ENV_FILE=/opt/secrets/pco.env                               # PCO_APP_ID and PCO_SECRET
    PCO_CONVENTIONS_FILE=/opt/data/phoebe-state/conventions.yaml    # how this church writes its plans
    PHOEBE_STATE_DIR=/opt/data/phoebe-state                         # where the parsed preaching schedule and
                                                                    # the saved SermonAudio listings are kept

Every tool here only reads. The one change Phoebe makes in Planning Center, putting a song
title in quotes, is never a tool: a scheduled check proposes it, a person approves it with a
✅ in Slack, and a script applies it (shared/approvals.py, servers/pco/approved.py). Tools
return only what the Sunday checks need: no emails, phone numbers, addresses, or decline reasons.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from servers.pco.client import PCOClient, PCOError
from servers.pco.conventions import ConventionsError, load_conventions
from servers.pco.listing import check_listing, last_sunday
from servers.pco.readiness import plan_date, run_check, upcoming_sundays
from shared import approvals
from shared.cache import CacheError, read_json, write_json
from shared.schedule_cache import read_cache
from shared.safe_text import scrub

mcp = FastMCP(
    "pco",
    instructions=(
        "Read-only access to Calvary Redeemer's Planning Center Services. "
        "For the Sunday readiness check, first run the workspace tool preaching_schedule, then "
        "check_sunday_readiness, and post its `report` text exactly as returned. For other questions "
        "use list_service_types to find the Sunday service type ID, then list_upcoming_plans and "
        "get_plan. These tools cannot change anything."
    ),
)

_client: PCOClient | None = None

STATUS_WORDS = {"C": "confirmed", "U": "unconfirmed", "D": "declined"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def client() -> PCOClient:
    """Create the PCO client on first use, so the server starts even before credentials are tested."""
    global _client
    if _client is None:
        try:
            _client = PCOClient.from_env()
        except Exception as exc:  # MissingSecret, unreadable file
            raise ToolError(str(exc)) from exc
    return _client


def _fetch(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except PCOError as exc:
        raise ToolError(str(exc)) from exc


def _attrs(record: dict, keys: list[str]) -> dict[str, Any]:
    a = record.get("attributes", {})
    return {"id": record.get("id"), **{k: a.get(k) for k in keys}}


@mcp.tool
def list_service_types() -> list[dict]:
    """List the church's Planning Center service types (e.g. Sunday Morning) with their IDs."""
    rows = _fetch(client().get_all, "/services/v2/service_types")
    return [_attrs(r, ["name", "frequency"]) for r in rows]


@mcp.tool
def list_upcoming_plans(service_type_id: str, count: int = 6) -> list[dict]:
    """List the next `count` plans (default 6, max 26) for a service type, soonest first."""
    count = max(1, min(int(count), 26))
    rows = _fetch(
        client().get_all,
        f"/services/v2/service_types/{service_type_id}/plans",
        {"filter": "future", "order": "sort_date", "per_page": count},
        limit=count,
    )
    return [
        _attrs(r, ["dates", "sort_date", "title", "series_title", "items_count",
                   "needed_positions_count", "planning_center_url"])
        for r in rows
    ]


@mcp.tool
def get_plan(service_type_id: str, plan_id: str) -> dict:
    """Everything the Sunday readiness check needs for one plan: order of service, who is
    scheduled and whether they've confirmed, positions still unfilled, and plan notes."""
    return _plan_detail(service_type_id, plan_id)


def _plan_detail(service_type_id: str, plan_id: str) -> dict:
    base = f"/services/v2/service_types/{service_type_id}/plans/{plan_id}"
    c = client()
    plan = _fetch(c.get, base)["data"]
    items = _fetch(c.get_all, f"{base}/items")
    team = _fetch(c.get_all, f"{base}/team_members", {"filter": "not_deleted"})
    needed = _fetch(c.get_all, f"{base}/needed_positions")
    notes = _fetch(c.get_all, f"{base}/notes")

    return {
        "plan": _attrs(plan, ["dates", "sort_date", "title", "series_title", "planning_center_url"]),
        "items": sorted(
            (_attrs(i, ["sequence", "title", "item_type", "description", "service_position",
                        "length", "key_name"]) for i in items),
            key=lambda x: (x.get("sequence") is None, x.get("sequence") or 0),
        ),
        "team": [
            {
                "name": t.get("attributes", {}).get("name"),
                "position": t.get("attributes", {}).get("team_position_name"),
                "status": STATUS_WORDS.get(t.get("attributes", {}).get("status"),
                                           t.get("attributes", {}).get("status")),
            }
            for t in team
        ],
        "unfilled_positions": [
            {"position": n.get("attributes", {}).get("team_position_name"),
             "quantity": n.get("attributes", {}).get("quantity")}
            for n in needed
        ],
        "notes": [_attrs(n, ["category_name", "content"]) for n in notes],
    }


@mcp.tool
def check_sunday_readiness(weeks: int = 6) -> dict:
    """Run the Sunday readiness check: this Sunday's plan in full, and the following Sundays
    for gaps, `weeks` Sundays in all (default 6, max 12). Every check is decided here from
    conventions.yaml, with dates worked out in the church's own time zone. Run the workspace
    tool preaching_schedule first so the schedule sheet can be compared. Post the returned
    `report` text exactly as it is: do not reword, shorten, or add to it. Changes nothing."""
    return _sunday_readiness(weeks, propose=False)


def sunday_readiness_for_job(weeks: int = 6) -> dict:
    """What the scheduled job runs (job_post.py). The same check; in addition, song titles that
    only need quotes are saved as a proposal and the post ends with the line to approve.
    Asked in chat, the check never makes a proposal."""
    result = _sunday_readiness(weeks, propose=True)
    return {**result, "report": scrub(result["report"])}    # it quotes plan and schedule text


def _sunday_readiness(weeks: int, propose: bool) -> dict:
    weeks = max(1, min(int(weeks), 12))
    try:
        conv = load_conventions()
    except ConventionsError as exc:
        raise ToolError(str(exc)) from exc
    now = _now()
    today = now.astimezone(conv.zone).date()
    c = client()

    types = _fetch(c.get_all, "/services/v2/service_types")
    wanted = conv.service_type_name.strip().casefold()
    match = [t for t in types if (t.get("attributes", {}).get("name") or "").strip().casefold() == wanted]
    if not match:
        names = ", ".join(sorted(t.get("attributes", {}).get("name") or "?" for t in types))
        raise ToolError(f"No Planning Center service type is named \"{conv.service_type_name}\". "
                        f"Service types: {names}. Fix service_type_name in conventions.yaml.")
    service_type_id = match[0]["id"]

    rows = _fetch(
        c.get_all,
        f"/services/v2/service_types/{service_type_id}/plans",
        {"filter": "future", "order": "sort_date", "per_page": 25},
        limit=25,
    )
    sundays = set(upcoming_sundays(today, weeks))
    plans: dict = {}
    for row in rows:
        when = plan_date(row.get("attributes", {}), conv)
        if when in sundays and when not in plans:
            plans[when] = _plan_detail(service_type_id, row["id"])
            plans[when]["plan"]["service_type_id"] = service_type_id     # a proposed change has to name it

    schedule, reason = read_cache(now=now)
    return run_check(today, weeks, plans, conv, schedule, reason, _proposer("job-a", now) if propose else None)


LISTINGS_FILE = "sermonaudio_latest.json"     # written by the sermonaudio server's get_latest_sermons
CHECK_FILE = "sermon_check.json"              # written here; read by the sermonaudio server when it fixes a listing


def _proposer(made_by: str, now: datetime):
    """The callback a scheduled check uses to save a change for a person's ✅ (shared/approvals.py).
    None when the ✅ gate is off or its settings can't be read: the check then only reports."""
    try:
        config = approvals.load_config()
    except approvals.ApprovalError:
        return None
    if not config.enabled:
        return None

    def propose(kind: str, about: str, changes: list[dict]) -> str | None:
        try:
            return approvals.propose(kind, about, changes, made_by, now, config)
        except approvals.ApprovalError:
            return None
    return propose


@mcp.tool
def check_sermon_listing() -> dict:
    """Check that last Sunday's sermon is on SermonAudio and agrees with the Planning Center plan
    (passage, sermon title, speaker; audio and series are noted). Run the sermonaudio tool
    get_latest_sermons first: this reads the listings it saved. Decides in code which fields of
    the listing, if any, should change, and saves that list for the sermonaudio server. Changes
    nothing itself. Post the returned `report` text exactly as it is."""
    return _sermon_listing_check(propose=False)


def sermon_listing_check_for_job() -> dict:
    """What the scheduled job runs (job_post.py). The same check; in addition, a change that
    needs a person's ✅ is saved as a proposal and the post ends with the line to approve.
    Asked in chat, the check never makes a proposal."""
    return _sermon_listing_check(propose=True)


def _sermon_listing_check(propose: bool) -> dict:
    try:
        conv = load_conventions()
    except ConventionsError as exc:
        raise ToolError(str(exc)) from exc
    now = _now()
    today = now.astimezone(conv.zone).date()
    sunday = last_sunday(today)

    saved, reason = read_json(LISTINGS_FILE, what="SermonAudio's listings", rerun="get_latest_sermons", now=now)
    if saved is None:
        from shared.listing_report import render
        result = {"sunday": sunday.isoformat(), "run_day": f"{today:%A}", "fix_listings": conv.fix_listings,
                  "sermon_id": None, "listing": None, "matches": False, "findings": [], "fixes": [],
                  "unreadable": reason}
        result["report"] = render(result)
        return result

    c = client()
    types = _fetch(c.get_all, "/services/v2/service_types")
    wanted = conv.service_type_name.strip().casefold()
    match = [t for t in types if (t.get("attributes", {}).get("name") or "").strip().casefold() == wanted]
    if not match:
        raise ToolError(f"No Planning Center service type is named \"{conv.service_type_name}\". "
                        "Fix service_type_name in conventions.yaml.")
    service_type_id = match[0]["id"]
    base = f"/services/v2/service_types/{service_type_id}/plans"
    # On the afternoon of its own date a plan may sit in either list, so look in both.
    rows = (_fetch(c.get_all, base, {"filter": "past", "order": "-sort_date", "per_page": 6}, limit=6)
            + _fetch(c.get_all, base, {"filter": "future", "order": "sort_date", "per_page": 3}, limit=3))
    by_day: dict = {}
    for row in rows:
        when = plan_date(row.get("attributes", {}), conv)
        if when is not None and when not in by_day:
            by_day[when] = row
    row = by_day.get(sunday)
    detail = _plan_detail(service_type_id, row["id"]) if row else None
    earlier = by_day.get(sunday - timedelta(days=7))
    previous_series = (earlier or {}).get("attributes", {}).get("series_title") if earlier else None

    result = check_listing(today, sunday, detail, previous_series, saved.get("sermons") or [], conv,
                           _proposer("job-d", now) if propose else None)
    try:
        write_json(CHECK_FILE, {"generated_at": now.isoformat(timespec="seconds"), **result})
        result["saved"] = True
    except CacheError as exc:
        result["saved"] = False
        result["save_problem"] = str(exc)
    return result


if __name__ == "__main__":
    mcp.run()
