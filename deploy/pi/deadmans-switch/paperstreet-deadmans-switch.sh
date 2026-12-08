#!/bin/bash
# Dead-man's switch: alerts if any of the
# VM's expected engine instances has stopped logging (via the shipped
# journal) for longer than STALE_THRESHOLD_SECONDS. Edge-triggered
# per instance (alerts on the ok->stale and stale->ok transitions) plus a
# periodic reminder while stuck stale, so an extended outage doesn't spam
# Discord every single run.
#
# Multi-instance: the VM's
# scripts/start_engines.sh logs which instances it started as a
# `paperstreet-instances` manifest line (`expected=a,b`) each morning; this
# script reads the latest one over the same shipped journal instead of
# hardcoding a single unit name, so adding/removing/renaming a canary later
# needs no Pi-side change. It also flags any paperstreet-engine@* activity
# seen in the journal that ISN'T in that manifest (a stray/duplicate
# instance started outside start_engines.sh).
#
# The engine fleet is deliberately stopped outside trading hours
# (paperstreet-trading-{start,stop}.timer on the VM: up 07:30-15:30
# America/Chicago, Mon-Fri) -- without MONITOR_* below, this would alert
# every weeknight at ~3:33pm CT and every 15 min all night/weekend, since
# "no log activity" is exactly what a deliberate stop looks like. Alerting
# is suppressed outside the monitoring window; state (and the eventual
# heartbeat_recovered) still tracks correctly across the gap.
set -uo pipefail

# Directory, not the live file: systemd-journal-remote rotates the live file
# mid-day by size, and a morning-only line (the manifest) then lives solely in
# the archived file. --file on the live path would lose it and report
# expected=none for the rest of the day.
JOURNAL_DIR="/var/log/journal/remote"
STALE_THRESHOLD_SECONDS=180
REMINDER_INTERVAL_SECONDS=900
WEBHOOK_ENV_FILE="/etc/paperstreet/discord-webhook.env"
STATE_DIR="${STATE_DIRECTORY:-/var/lib/paperstreet}"

# Must track paperstreet-trading-start.timer/paperstreet-trading-stop.timer
# on the VM (deploy/vm/systemd/) -- 5-min grace after start covers Gateway
# login + engine reconnect latency (observed ~25s in practice) so a normal
# morning start isn't flagged as a failure before it's had a chance to log.
MONITOR_TZ="America/Chicago"
MONITOR_START_HHMM="0735"
MONITOR_STOP_HHMM="1530"

[ -f "$WEBHOOK_ENV_FILE" ] && source "$WEBHOOK_ENV_FILE"

