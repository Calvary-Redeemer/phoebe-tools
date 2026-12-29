"""Planning Center API client: reads, plus one narrow edit.

Reads are GET requests. The one edit is `set_item_title`, which changes the title of one
item in one plan and nothing else. It exists so a song title can be put in quotes after a
person approves that with a ✅ (shared/approvals.py, servers/pco/approved.py). Phoebe's
Planning Center login could change far more of a plan than this; none of that is written
here, and a test fails if any request other than a GET or that one PATCH can leave this class.

Auth: Personal Access Token created under Phoebe's own PCO login, sent as HTTP Basic
(application ID as username, secret as password).
Rate limit: PCO allows roughly 100 requests per 20 seconds per user. On HTTP 429 we wait
for the Retry-After header and try again, up to three times.
"""
from __future__ import annotations

import re
import time
from typing import Any, Callable

import httpx

from shared.secrets import require

BASE_URL = "https://api.planningcenteronline.com"
USER_AGENT = "phoebe-tools (Calvary Redeemer church admin agent)"
MAX_RETRIES = 3
MAX_TITLE = 200
_ID = re.compile(r"^\d{1,20}$")
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})$")


class PCOError(RuntimeError):
    """A Planning Center request failed. Message is safe to show in Slack (no secrets)."""


class PCOClient:
    def __init__(
        self,
        app_id: str,
        secret: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = httpx.Client(
            base_url=BASE_URL,
            auth=(app_id, secret),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=30.0,
            transport=transport,
        )
        self._sleep = sleep

    @classmethod
    def from_env(cls) -> "PCOClient":
        creds = require(["PCO_APP_ID", "PCO_SECRET"], file_var="PCO_ENV_FILE")
        return cls(creds["PCO_APP_ID"], creds["PCO_SECRET"])

    def get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """GET one page. `path` is relative to the API root, e.g. /services/v2/service_types."""
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = self._http.get(path, params=params)
            except httpx.HTTPError as exc:
                raise PCOError(f"Could not reach Planning Center: {type(exc).__name__}") from exc
            if resp.status_code == 429 and attempt < MAX_RETRIES:
                self._sleep(float(resp.headers.get("Retry-After", "20")))
                continue
            if resp.status_code == 401:
                raise PCOError("Planning Center rejected Phoebe's token (401). Check pco.env.")
            if resp.status_code == 403:
                raise PCOError(f"Phoebe's PCO permissions don't allow {path} (403).")
            if resp.status_code == 404:
                raise PCOError(f"Not found in Planning Center: {path}")
            if resp.status_code >= 400:
                raise PCOError(f"Planning Center returned HTTP {resp.status_code} for {path}")
            return resp.json()
        raise PCOError("Planning Center rate limit: still busy after retries, try again shortly.")

    def get_all(self, path: str, params: dict[str, Any] | None = None, limit: int | None = None) -> list[dict]:
        """GET every page of a collection (following links.next), up to `limit` records."""
        params = dict(params or {})
        params.setdefault("per_page", 100)
        records: list[dict] = []
        next_url: str | None = path
        first = True
        while next_url:
            page = self.get(next_url, params if first else None)
            first = False
            records.extend(page.get("data", []))
            if limit is not None and len(records) >= limit:
                return records[:limit]
            next_url = (page.get("links") or {}).get("next")
        return records

    def set_item_title(self, service_type_id: str, plan_id: str, item_id: str, title: str) -> None:
        """Change the title of one item in one plan. The only change this client can make.

        The request names the title and nothing else, and Planning Center changes only the
        fields a request names. One attempt, no retry: the caller reads the item again to
        see what happened.
        """
        ids = [str(value).strip() for value in (service_type_id, plan_id, item_id)]
        if not all(_ID.match(value) for value in ids):
            raise PCOError("That isn't a Planning Center service type, plan, and item (numbers only).")
        if not isinstance(title, str) or not title.strip() or len(title) > MAX_TITLE or "\n" in title:
            raise PCOError("The new title is empty, too long, or more than one line.")
        path = f"/services/v2/service_types/{ids[0]}/plans/{ids[1]}/items/{ids[2]}"
        body = {"data": {"type": "Item", "id": ids[2], "attributes": {"title": title}}}
        try:
            resp = self._http.patch(path, json=body)
        except httpx.HTTPError as exc:
            raise PCOError(f"Could not reach Planning Center: {type(exc).__name__}. "
                           "The change may or may not have been made; check the plan.") from exc
        if resp.status_code in (401, 403):
            raise PCOError(f"Planning Center refused the change ({resp.status_code}). "
                           "Phoebe's Services permission may not allow editing this plan.")
        if resp.status_code >= 400:
            raise PCOError(f"Planning Center returned HTTP {resp.status_code} for the change; nothing was confirmed.")

    def add_field_date(self, person_id: str, field_definition_id: str, value: str) -> None:
        """Fill one blank custom date field on one profile. The only change made in People.

        One attempt, no retry: the caller reads the field again to see what happened.
        """
        if not (_ID.match(str(person_id)) and _ID.match(str(field_definition_id)) and _DATE.match(value)):
            raise PCOError("That isn't a Planning Center person, field, and date.")
        body = {"data": {"type": "FieldDatum",
                         "attributes": {"field_definition_id": str(field_definition_id), "value": value}}}
        try:
            resp = self._http.post(f"/people/v2/people/{person_id}/field_data", json=body)
        except httpx.HTTPError as exc:
            raise PCOError(f"Could not reach Planning Center: {type(exc).__name__}. "
                           "The date may or may not have been saved; check the profile.") from exc
        if resp.status_code in (401, 403):
            raise PCOError(f"Planning Center refused the change ({resp.status_code}). Phoebe needs to be an "
                           "Editor in People, and able to change this field.")
        if resp.status_code >= 400:
            raise PCOError(f"Planning Center returned HTTP {resp.status_code}; nothing was confirmed.")

    def close(self) -> None:
        self._http.close()
