#!/bin/sh
set -eu

job=$1
path=$2
timeout=$3
jacred=http://jacred:9117

case "$path" in
    /cron/*)
        tracker=${path#/cron/}
        tracker=${tracker%%/*}
        if [ -f "/control/$tracker.paused" ]; then
            exit 0
        fi
        if ! trackers=$(curl -fsS --max-time 10 -H "X-Api-Key: ${JACRED_API_KEY:-}" "$jacred/api/v1.0/trackers"); then
            printf 'JacRed: could not check active trackers for %s\n' "$job" >&2
            exit 1
        fi
        if ! printf '%s\n' "$trackers" | jq -e --arg tracker "$tracker" 'type == "array" and index($tracker) != null' >/dev/null; then
            exit 0
        fi
        ;;
esac

if [ -n "${tracker:-}" ] && [ -f "/control/$tracker.paused" ]; then exit 0; fi
/opt/jacred/Data/run-job.sh "$job" "$jacred$path" "$timeout"
if [ -n "${tracker:-}" ]; then touch "/reports/$tracker.completed"; fi
