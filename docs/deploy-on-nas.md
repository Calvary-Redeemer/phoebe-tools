# Deploying phoebe-tools on the church NAS

Paths below are on the UGREEN DXP6800 Pro. The Hermes container sees:

| On the NAS | In the container | Access |
|---|---|---|
| `/volume2/docker/hermes/tools` (this repo) | `/opt/tools` | read-only |
| `/volume2/docker/hermes/secrets` | `/opt/secrets` | read-only |
| `/volume2/docker/hermes/data` | `/opt/data` | read-write |

Writable state the tools need (the Python environment, later the approval database)
lives in `/opt/data/phoebe-state`.

## 1. Clone the repo

UGOS has no `git` package, and system packages added by hand can be wiped by UGOS
updates, so git runs in a throwaway `alpine/git` container instead, **as the hermes
user** (uid 1002). Running it as hermes means the files come out owned by hermes, and
git's "dubious ownership" check passes on later pulls. `HOME=/tmp` gives git a writable
home inside that container.

```bash
sudo docker run --rm --user 1002:100 -e HOME=/tmp -v /volume2/docker/hermes:/work -w /work \
  alpine/git clone https://github.com/Calvary-Redeemer/phoebe-tools tools
sudo mkdir -p /volume2/docker/hermes/data/phoebe-state
sudo chown hermes:users /volume2/docker/hermes/data/phoebe-state
```

## 2. Mount it read-only

In `/volume2/docker/hermes/docker-compose.yaml`, under `volumes:` add:

```yaml
      - /volume2/docker/hermes/tools:/opt/tools:ro
```

Then `cd /volume2/docker/hermes && sudo docker compose up -d` (a plain `restart` does
not pick up compose changes).

## 3. Build the Python environment once

`uv` isn't on the container's PATH. Hermes ships it at a versioned path
(`/opt/hermes/tools/uv-<version>-linux-x64/uv`) that changes when Hermes updates, so copy
it into Phoebe's own state folder once and always use that copy:

```bash
sudo docker exec hermes sh -c 'ls -d /opt/hermes/tools/uv-*/uv'      # find the current path
sudo docker exec -u 1002 hermes sh -c 'mkdir -p /opt/data/phoebe-state/bin && \
  cp /opt/hermes/tools/uv-0.13.5-linux-x64/uv /opt/data/phoebe-state/bin/uv && \
  /opt/data/phoebe-state/bin/uv --version'

sudo docker exec -u 1002 \
  -e UV_PROJECT_ENVIRONMENT=/opt/data/phoebe-state/venv \
  -e UV_CACHE_DIR=/opt/data/cache/uv \
  -e UV_PYTHON_INSTALL_DIR=/opt/data/phoebe-state/python \
  hermes /opt/data/phoebe-state/bin/uv --directory /opt/tools sync --frozen --no-dev
```

## 4. List the sheets and calendars Phoebe may read

The `workspace` server takes short names ("preaching_schedule", "church"), never raw
IDs, and looks them up in a file on the NAS. Copy `config/workspace.example.yaml` to your
laptop as `workspace.yaml`, fill in the IDs, then put it in Phoebe's state folder:

```bash
# on your laptop
ssh rskadmin@<nas-tailscale-ip> 'cat > /tmp/workspace.yaml' < workspace.yaml
# on the NAS
sudo install -o hermes -g users -m 600 /tmp/workspace.yaml \
  /volume2/docker/hermes/data/phoebe-state/workspace.yaml && rm /tmp/workspace.yaml
```

Check the token and the file together before involving Phoebe:

```bash
sudo docker exec -u 1002 -w /opt/tools \
  -e WORKSPACE_TOKEN_FILE=/opt/secrets/workspace.token \
  -e WORKSPACE_CONFIG_FILE=/opt/data/phoebe-state/workspace.yaml \
  hermes /opt/data/phoebe-state/venv/bin/python -m servers.workspace.check
```

It prints PASS or FAIL for each sheet and calendar, then every calendar on Phoebe's own
list with its ID. If you don't know a calendar's ID yet, leave `calendars:` with just
`phoebe: "primary"`, run the check, and copy the ID from that list. A calendar shared
directly with phoebe-bot@ normally appears there. One shared with the whole organization
may not, but it can still be read by its ID (Google Calendar > Settings > the calendar >
Integrate calendar > Calendar ID).

