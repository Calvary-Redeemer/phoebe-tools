#!/bin/bash
# Turn on join and end dates from the People post. Before this: the code is on GitHub main, and
# Phoebe is an Editor in Planning Center People.
#
# From the Mac, in a checkout of main:
#     ssh rskadmin@100.69.242.124 'cat > /tmp/dates_deploy.sh' < deploy/people/deploy.sh
#     ssh -t rskadmin@100.69.242.124 'bash /tmp/dates_deploy.sh'
#
# Safe to run twice. Off again: set approvals.kinds.member_date to false in conventions.yaml.
set -u
H=${PHOEBE_HERMES_DIR:-/volume2/docker/hermes}
CHANNEL=C0CBX232RC7                 # #phoebe-admin-tasks, for problems only
CONV=$H/data/phoebe-state/conventions.yaml
hx()   { sudo docker exec -u 1002 hermes "$@"; }
gitc() { sudo docker run --rm --user 1002:100 -e HOME=/tmp -v "$H/tools:/git" -w /git alpine/git "$@"; }
stop() { printf '\nSTOPPED: %s\n' "$*"; exit 1; }
sudo -v || exit 1

gitc pull --ff-only || stop "git pull failed."
sudo test -f "$H/tools/servers/pco/people_dates.py" || stop "the date code isn't on GitHub main yet."
sudo grep -q '^  kinds:' "$CONV" || stop "conventions.yaml has no approvals.kinds."
# Written as the hermes user, inside the container: that user owns the folder.
for s in phoebe-job-g.sh phoebe-people-dates.sh; do
  hx install -m 700 "/opt/tools/deploy/people/$s" "/opt/data/scripts/$s" || stop "could not install $s."
done

printf '\nType  proceed  to let a ✅ fill in "Date Joined" and "Date Ended" in Planning Center: '
read -r answer
[ "$answer" = proceed ] || stop "nothing was turned on."
if ! sudo grep -q '^    member_date: true' "$CONV"; then
  hx /opt/data/phoebe-state/venv/bin/python -c 'import re, shutil
p = "/opt/data/phoebe-state/conventions.yaml"
s = open(p).read()
s = re.sub(r"(?m)^    member_date:.*\n", "", s)
new, n = re.subn(r"(?m)^  kinds:[ \t]*\n", "  kinds:\n    member_date: true\n", s)
assert n == 1
shutil.copy2(p, p + ".bak-before-dates")
open(p, "w").write(new)' || stop "could not edit conventions.yaml."
fi
if ! hx hermes cron list 2>&1 | grep -qE "Name: +people-dates( |\$)"; then
  hx hermes cron create '*/5 6-21 * * *' --name people-dates --no-agent --script phoebe-people-dates.sh \
    --deliver "slack:$CHANNEL" --failure-deliver local || stop "could not create the job."
fi
echo "PASS: join and end dates are on. Monday's People post will say how to use it."
