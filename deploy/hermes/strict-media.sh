#!/bin/bash
# Stop text in a post from uploading files.
#
# Hermes uploads any file named by a "MEDIA:/path" line in what it posts, and by default only a
# short list of paths is refused: /opt/secrets is not on it. Plan titles and file names reach
# Phoebe's posts, so this turns on Hermes's strict mode, which uploads only from its own cache
# folders and the YouTube thumbnail folder. Checks the result, and puts the previous settings back
# if any secret could still be uploaded. Restarts Hermes. Prints no secrets.
#     sudo bash strict-media.sh          apply
#     sudo bash strict-media.sh undo     turn strict mode off again
set -u
CFG=/opt/data/config.yaml                  # inside the container
stop() { printf '\nSTOPPED: %s\n' "$*"; exit 1; }
[ "$(id -u)" = 0 ] || stop "run with sudo."
# Everything touching config.yaml runs inside the container as hermes. Root never follows a path
# in the folder the container can write to.
hx() { docker exec -u 1002 hermes "$@"; }
set_keys() {   # strict, trust_recent_files, allowed folders
  hx hermes config set gateway.strict "$1" \
    && hx hermes config set gateway.trust_recent_files "$2" \
    && hx hermes config set gateway.media_delivery_allow_dirs "$3"
}

if [ "${1:-}" = undo ]; then
  set_keys false true '[]' && docker restart hermes >/dev/null && echo "Strict mode is off again."
  exit
fi

check() {
  docker exec -i -u 1002 -w /opt/hermes -e PYTHONPATH=/opt/hermes hermes /opt/hermes/.venv/bin/python - <<'PY'
import glob, sys
from gateway.platforms import base
from gateway.media_policy import apply_media_policy_env
from hermes_cli.config import load_config
apply_media_policy_env(load_config() or {})
allowed = [p for p in sorted(glob.glob("/opt/secrets/*")) + ["/opt/data/.env", "/opt/data/auth.json", "/opt/data/config.yaml"]
           if base.validate_media_delivery_path(p)]
print("Could still be uploaded:", ", ".join(allowed) or "no secret files")
sys.exit(1 if allowed else 0)
PY
}

# This run's own snapshot, for putting things back. Root-only, and removed when the script ends.
umask 077
OLD=$(mktemp) || stop "no temporary file."
trap 'rm -f "$OLD"' EXIT
hx cat $CFG > "$OLD" && [ -s "$OLD" ] || stop "could not read config.yaml."
if set_keys true false '["/opt/data/phoebe-state/youtube"]' && check; then
  hx rm -f $CFG.before-strict-media          # a copy an earlier version of this script left
  docker restart hermes >/dev/null || stop "the settings are saved but Hermes didn't restart."
  sleep 20
  docker ps --filter name=hermes --format '{{.Names}}: {{.Status}}'
  check && echo "PASS: strict file delivery is on."
else
  docker exec -i -u 1002 hermes sh -c "cat > $CFG" < "$OLD" \
    || stop "that didn't block everything, and putting the old settings back failed. Tell Claude."
  hx rm -f $CFG.before-strict-media
  stop "that didn't block everything, so the previous config.yaml is back. Nothing changed."
fi
