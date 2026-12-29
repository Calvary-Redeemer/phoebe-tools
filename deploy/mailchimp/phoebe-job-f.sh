#!/bin/bash
# Job F (the Life in the Body draft) as a Hermes --no-agent job. Whatever this prints is posted to
# #phoebe-admin-tasks exactly as printed, so it prints nothing only when she
# posted it herself. No AI. Reads both calendars and
# Sunday's plan, then makes a Google Doc in Phoebe's own Drive folder. Nothing is emailed.
PY=/opt/data/phoebe-state/venv/bin/python
STATE=/opt/data/phoebe-state
SHARE_WITH=info@redeemercolorado.com      # who can open and edit the draft
base=(env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp LANG=C.UTF-8 PYTHONIOENCODING=utf-8
      PYTHONPATH=/opt/tools PHOEBE_STATE_DIR="$STATE")
errs=$(mktemp 2>/dev/null || echo /tmp/phoebe-job-f.err)
: > "$errs"
fail() {
  reason=$(tail -n 1 "$errs" 2>/dev/null)
  printf '%s\n' "⚠️ The Life in the Body draft wasn't made ($1): ${reason:-no reason given}"
  rm -f "$errs"
  exit 0
}

"${base[@]}" PCO_ENV_FILE=/opt/secrets/pco.env PCO_CONVENTIONS_FILE="$STATE/conventions.yaml" \
  "$PY" -m servers.pco.body_facts >/dev/null 2>>"$errs" || fail "reading Planning Center"

# Optional: CFC's monthly email. If this fails, the draft keeps a blank for it.
"${base[@]}" GMAIL_TOKEN_FILE=/opt/secrets/gmail.token PCO_CONVENTIONS_FILE="$STATE/conventions.yaml" \
  "$PY" -m servers.gmail.cfc >/dev/null 2>>"$errs"

report=$("${base[@]}" WORKSPACE_TOKEN_FILE=/opt/secrets/workspace.token \
  WORKSPACE_CONFIG_FILE="$STATE/workspace.yaml" BODY_SHARE_WITH="$SHARE_WITH" \
  APPROVALS_CONFIG_FILE="$STATE/conventions.yaml" SLACK_ENV_FILE=/opt/data/.env \
  "$PY" -m servers.workspace.body_doc 2>>"$errs")
rc=$?
if [ -z "$report" ] && [ "$rc" != 0 ]; then fail "making the doc"; fi
# Empty when Phoebe posted it herself, so she can watch it for the ✅ (Mailchimp drafts).
[ -z "$report" ] || printf '%s\n' "$report"
rm -f "$errs"
exit 0