dow="$(TZ="$MONITOR_TZ" date +%u)"      # 1=Mon .. 7=Sun
hhmm="$(TZ="$MONITOR_TZ" date +%H%M)"
# 10# forces base-10: a plain leading-zero "0800" would otherwise be parsed
# as (invalid) octal by bash arithmetic and abort the script at 8/9am/pm.
hhmm_num=$((10#$hhmm))
start_num=$((10#$MONITOR_START_HHMM))
stop_num=$((10#$MONITOR_STOP_HHMM))

in_monitoring_window=false
if [ "$dow" -le 5 ] && [ "$hhmm_num" -ge "$start_num" ] && [ "$hhmm_num" -lt "$stop_num" ]; then
    in_monitoring_window=true
fi

now_epoch="$(date +%s)"
now_us=$(( now_epoch * 1000000 ))

send_discord() {
    local kind="$1" message="$2"
    logger -t paperstreet-deadmans-switch "${kind}: ${message}"
    [ -n "${DISCORD_WEBHOOK_URL:-}" ] || return 0
    curl -sS -m 5 -H "Content-Type: application/json" \
        -d "{\"content\": \"**${kind}**: ${message}\"}" \
        "$DISCORD_WEBHOOK_URL" >/dev/null || true
}

# Latest instance manifest line start_engines.sh logs each morning on the VM,
# read over the same shipped journal as everything else here. Before the
# first VM start ever ships one (fresh Pi, or the manifest line itself
# hasn't rolled around yet), this is empty -- treated the same as "no
# expected instances" rather than an error.
manifest_line="$(journalctl --directory "$JOURNAL_DIR" -t paperstreet-instances -n 1 -o json --no-pager 2>/dev/null \
    | jq -r '.MESSAGE // empty' 2>/dev/null)"
# Cache the last good manifest so a journal read failure or vacuum can't blank
# the expected list (which would silence heartbeat checks and flag every engine
# as unexpected).
manifest_cache="${STATE_DIR}/deadmans_switch_manifest"
case "$manifest_line" in
    expected=*) printf '%s\n' "$manifest_line" > "$manifest_cache" ;;
    *) [ -f "$manifest_cache" ] && manifest_line="$(cat "$manifest_cache")" ;;
esac
expected_csv="${manifest_line#expected=}"
[ "$expected_csv" = "$manifest_line" ] && expected_csv=""   # line didn't match "expected=..."

expected_instances=()
if [ -n "$expected_csv" ]; then
    IFS=',' read -ra expected_instances <<< "$expected_csv"
fi

check_instance() {
    local instance="$1" unit="paperstreet-engine@${instance}.service"
    local state_file="${STATE_DIR}/deadmans_switch_state.${instance}"

    local last_ts_us
    last_ts_us="$(journalctl --directory "$JOURNAL_DIR" -u "$unit" -n 1 -o json --no-pager 2>/dev/null \
        | jq -r '.__REALTIME_TIMESTAMP // empty' 2>/dev/null)"

    local age_seconds
    if [ -z "$last_ts_us" ]; then
        age_seconds="$STALE_THRESHOLD_SECONDS"
    else
        age_seconds=$(( (now_us - last_ts_us) / 1000000 ))
    fi

    local prev_state="ok" last_alert_epoch=0
    if [ -f "$state_file" ]; then
        # shellcheck disable=SC1090
        source "$state_file"
    fi

    local current_state="ok"
    [ "$age_seconds" -ge "$STALE_THRESHOLD_SECONDS" ] && current_state="stale"

    if [ "$current_state" = "stale" ]; then
        if [ "$in_monitoring_window" = true ] && { [ "$prev_state" = "ok" ] || [ $(( now_epoch - last_alert_epoch )) -ge "$REMINDER_INTERVAL_SECONDS" ]; }; then
            send_discord "heartbeat_loss" "No log activity from ${unit} in ${age_seconds}s (threshold ${STALE_THRESHOLD_SECONDS}s)"
            last_alert_epoch="$now_epoch"
        fi
    elif [ "$prev_state" = "stale" ]; then
        send_discord "heartbeat_recovered" "${unit} log activity resumed"
        last_alert_epoch="$now_epoch"
    fi

    printf 'prev_state=%s\nlast_alert_epoch=%s\n' "$current_state" "$last_alert_epoch" > "$state_file"
}

for instance in "${expected_instances[@]:-}"; do
    [ -n "$instance" ] || continue
    check_instance "$instance"
done

# Flag any paperstreet-engine@* unit with recent journal activity that ISN'T
# in the manifest -- read from the shipped journal (not `systemctl`: this
# script runs on the Pi, the units run on the VM). Only meaningful inside the
# monitoring window; outside it, a lingering instance would legitimately show
# recent activity from the tail end of the trading day.
if [ "$in_monitoring_window" = true ]; then
    recent_units="$(journalctl --directory "$JOURNAL_DIR" --since "-${STALE_THRESHOLD_SECONDS} seconds" \
        -o json --no-pager 2>/dev/null \
        | jq -r 'select(._SYSTEMD_UNIT != null and (._SYSTEMD_UNIT | startswith("paperstreet-engine@"))) | ._SYSTEMD_UNIT' \
        | sort -u)"

    while IFS= read -r unit; do
        [ -n "$unit" ] || continue
        inst="${unit#paperstreet-engine@}"
        inst="${inst%.service}"

        found=false
        for e in "${expected_instances[@]:-}"; do
            [ "$e" = "$inst" ] && found=true && break
        done
        [ "$found" = true ] && continue

        unexpected_state_file="${STATE_DIR}/deadmans_switch_state.unexpected.${inst}"
        last_unexpected_alert=0
        [ -f "$unexpected_state_file" ] && source "$unexpected_state_file"
        if [ $(( now_epoch - last_unexpected_alert )) -ge "$REMINDER_INTERVAL_SECONDS" ]; then
            send_discord "unexpected_instance" "${unit} has recent log activity but is not in the expected manifest (expected=${expected_csv:-none})"
            printf 'last_unexpected_alert=%s\n' "$now_epoch" > "$unexpected_state_file"
        fi
    done <<< "$recent_units"
fi