## 5. Register the servers with Hermes

In Hermes's config (`/volume2/docker/hermes/data/config.yaml`, which is
`/opt/data/config.yaml` inside the container), add under `mcp_servers:`:

```yaml
mcp_servers:
  pco:
    command: "/opt/data/phoebe-state/bin/uv"
    args: ["--directory", "/opt/tools", "run", "--frozen", "--no-dev",
           "python", "-m", "servers.pco.server"]
    env:
      PCO_ENV_FILE: "/opt/secrets/pco.env"
      PCO_CONVENTIONS_FILE: "/opt/data/phoebe-state/conventions.yaml"
      PHOEBE_STATE_DIR: "/opt/data/phoebe-state"
      UV_PROJECT_ENVIRONMENT: "/opt/data/phoebe-state/venv"
      UV_CACHE_DIR: "/opt/data/cache/uv"
      UV_PYTHON_INSTALL_DIR: "/opt/data/phoebe-state/python"
    tools:
      include: [list_service_types, list_upcoming_plans, get_plan, check_sunday_readiness]
      prompts: false
      resources: false
  workspace:
    command: "/opt/data/phoebe-state/bin/uv"
    args: ["--directory", "/opt/tools", "run", "--frozen", "--no-dev",
           "python", "-m", "servers.workspace.server"]
    env:
      WORKSPACE_TOKEN_FILE: "/opt/secrets/workspace.token"
      WORKSPACE_CONFIG_FILE: "/opt/data/phoebe-state/workspace.yaml"
      PHOEBE_STATE_DIR: "/opt/data/phoebe-state"
      UV_PROJECT_ENVIRONMENT: "/opt/data/phoebe-state/venv"
      UV_CACHE_DIR: "/opt/data/cache/uv"
      UV_PYTHON_INSTALL_DIR: "/opt/data/phoebe-state/python"
    tools:
      include: [read_sheet, list_calendar, preaching_schedule]
      prompts: false
      resources: false
  sermonaudio:
    command: "/opt/data/phoebe-state/bin/uv"
    args: ["--directory", "/opt/tools", "run", "--frozen", "--no-dev",
           "python", "-m", "servers.sermonaudio.server"]
    env:
      SERMONAUDIO_ENV_FILE: "/opt/secrets/sermonaudio.env"
      UV_PROJECT_ENVIRONMENT: "/opt/data/phoebe-state/venv"
      UV_CACHE_DIR: "/opt/data/cache/uv"
      UV_PYTHON_INSTALL_DIR: "/opt/data/phoebe-state/python"
    tools:
      include: [get_latest_sermons, get_sermon]
      prompts: false
      resources: false
```

Hermes passes stdio servers only the variables listed under `env` (plus a safe baseline
like PATH and HOME), so each server sees its own secrets file and nothing else. The
`include` list is an allowlist: a tool added to a server later stays hidden from Phoebe
until its name is added here.

