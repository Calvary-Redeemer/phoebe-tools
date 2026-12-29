#!/bin/bash
# The ✅ on the Life in the Body post, as a Hermes --no-agent job every 5 minutes. It makes a
# Mailchimp draft (never sends) and says so under the post. It prints only a problem, once.
# With no post being watched it does nothing and asks no one anything.
PY=/opt/data/phoebe-state/venv/bin/python
STATE=/opt/data/phoebe-state
ls "$STATE"/body_mail/*.json >/dev/null 2>&1 || exit 0
errs=$(mktemp 2>/dev/null || echo /tmp/phoebe-mail-draft.err)
marker=$STATE/body_mail/last-problem
if env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp LANG=C.UTF-8 PYTHONIOENCODING=utf-8 \
  PYTHONPATH=/opt/tools PHOEBE_STATE_DIR="$STATE" APPROVALS_CONFIG_FILE="$STATE/conventions.yaml" \
  SLACK_ENV_FILE=/opt/data/.env WORKSPACE_TOKEN_FILE=/opt/secrets/workspace.token \
  MAILCHIMP_ENV_FILE=/opt/secrets/mailchimp.env "$PY" -m servers.workspace.body_mail 2>"$errs"; then
  rm -f "$marker"
else
  saying="⚠️ The Mailchimp draft check had a problem: $(tail -n 1 "$errs")"
  if [ "$(cat "$marker" 2>/dev/null)" != "$saying" ]; then
    printf '%s\n' "$saying"
    printf '%s' "$saying" > "$marker"
  fi
fi
rm -f "$errs"
exit 0
