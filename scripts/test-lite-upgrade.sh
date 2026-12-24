#!/usr/bin/env bash
# Only called inside the disposable CI Lite project.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && $COMPOSE_PROJECT_NAME == afime-lite-ci-* ]]
root=$RUNNER_TEMP/upgrade
mkdir -p "$root/releases"
ln -s "$PWD/dist/previous" "$root/releases/v0.8.3"
project=$COMPOSE_PROJECT_NAME
echo 'v0.8.3 lite' > "$root/releases/.state-$project"
release=$PWD
docker_command=(docker)
compose=(docker compose)
profile=()
source scripts/release-state.sh
db_before=$(docker compose ps -q db)
torrent_before=$(docker compose ps -q torrserver)
web_before=$(docker compose ps -q web)
[[ -n $web_before && -n $torrent_before && -n $db_before ]]
docker compose exec -T web python manage.py shell -c "from django.contrib.auth import get_user_model; get_user_model().objects.create_user('upgrade-check')"
build_changes
docker compose up -d --no-build --wait --wait-timeout 120
[[ $(docker compose ps -q web) != "$web_before" ]]
docker compose exec -T web python manage.py shell -c "from django.contrib.auth import get_user_model; assert get_user_model().objects.filter(username='upgrade-check').exists()"
web_after=$(docker compose ps -q web)
build_changes
docker compose up -d --no-build --wait --wait-timeout 120
[[ $(docker compose ps -q db) == "$db_before" ]]
[[ $(docker compose ps -q torrserver) == "$torrent_before" ]]
[[ $(docker compose ps -q web) == "$web_after" ]]
