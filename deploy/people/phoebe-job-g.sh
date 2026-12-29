#!/bin/bash
# Job G (the weekly People data report) as a Hermes --no-agent job. Whatever this prints is posted
# to #phoebe-admin-tasks exactly as printed; empty output posts nothing, so it prints nothing only when
# Phoebe posted the list herself (join and end dates turned on).
# Installed by deploy/people/deploy.sh in Hermes's scripts folder. Reads People only; changes nothing.
# With --counts it prints numbers only (no names, links, or IDs) and remembers nothing.
PY=/opt/data/phoebe-state/venv/bin/python
STATE=/opt/data/phoebe-state
errs=$(mktemp 2>/dev/null || echo /tmp/phoebe-job-g.err)

report=$(env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp LANG=C.UTF-8 PYTHONIOENCODING=utf-8 \
  PYTHONPATH=/opt/tools PHOEBE_STATE_DIR="$STATE" PCO_ENV_FILE=/opt/secrets/pco.env \
  PCO_CONVENTIONS_FILE="$STATE/conventions.yaml" SLACK_ENV_FILE=/opt/data/.env \
  "$PY" -m servers.pco.people_job "$@" 2>"$errs")
rc=$?

if [ -n "$report" ]; then
  printf '%s\n' "$report"
elif [ "$rc" != 0 ]; then
  reason=$(tail -n 1 "$errs" 2>/dev/null)
  printf '%s\n' "⚠️ The People data check didn't run: ${reason:-no reason given}"
fi
rm -f "$errs"
exit 0
