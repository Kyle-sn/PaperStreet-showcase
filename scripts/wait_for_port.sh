#!/usr/bin/env bash
# Blocks until HOST:PORT accepts a TCP connection, or TIMEOUT_S elapses.
# Exit 0 once reachable, 1 on timeout.
#
# Used by start_engines.sh to hold the engines back until IB Gateway's API
# socket is listening: systemd's After=gateway-ibc.service only waits for the
# Gateway *process* to start, and the socket opens a few tens of seconds later,
# after Java startup and login.
#
# Usage: ./scripts/wait_for_port.sh HOST PORT [TIMEOUT_S=180]
set -u

host="${1:?usage: wait_for_port.sh HOST PORT [TIMEOUT_S]}"
port="${2:?usage: wait_for_port.sh HOST PORT [TIMEOUT_S]}"
timeout_s="${3:-180}"

deadline=$((SECONDS + timeout_s))
while (( SECONDS < deadline )); do
    if (exec 3<>"/dev/tcp/${host}/${port}") 2>/dev/null; then
        exit 0
    fi
    sleep 1
done
exit 1
