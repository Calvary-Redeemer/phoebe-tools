#!/bin/bash
# Turn on filling a blank Sermon or Scripture Reading item from the plan title, after a ✅.
# Before this: the code is on GitHub main.
#
# From the Mac, in a checkout of main:
#     ssh rskadmin@100.69.242.124 'cat > /tmp/plan_deploy.sh' < deploy/plan/deploy.sh
#     ssh -t rskadmin@100.69.242.124 'bash /tmp/plan_deploy.sh'
#
# Safe to run twice. Off again: set approvals.kinds.plan_details to false in conventions.yaml.
set -u
H=${PHOEBE_HERMES_DIR:-/volume2/docker/hermes}
CONV=$H/data/phoebe-state/conventions.yaml
hx()   { sudo docker exec -u 1002 hermes "$@"; }
gitc() { sudo docker run --rm --user 1002:100 -e HOME=/tmp -v "$H/tools:/git" -w /git alpine/git "$@"; }
stop() { printf '\nSTOPPED: %s\n' "$*"; exit 1; }
sudo -v || exit 1

gitc pull --ff-only || stop "git pull failed."
sudo grep -q 'plan_details' "$H/tools/shared/approvals.py" || stop "the code isn't on GitHub main yet."
sudo grep -q '^  kinds:' "$CONV" || stop "conventions.yaml has no approvals.kinds."
printf '\nType  proceed  to let a ✅ fill blank sermon and reading items in Planning Center: '
read -r answer
[ "$answer" = proceed ] || stop "nothing was turned on."
if ! sudo grep -q '^    plan_details: true' "$CONV"; then
  hx /opt/data/phoebe-state/venv/bin/python -c 'import re, shutil
p = "/opt/data/phoebe-state/conventions.yaml"
s = open(p).read()
s = re.sub(r"(?m)^    plan_details:.*\n", "", s)
new, n = re.subn(r"(?m)^  kinds:[ \t]*\n", "  kinds:\n    plan_details: true\n", s)
assert n == 1
shutil.copy2(p, p + ".bak-before-plan-details")
open(p, "w").write(new)' || stop "could not edit conventions.yaml."
fi
echo "PASS: the Wednesday and Friday check will offer to fill blank items."