Then in Slack (#phoebe-admin-tasks) send `/reload-mcp`.

## 6. Try it

Ask Phoebe in #phoebe-admin-tasks, one fresh thread per server:

> What service types do we have in Planning Center, and what's in this Sunday's plan?

She should call `list_service_types`, `list_upcoming_plans`, and `get_plan`, and report
the order of service, who's scheduled and confirmed, and any unfilled positions.

> Read the preaching schedule and tell me who is preaching the next three Sundays, then
> list what's on the church calendar for the next two weeks.

She should call `read_sheet` and `list_calendar`.

> What are the three newest sermons on SermonAudio? Give me the full details of the latest.

She should call `get_latest_sermons`, then `get_sermon` with the newest sermon's ID.

## 7. The Sunday readiness check (Job A)

Two tools do the whole check in code, and Phoebe posts the result unchanged:

1. `preaching_schedule` (workspace server) parses the schedule sheet into dated rows and
   saves them to `/opt/data/phoebe-state/cache/preaching_schedule.json`.
2. `check_sunday_readiness` (pco server) reads the next six Sundays' plans,
   `conventions.yaml`, and that saved file, and returns a finished `report`.

The saved file is how the sheet and Planning Center get compared without either server
holding the other's credentials. The check refuses a saved schedule older than 30 minutes
and says so in the report.

The report is short on purpose, because a long one goes unread. It looks like this:

```
*Sun Nov 22* (Friday check)
Genesis 4:17-5.32 | Seeds of Sin & Hope
• Preacher: Pat Doe
• Service Leader: Sam Roe
• Scripture Reader: Lee Poe
• Music Leader: Kit Low
*One fix:* the plan title and sermon item say "4:17-5.32"; it should be "4:17-5:32".
```

The plan title, one line per required position, then what needs fixing (or `✅ Nothing to
fix.`). After that, only when there is something to say: a `*Coming up*` section for later
Sundays with no plan, no preacher, or a disagreement with the schedule sheet, and a section
for unreadable rows in the sheet. It never says who has or hasn't accepted. Every finding is
still returned in `findings` with a stable code, whether the report shows it or not.

**Settings it needs** (both files live in `/volume2/docker/hermes/data/phoebe-state/`):

- `conventions.yaml`: `time_zone` (for example `"America/Denver"`), the title patterns, the
  required positions (listed in the order the report should show them), and optional
  `preacher_aliases`. See `config/conventions.example.yaml`. The file is read on every run, so an edit needs no restart.
- `workspace.yaml`: a `schedule:` block under the schedule sheet, with its own `time_zone`.
  See `config/workspace.example.yaml`.

**Try it by hand** in a fresh Slack thread:

> Run the Sunday readiness check.

**Restrict what scheduled runs can do before scheduling anything.** A scheduled session
uses the tool list set for Hermes's `cron` platform, not the Slack one. In
`data/config.yaml`, under `platform_toolsets:`, add:

```yaml
  cron: [todo]
```

Restart Hermes, then confirm with a one-run job (`--repeat 1`) that asks Phoebe to list
her tools: there should be no terminal, file, code, browser, or web tools.

**Schedule it.** Check your Hermes version's flags first
(`sudo docker exec -u 1002 hermes hermes cron create --help`); these are for v0.22.5:

```bash
PROMPT='Run the Sunday readiness check. Step 1: call the workspace tool preaching_schedule. Step 2: call the pco tool check_sunday_readiness. Step 3: reply with the exact text of its report field and nothing else. If a tool returns an error, reply with that error message and nothing else. Do not change, add, or summarize anything. This job must never be silent: always reply with the report, even when it says everything is ready or it is the same as the last one.'

sudo docker exec -u 1002 hermes hermes cron create "0 9 * * 3" "$PROMPT" \
  --name job-a-wed --deliver slack:<CHANNEL_ID>
sudo docker exec -u 1002 hermes hermes cron create "0 9 * * 5" "$PROMPT" \
  --name job-a-fri --deliver slack:<CHANNEL_ID>
sudo docker exec -u 1002 hermes hermes cron list
```

`hermes cron list` shows each job's next run; confirm it reads 09:00 in your own time zone
(Hermes takes it from `HERMES_TIMEZONE` in `data/.env`). On v0.22.5 a bare schedule like
`2m` repeats forever, and removing a job deletes its saved output, so for a one-off test
use `"every 2m" ... --repeat 1` and read `data/cron/output/<job_id>/` before removing it.

**Why the prompt ends with "must never be silent".** Hermes puts its own instructions in
front of every scheduled prompt, and one of them lets the agent reply `[SILENT]` (nothing is
posted) when there is "nothing new to report". For a readiness check, a missing post has to
mean the job broke, never that all is well. Any job that must always post needs a sentence
like this one. To change the prompt of a job that already exists:
`sudo docker exec -u 1002 hermes hermes cron edit <id> --prompt "$PROMPT"`.

**Post the report as written.** By default Hermes wraps a scheduled post in its own lines: a
`Cronjob Response: <name>` header with the job id above, and "To stop or manage this job,
send me a new message" below. Scheduled runs here have no scheduling tools, so that footer
invites something that cannot happen. In `data/config.yaml` add:

```yaml
cron:
  wrap_response: false
```

Restart Hermes. To see the result without waiting for 9:00, run a job by hand with
`sudo docker exec -u 1002 hermes hermes cron run <id>` (it runs at once and leaves the next
scheduled run alone). Each run's prompt and reply are saved in
`data/cron/output/<job_id>/<date_time>.md`.

## 8. The SermonAudio listing check (Job D)

Job D checks that last Sunday's sermon is on SermonAudio and agrees with the Planning Center
plan, corrects the listing's text when the plan is clearly right, and posts the result. Three
tools run in order, and each reads the small file the one before it saved in
`/opt/data/phoebe-state/cache/`:

1. `sermonaudio.get_latest_sermons` reads the newest listings and saves them.
2. `pco.check_sermon_listing` compares Sunday's listing with Sunday's plan and saves what it
   found, including the fields that should change. It changes nothing.
3. `sermonaudio.apply_listing_fixes` (no arguments) makes those changes if fixing is on, reads
   the listing again, and returns the post.

**When a listing is changed.** Three places say what the sermon was: the plan title, the sermon
item, and the listing. The listing is changed only when the two Planning Center places agree
with each other and the listing differs. If the listing agrees with either one, it is left
alone and the post names the Planning Center place that is the odd one out. Only the title,
Bible text, and speaker can change, each at most once per listing, and the listing as it was
is saved first under `/opt/data/phoebe-state/sermonaudio-fixes/`. This is the one change Phoebe
makes without a ✅ in Slack; the limits are in `servers/sermonaudio/fixes.py`.

**Settings.** Add to `conventions.yaml` (read on every run, so no restart):

```yaml
sermonaudio:
  fix_listings: false          # true lets Phoebe correct the listing herself
  event_type: "Sunday Service"
```

Add to Hermes's `config.yaml` and restart Hermes:

```yaml
  pco:
    tools:
      include: [..., check_sermon_listing]
  sermonaudio:
    env:
      PHOEBE_STATE_DIR: "/opt/data/phoebe-state"
    tools:
      include: [get_latest_sermons, get_sermon, apply_listing_fixes]
```

**Test the write before trusting it.** SermonAudio's update call replaces a listing's text
record, and a missing publish time unpublishes the sermon. Before turning `fix_listings` on,
send one listing back exactly as it was read and confirm nothing moved:
`replace_listing_text(sermon_id, {})` on the client, then read the listing again and compare.

**The post** looks like this, and reads `*Would fix:*` in place of `*Fixed:*` while fixing is off:

```
*SermonAudio · Sun Nov 22* (Monday check)
Genesis 4:17-5:32 | Seeds of Sin & Hope
Pat Example · Foundations in Genesis · 51:40
✅ Matches Sunday's plan.
```

```
*Fixed:* the passage said "Isaiah 9:1-17"; the plan title and sermon item both say "Isaiah 9:1-7".
*To do:* Upload the audio to the SermonAudio listing.
```

**Schedule it** (Sunday 4:00 pm and Monday 9:00 am, church time):

```bash
sudo docker exec -u 1002 hermes hermes cron create "0 16 * * 0" "<prompt>" --name job-d-sun --deliver slack:<channel id>
sudo docker exec -u 1002 hermes hermes cron create "0 9 * * 1" "<prompt>" --name job-d-mon --deliver slack:<channel id>
```

The prompt, the same for both:

> Run the SermonAudio check. Step 1: call the sermonaudio tool get_latest_sermons with count 8.
> Step 2: call the pco tool check_sermon_listing. Step 3: call the sermonaudio tool
> apply_listing_fixes with no arguments. Step 4: reply with the exact text of its report field
> and nothing else. If a tool returns an error, reply with that error message and nothing else.
> Do not change, add, or summarize anything. This job must never be silent: always reply with
> the report, even when it says everything matches or it is the same as the last one.

## Updating

```bash
sudo docker run --rm --user 1002:100 -e HOME=/tmp \
  -v /volume2/docker/hermes/tools:/git -w /git alpine/git pull
# if uv.lock changed, rerun step 3; then /reload-mcp in Slack
```
