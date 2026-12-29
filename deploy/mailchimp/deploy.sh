#!/bin/bash
# Turn on Mailchimp drafts of the Life in the Body doc. Asks for the API key (not shown as you
# paste), which audience, and the from name and reply-to address. Before this: the code is on
# GitHub main.
#
# From the Mac, in a checkout of main:
#     ssh rskadmin@100.69.242.124 'cat > /tmp/mail_deploy.sh' < deploy/mailchimp/deploy.sh
#     ssh -t rskadmin@100.69.242.124 'bash /tmp/mail_deploy.sh'
#
# Safe to run twice. Off again: set approvals.kinds.mail_draft to false in conventions.yaml.
set -u
H=${PHOEBE_HERMES_DIR:-/volume2/docker/hermes}
CHANNEL=C0CBX232RC7                 # #phoebe-admin-tasks, for problems only
CONV=$H/data/phoebe-state/conventions.yaml
ENVF=$H/secrets/mailchimp.env
hx()   { sudo docker exec -u 1002 hermes "$@"; }
gitc() { sudo docker run --rm --user 1002:100 -e HOME=/tmp -v "$H/tools:/git" -w /git alpine/git "$@"; }
py()   { sudo docker exec -u 1002 -e PYTHONPATH=/opt/tools -e MAILCHIMP_ENV_FILE=/opt/secrets/mailchimp.env \
           hermes /opt/data/phoebe-state/venv/bin/python -c "$1"; }
stop() { printf '\nSTOPPED: %s\n' "$*"; exit 1; }
save() { local tmp; tmp=$(mktemp) && printf '%s\n' "$@" > "$tmp" &&
         sudo install -o hermes -g users -m 600 "$tmp" "$ENVF"; local rc=$?; rm -f "$tmp"; return $rc; }
sudo -v || exit 1

gitc pull --ff-only || stop "git pull failed."
sudo test -f "$H/tools/servers/workspace/body_mail.py" || stop "the Mailchimp code isn't on GitHub main yet."
sudo grep -q '^  kinds:' "$CONV" || stop "conventions.yaml has no approvals.kinds."

printf 'Paste the Mailchimp API key (nothing shows) and press Enter: '
read -rs key; echo
case "$key" in *-us[0-9]*) ;; *) stop "that doesn't look like a Mailchimp key." ;; esac
save "MAILCHIMP_API_KEY=$key" || stop "could not save the key."
py 'from shared.mailchimp import Mailchimp
for a in Mailchimp.from_env().audiences():
    print(a["id"], "  ", a["name"])' || stop "Mailchimp refused the key (above)."
printf 'Audience ID from the list above:            '; read -r audience
printf 'From name (e.g. Calvary Redeemer):          '; read -r from_name
printf 'Reply-to address (verified in Mailchimp):   '; read -r reply_to
[[ $audience =~ ^[0-9a-z]+$ && -n $from_name && $reply_to == *@*.* ]] || stop "one of those is missing."
save "MAILCHIMP_API_KEY=$key" "MAILCHIMP_AUDIENCE_ID=$audience" "MAILCHIMP_FROM_NAME=$from_name" \
     "MAILCHIMP_REPLY_TO=$reply_to" || stop "could not save the settings."

for s in phoebe-job-f.sh phoebe-mail-draft.sh; do
  hx install -m 700 "/opt/tools/deploy/mailchimp/$s" "/opt/data/scripts/$s" || stop "could not install $s."
done
printf '\nType  proceed  to let a ✅ make a Mailchimp draft (never sent): '
read -r answer
[ "$answer" = proceed ] || stop "nothing was turned on."
if ! sudo grep -q '^    mail_draft: true' "$CONV"; then
  hx /opt/data/phoebe-state/venv/bin/python -c 'import re, shutil
p = "/opt/data/phoebe-state/conventions.yaml"
s = open(p).read()
s = re.sub(r"(?m)^    mail_draft:.*\n", "", s)
new, n = re.subn(r"(?m)^  kinds:[ \t]*\n", "  kinds:\n    mail_draft: true\n", s)
assert n == 1
shutil.copy2(p, p + ".bak-before-mail")
open(p, "w").write(new)' || stop "could not edit conventions.yaml."
fi
if ! hx hermes cron list 2>&1 | grep -qE "Name: +mail-draft( |\$)"; then
  hx hermes cron create '*/5 6-21 * * *' --name mail-draft --no-agent --script phoebe-mail-draft.sh \
    --deliver "slack:$CHANNEL" --failure-deliver local || stop "could not create the job."
fi
echo "PASS: Mailchimp drafts are on. Thursday's Life in the Body post will say how to use it."
