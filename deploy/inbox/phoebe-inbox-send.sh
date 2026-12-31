#!/bin/bash
# The info@ desk's ✅ check, as a Hermes --no-agent job every 5 minutes. It sends what a person
# approved and says so under the post itself. It prints only a problem (no names, no mail text),
# once, to #phoebe-admin-tasks. With no post waiting it does nothing and asks no one anything.
PY=/opt/data/phoebe-state/venv/bin/python
STATE=/opt/data/phoebe-state
ls "$STATE"/inbox_desk/open/*.json >/dev/null 2>&1 || exit 0
errs=$(mktemp 2>/dev/null || echo /tmp/phoebe-inbox-send.err)
marker=$STATE/inbox_desk/last-problem
if env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp LANG=C.UTF-8 PYTHONIOENCODING=utf-8 \
  PYTHONPATH=/opt/tools PHOEBE_STATE_DIR="$STATE" APPROVALS_CONFIG_FILE="$STATE/conventions.yaml" \
  SLACK_ENV_FILE=/opt/data/.env MODEL_ENV_FILE=/opt/data/.env GMAIL_TOKEN_FILE=/opt/secrets/gmail.token \
  GMAIL_SEND_TOKEN_FILE=/opt/secrets/gmail-send.token "$PY" -m servers.gmail.desk 2>"$errs"; then
  rm -f "$marker"
else
  saying="⚠️ The info@ send check had a problem: $(tail -n 1 "$errs")"
  if [ "$(cat "$marker" 2>/dev/null)" != "$saying" ]; then
    printf '%s\n' "$saying"
    printf '%s' "$saying" > "$marker"
  fi
fi
rm -f "$errs"
exit 0
