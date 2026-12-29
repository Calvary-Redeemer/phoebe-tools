# phoebe-tools

Least-privilege [MCP](https://modelcontextprotocol.io) tool servers for **Phoebe**, the Hermes
agent that handles church administration for Calvary Redeemer. Formerly `pco-mcp`.

Each server gives Phoebe a short, fixed list of tools for one system, runs as its own
process, and reads only its own credentials file. Phoebe reads and reports on her own;
anything that changes data goes through the ✅ gate (`shared/approvals.py`), which checks
Slack for a ✅ from a person on Phoebe's own post **in code**, not just in her instructions.
(One exception, limited in code instead: text fixes to Sunday's SermonAudio listing when both
Planning Center places agree; see `servers/sermonaudio/fixes.py`.)

| Server | Status | Tools |
|---|---|---|
| `servers/pco` | Read-only | `list_service_types`, `list_upcoming_plans`, `get_plan`, `check_sunday_readiness` (the Sunday readiness check), `check_sermon_listing` (compares Sunday's SermonAudio listing with the plan) |
| `servers/workspace` | Week 2: read-only | `read_sheet`, `list_calendar`, `preaching_schedule` (`create_doc` planned, Week 3) |
| `servers/sermonaudio` | Reads, plus one narrow edit | `get_latest_sermons`, `get_sermon`, `apply_listing_fixes` (corrects the title, Bible text, or speaker of Sunday's listing as the check decided) |
| `servers/gmail` | planned (Week 3) | `list_new_messages`, `get_message` |
| `servers/youtube` | planned (Week 4) | `get_latest_stream`, `get_video`, `propose_video_update` |
| `shared/approvals.py`, `shared/slack_read.py` | The ✅ gate (off unless `approvals.enabled` is true) | Not tools. A scheduled check saves a proposed change and ends its post with "✅ this post and I'll …"; a script with no AI reads Slack (two read calls, nothing else) and applies what a person approved: song titles put in quotes (`servers/pco/approved.py`), a passage added to a SermonAudio title (`servers/sermonaudio/approved.py`) |

The info@ desk (`servers/gmail/desk.py`, not a tool) sends an email only after a ✅ on its own post.

There is no delete tool, no send tool that skips approval, and nothing for Giving,
permissions, or member records.

## This repo is public

Never commit: tokens or `.env` files, OAuth client JSON, the approver list, sheet or
channel IDs, `conventions.yaml`, `workspace.yaml`, exported plans, or anything with members' names or
contact details. Those live on the NAS under `/volume2/docker/hermes/` (see
`docs/deploy-on-nas.md`). `.gitignore` blocks the common cases; check `git status`
before every commit anyway.

## Develop and test

```bash
uv sync
uv run pytest
```

Tests use mocked HTTP; they never call Planning Center, Google, or SermonAudio.

## Deploy

See [`docs/deploy-on-nas.md`](docs/deploy-on-nas.md).

## Reference

`docs/` holds Planning Center's getting-started notes and the Services API (2018-11-01)
resource index and OpenAPI spec.

## Join and end dates (People)

With `approvals.kinds.member_date: true`, the Monday People post says how to fill a date: reply in
its thread with `Joined: Ann Example 3/14/2019` or `Ended: Bob Sample 5/1/2024`, and an approver
✅s the reply. `servers/pco/people_dates.py` fills only blank fields, and only for people the check
shows as missing that date. Phoebe needs to be an Editor in Planning Center People. Turn on with
`deploy/people/deploy.sh`.


## Mailchimp draft of Life in the Body

With `approvals.kinds.mail_draft: true`, an approver ✅s the Thursday "Life in the Body draft" post
once the doc is filled in, and Phoebe makes a Mailchimp **draft** from it. There is no send call;
a person sends it in Mailchimp. Turn on with `deploy/mailchimp/deploy.sh`.
