#!/usr/bin/env bash
# Exercise the actual release scripts with no Docker daemon or network.
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir -p bin releases/v1 releases/v2
touch .env releases/v1/compose.yaml releases/v2/compose.yaml
export PATH="$work/bin:$PATH" AFIME_COMPOSE_PROJECT=fixture AFIME_DOCKER_SUDO=0 AFIME_VAAPI=off
export LOG="$work/calls"
cat > bin/docker <<'MOCK'
#!/usr/bin/env bash
set -eu
case "$1" in
    ps)
        if [[ $* == *service=db* ]]; then
            if [[ ${FAIL:-} != missing ]]; then echo 0123456789abcdef; fi
        elif [[ ${TRACKER:-0} == 1 ]]; then echo abcdef0123456789; fi ;;
    image) echo "sha256:mock-${*: -1}" ;;
    inspect) echo postgres:16 ;;
    exec)
        echo dump >> "$LOG"
        echo test-archive
        [[ ${FAIL:-} != dump ]] ;;
    run)
        [[ $* == *'--network none'* && $* == *pg_restore* && $* != *'--volume'* ]]
        echo restore >> "$LOG"
        [[ $(cat) == test-archive && ${FAIL:-} != restore ]] ;;
    compose)
        echo "$*" >> "$LOG"
        if [[ $* == *'config --services'* ]]; then printf '%s\n' web db jacred flaresolverr; fi
        if [[ $* == *' up '* && ${FAIL:-} == up ]]; then exit 1; fi ;;
    *) exit 2 ;;
esac
MOCK
printf '#!/usr/bin/env bash\nexit 0\n' > bin/flock
chmod +x bin/*
update() { bash "$src/update-ubuntu.sh" "$@"; }
for failure in missing dump restore; do
    : > "$LOG"
    if FAIL="$failure" update v1; then exit 1; fi
    if grep -q ' up ' "$LOG"; then exit 1; fi
    [[ ! -e releases/.state-fixture ]]
done
: > "$LOG"
update v1
[[ $(cat releases/.state-fixture) == "v1 base" ]]
grep -q '^restore$' "$LOG"
if grep -q 'profile rutracker' "$LOG"; then exit 1; fi
if FAIL=up update v2; then exit 1; fi
[[ $(cat releases/.state-fixture) == "v1 base" ]]
mv releases/.state-fixture releases/previous
TRACKER=1 update v1
update v2
[[ $(cat releases/.state-fixture) == "v2 rutracker" ]]
grep -q 'profile rutracker.* up ' "$LOG"
: > "$LOG"
update --backup-only
[[ $(cat "$LOG") == $'dump\nrestore' ]]
[[ $(cat releases/.state-fixture) == "v2 rutracker" ]]
printf 'v1 lite\n' > releases/.state-fixture
if update v2; then exit 1; fi
touch releases/v2/compose.lite.yaml releases/v2/compose.search.yaml
: > "$LOG"
update v2
grep -q 'compose.lite.yaml.* up ' "$LOG"
[[ $(cat releases/.state-fixture) == "v2 lite" ]]
printf 'v1 lite-search\n' > releases/.state-fixture
update v2
grep -q 'compose.search.yaml --profile search.* up ' "$LOG"
[[ $(cat releases/.state-fixture) == "v2 lite-search" ]]
touch releases/v2/compose.solver.yaml
echo 'AFIME_FLARESOLVERR=1' > .env
for selected in base lite lite-search rutracker; do
    echo "v1 $selected" > releases/.state-fixture
    : > "$LOG"
    update v2
    grep -q 'compose.solver.yaml --profile solver.* up ' "$LOG"
    if [[ $selected != rutracker ]] && grep -q 'profile rutracker' "$LOG"; then exit 1; fi
    [[ $(cat releases/.state-fixture) == "v2 $selected" ]]
done
mkdir releases/v2/anime_tracker
touch releases/v2/{Dockerfile,manage.py,requirements.txt,.dockerignore,jacred.Dockerfile,rutracker.Dockerfile}
mkdir releases/v2/scripts
touch releases/v2/scripts/{JacredLog.cs,jacred-rutracker-1391.patch}
: > "$LOG"
update v2
grep -q ' build web jacred$' "$LOG"
: > "$LOG"
update v2
if grep -q ' build ' "$LOG"; then exit 1; fi
echo change > releases/v2/anime_tracker/player.py
: > "$LOG"
update v2
grep -q ' build web$' "$LOG"
grep -q ' up -d --no-build' "$LOG"
echo change > releases/v2/scripts/JacredLog.cs
: > "$LOG"
update v2
grep -q ' build jacred$' "$LOG"
echo "Update checks passed"
