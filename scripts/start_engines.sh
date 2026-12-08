#!/usr/bin/env bash
# Brings up the whole per-instance engine fleet for the trading day. Run by
# paperstreet-trading-start.service (deploy/vm/systemd/), which fires every
# weekday morning off paperstreet-trading-start.timer.
#
# Order matters:
#   1. Validate every config/strategies/*.toml file (utils/engine_config.py)
#      up front -- a bad config for one instance must not leave a partial
#      fleet running, and must not be discovered only after Gateway is
#      already up.
#   2. One migration pass before any engine process starts. initialize_db()
#      is idempotent (CREATE TABLE IF NOT EXISTS), but running it once here
#      instead of once per process removes the race between two processes'
#      first calls both trying to create the schema concurrently.
#   3. Start Gateway+IBC and wait for its API socket to open.
#   4. Start one paperstreet-engine@<instance>.service per *enabled* config.
#   5. Log an instance manifest line the Pi's dead-man's switch
#      (deploy/pi/deadmans-switch/) reads over the shipped journal instead of
#      hardcoding a unit name, so adding/removing/renaming a canary later
#      needs no Pi-side change.
#
# This unit (unlike paperstreet-engine@.service) runs as root, since it needs
# to `systemctl start` other units. The Python calls below run as ubuntu via
# runuser instead, so anything they create on disk -- most importantly a
# from-scratch data/paperstreet.db -- keeps the ownership the per-instance
# engine processes (User=ubuntu) already expect, rather than ending up
# root-owned and unwritable by them.
#
# Usage: ./scripts/start_engines.sh
# Run from a checkout of this repo on the VM (paperstreet-trading-start.
# service sets WorkingDirectory=/home/ubuntu/PaperStreet).
set -euo pipefail

REPO_DIR="/home/ubuntu/PaperStreet"
PYTHON="$REPO_DIR/.venv/bin/python"

run_as_ubuntu_py() {
    runuser -u ubuntu -- "$PYTHON" -c "$1"
}

enabled_instances="$(run_as_ubuntu_py '
import sys
from utils.engine_config import ConfigError, load_all_configs, validate_configs

try:
    configs = load_all_configs()
    validate_configs(configs)
except ConfigError as e:
    print(f"start_engines.sh: config validation failed: {e}", file=sys.stderr)
    sys.exit(1)

for c in configs:
    if c.enabled:
        print(c.instance)
')"

run_as_ubuntu_py 'from database import initialize_db; initialize_db()'

systemctl start gateway-ibc.service

# The engines' connect timeout is ~10s, but Gateway needs longer than that
# from process start to an open API socket, so starting them immediately
# makes every engine fail once and rely on Restart=always. Wait for the
# socket instead. On timeout (login stuck, e.g. an unanswered 2FA prompt),
# start the engines anyway: Restart=always keeps retrying and the Pi's
# dead-man's switch is the alert path; failing here would leave no engines
# to pick Gateway up when it finally logs in.
gateway_addr="$(run_as_ubuntu_py '
from utils.connection_constants import BROKER_CONNECTION_IP, BROKER_CONNECTION_PORT
print(BROKER_CONNECTION_IP, BROKER_CONNECTION_PORT)
')"
# shellcheck disable=SC2086  # intentional word-splitting: "HOST PORT"
if ! bash "$REPO_DIR/scripts/wait_for_port.sh" $gateway_addr 180; then
    echo "start_engines.sh: Gateway socket ${gateway_addr} not open after 180s; starting engines anyway" >&2
    logger -t paperstreet-instances "gateway_wait_timeout addr=${gateway_addr}"
fi

for instance in $enabled_instances; do
    systemctl start "paperstreet-engine@${instance}.service"
done

manifest="$(printf '%s' "$enabled_instances" | paste -sd, -)"
logger -t paperstreet-instances "expected=${manifest}"
