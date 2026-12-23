#!/bin/sh
set -eu
# Expose only job names. No access to Docker or to the web service's secrets.
sed -nE 's@.*/cron/([a-z0-9_-]+)/.*@\1@p' /etc/crontabs/root | sort -u > /reports/schedule.tmp
mv /reports/schedule.tmp /reports/schedule
exec "$@"
