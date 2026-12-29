#!/bin/bash
# Turn on the info@ desk on the NAS. Before this: the code is on GitHub main, gmail-send.token
# is in secrets/, inbox.yaml has its desk: block, and @phoebe-bot is in the info@ channel.
#
# From the Mac, in a checkout of main:
#     ssh rskadmin@100.69.242.124 'cat > /tmp/inbox_deploy.sh' < deploy/inbox/deploy.sh
#     ssh -t rskadmin@100.69.242.124 'bash /tmp/inbox_deploy.sh'
#
# Safe to run twice. Off again: set approvals.kinds.info_mail to false in conventions.yaml.
set -u
H=${PHOEBE_HERMES_DIR:-/volume2/docker/hermes}
CHANNEL=C0CBX232RC7                 # #phoebe-admin-tasks, for problems only
CONV=$H/data/phoebe-state/conventions.yaml
hx()   { sudo docker exec -u 1002 hermes "$@"; }
gitc() { sudo docker run --rm --user 1002:100 -e HOME=/tmp -v "$H/tools:/git" -w /git alpine/git "$@"; }
stop() { printf '\nSTOPPED: %s\n' "$*"; exit 1; }
sudo -v || exit 1

gitc pull --ff-only || stop "git pull failed."
sudo test -f "$H/tools/servers/gmail/desk.py" || stop "the desk code isn't on GitHub main yet."
sudo test -f "$H/secrets/gmail-send.token" || stop "secrets/gmail-send.token isn't there."
sudo grep -q '^desk:' "$H/data/phoebe-state/inbox.yaml" || stop "inbox.yaml has no desk: block."
sudo grep -q '^OPENROUTER_API_KEY=' "$H/data/.env" || stop "data/.env has no OPENROUTER_API_KEY."
sudo grep -q '^  kinds:' "$CONV" || stop "conventions.yaml has no approvals.kinds."
# Everything written under data/ is written as the hermes user, inside the container: that user
# owns the folder, so root writing there could be sent elsewhere by a symlink.
for s in phoebe-job-c.sh phoebe-inbox-send.sh; do
  hx install -m 700 "/opt/tools/deploy/inbox/$s" "/opt/data/scripts/$s" || stop "could not install $s."
done

printf '\nDrafts may state these facts. Check that the two parts agree:\n'
sudo sed -n '/^  facts:/,/^  [a-z_]*:/p' "$H/data/phoebe-state/inbox.yaml"
sudo sed -n '/^youtube:/,/^[a-z]/p' "$CONV" | sed -n '/footer:/,$p'

printf 'Type  proceed  to let a ✅ send info@ replies and forwards: '
read -r answer
[ "$answer" = proceed ] || stop "you didn't type proceed. Scripts are installed; sending is off."
INCONV=/opt/data/phoebe-state/conventions.yaml
if ! sudo grep -q '^    info_mail:' "$CONV"; then
  hx cp -p "$INCONV" "$INCONV.bak-before-info-desk" || stop "could not back up conventions.yaml."
  hx sed -i '/^  kinds:/a\    info_mail: true' "$INCONV" || stop "could not turn sending on."
else
  hx sed -i 's/^    info_mail:.*/    info_mail: true/' "$INCONV" || stop "could not turn sending on."
fi
if ! hx hermes cron list 2>&1 | grep -qE "Name: +info-send( |\$)"; then
  hx hermes cron create '*/5 6-21 * * *' --name info-send --no-agent --script phoebe-inbox-send.sh \
    --deliver "slack:$CHANNEL" --failure-deliver local || stop "could not create the job."
fi
echo "PASS: the info@ desk is on."
