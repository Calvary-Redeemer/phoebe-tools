#!/bin/bash
# Stop text in a post from uploading files.
#
# Hermes uploads any file named by a "MEDIA:/path" line in what it posts, and by default only a
# short list of paths is refused: /opt/secrets is not on it. Plan titles and file names reach
# Phoebe's posts, so this turns on Hermes's strict mode, which uploads only from its own cache
# folders and the YouTube thumbnail folder. Checks the result, and puts the old settings back if
# any secret could still be uploaded. Restarts Hermes. Prints no secrets.
#     sudo bash strict-media.sh          apply
#     sudo bash strict-media.sh undo     put config.yaml back
set -u
CFG=/volume2/docker/hermes/data/config.yaml
OLD=$CFG.before-strict-media
stop() { printf '\nSTOPPED: %s\n' "$*"; exit 1; }
[ "$(id -u)" = 0 ] || stop "run with sudo."
hx() { docker exec -u 1002 hermes "$@"; }

if [ "${1:-}" = undo ]; then
  [ -f "$OLD" ] || stop "there is no $OLD."
  cp -p "$OLD" "$CFG" && docker restart hermes >/dev/null && echo "Old settings are back."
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

[ -f "$OLD" ] || cp -p "$CFG" "$OLD" || stop "could not back up config.yaml."
if hx hermes config set gateway.strict true \
   && hx hermes config set gateway.trust_recent_files false \
   && hx hermes config set gateway.media_delivery_allow_dirs '["/opt/data/phoebe-state/youtube"]' \
   && check; then
  docker restart hermes >/dev/null || stop "the settings are saved but Hermes didn't restart."
  sleep 20
  docker ps --filter name=hermes --format '{{.Names}}: {{.Status}}'
  check && echo "PASS: strict file delivery is on."
else
  cp -p "$OLD" "$CFG"
  stop "that didn't block everything, so the old config.yaml is back. Nothing changed."
fi
