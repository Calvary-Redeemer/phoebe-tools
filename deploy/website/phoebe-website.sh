#!/bin/bash
# Job H (sermon slides and questions on the website), Hermes's side, as a --no-agent job.
# Whatever this prints is posted to #phoebe-admin-tasks; when it prints nothing, nothing is.
# Schedule: 3,13,23,33,43,53 6-21 * * *
#
# It holds no website password and no Drive key: the phoebe-website container does the
# downloading and publishing, and this reads what it wrote. Step 1 (Planning Center token
# only) reads the sermon title for the questions heading; step 2 has no credentials.
PY=/opt/data/phoebe-state/venv/bin/python
STATE=/opt/data/phoebe-state
base=(env -i PATH=/usr/local/bin:/usr/bin:/bin HOME=/tmp LANG=C.UTF-8 PYTHONIOENCODING=utf-8
      PYTHONPATH=/opt/tools PHOEBE_STATE_DIR="$STATE" PCO_CONVENTIONS_FILE="$STATE/conventions.yaml")
errs=$(mktemp 2>/dev/null || echo /tmp/phoebe-website.err)
: > "$errs"
problem=

dow=$(TZ=America/Denver date +%u)    # 1 Monday ... 7 Sunday
hour=$(TZ=America/Denver date +%H)
minute=$(TZ=America/Denver date +%M)

if [ "$dow" -ge 4 ]; then
  "${base[@]}" PCO_ENV_FILE=/opt/secrets/pco.env "$PY" -m servers.pco.website_heading \
    >/dev/null 2>>"$errs" || problem="reading the plan"
fi

remind=
{ [ "$dow" = 5 ] || [ "$dow" = 6 ]; } && [ "$hour" = 09 ] && [ "$((10#$minute))" -lt 10 ] && remind=--remind

out=$("${base[@]}" "$PY" -m servers.website.intake $remind 2>>"$errs") || problem=${problem:-"checking the website files"}
[ -n "$out" ] && printf '%s\n' "$out"

# Say a problem once; say it again only if it changes.
marker=$STATE/website-job/last-problem
if [ -n "$problem" ]; then
  saying="$problem: $(tail -n 1 "$errs" 2>/dev/null)"
  saying=${saying//P-/P‑}    # non-breaking hyphen: an error can't pose as a proposal's post
  if [ "$(cat "$marker" 2>/dev/null)" != "$saying" ]; then
    printf '%s\n' "⚠️ Website: I had a problem $saying"
    mkdir -p "$STATE/website-job" && printf '%s' "$saying" > "$marker"
  fi
else
  rm -f "$marker"
fi
rm -f "$errs"
exit 0
