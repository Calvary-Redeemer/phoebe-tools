#!/bin/bash
# Join and end dates from the People post's thread, as a Hermes --no-agent job every 5 minutes.
# It fills what a person approved and says so in that thread. It prints only a problem, once.
# With no People post being watched it does nothing and asks no one anything.
PY=/opt/data/phoebe-state/venv/bin/python
STATE=/opt/data/phoebe-state
ls "$STATE"/people_dates/*.json >/dev/null 2>&1 || exit 0
errs=$(mktemp 2>/dev/null || echo /tmp/phoebe-people-dates.err)
marker=$STATE/people_dates/last-problem
if env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp LANG=C.UTF-8 PYTHONIOENCODING=utf-8 \
  PYTHONPATH=/opt/tools PHOEBE_STATE_DIR="$STATE" PCO_CONVENTIONS_FILE="$STATE/conventions.yaml" \
  SLACK_ENV_FILE=/opt/data/.env PCO_ENV_FILE=/opt/secrets/pco.env \
  "$PY" -m servers.pco.people_dates 2>"$errs"; then
  rm -f "$marker"
else
  saying="⚠️ The join/end date check had a problem: $(tail -n 1 "$errs")"
  if [ "$(cat "$marker" 2>/dev/null)" != "$saying" ]; then
    printf '%s\n' "$saying"
    printf '%s' "$saying" > "$marker"
  fi
fi
rm -f "$errs"
exit 0
