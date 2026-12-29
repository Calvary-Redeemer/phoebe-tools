#!/bin/bash
# Job C (info@ triage) as a Hermes --no-agent job. Whatever this prints is posted to
# #phoebe-admin-tasks exactly as printed; nothing new means no output and no post.
# Mail is sorted by fixed rules. With a `desk:` block in inbox.yaml each email is posted with a
# drafted reply or forward (servers/gmail/desk.py). This job reads Gmail only; it sends nothing.
# With --counts [--days N] it prints numbers per category only and remembers nothing.
PY=/opt/data/phoebe-state/venv/bin/python
STATE=/opt/data/phoebe-state
FAILED=$STATE/cache/inbox_failed
errs=$(mktemp 2>/dev/null || echo /tmp/phoebe-job-c.err)

report=$(env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp LANG=C.UTF-8 PYTHONIOENCODING=utf-8 \
  PYTHONPATH=/opt/tools PHOEBE_STATE_DIR="$STATE" GMAIL_TOKEN_FILE=/opt/secrets/gmail.token INBOX_WEBHOOK_FILE=/opt/secrets/inbox_webhook \
  SLACK_ENV_FILE=/opt/data/.env MODEL_ENV_FILE=/opt/data/.env \
  "$PY" -m servers.gmail.inbox_job "$@" 2>"$errs")
status=$?

if [ "$status" = 0 ]; then
  [ -n "$report" ] && printf '%s\n' "$report"
  rm -f "$FAILED"
else
  reason=$(tail -n 1 "$errs" 2>/dev/null)
  line="⚠️ The info@ check didn't run: ${reason:-no reason given}"
  # This runs eight times a day, so the same failure is said once a day.
  today="$(date +%F) $line"
  if [ "$1" = --counts ] || [ "$(cat "$FAILED" 2>/dev/null)" != "$today" ]; then
    printf '%s\n' "$line"
    [ "$1" = --counts ] || { mkdir -p "$STATE/cache" && printf '%s\n' "$today" > "$FAILED"; }
  fi
fi
rm -f "$errs"
exit 0
