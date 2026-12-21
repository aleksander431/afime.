#!/usr/bin/env bash
# Called by the installer/updater, or directly to recheck an existing archive.
set -euo pipefail
umask 077
engine=(docker)
if [[ ${AFIME_DOCKER_SUDO:-0} == 1 ]]; then engine=(sudo docker); fi

verify() {
    local dir=$1 image=$2
    # Never mount the source database or pass its credentials to the restore.
    (cd -- "$dir" && sha256sum --check --strict afime.dump.sha256)
    "${engine[@]}" run --rm -i --network none --user postgres --entrypoint bash "$image" -ec '
        work=$(mktemp -d)
        initdb -D "$work/db" --auth=trust --no-locale --encoding=UTF8 >/dev/null
        pg_ctl -D "$work/db" -o "-k $work -c listen_addresses=" -l "$work/log" -w start
        trap "pg_ctl -D $work/db -m fast -w stop" EXIT
        export PGHOST="$work" PGUSER=postgres PGDATABASE=postgres
        pg_restore --no-owner --no-privileges --exit-on-error --single-transaction -d postgres
        psql -X -v ON_ERROR_STOP=1 -c "SELECT
            (SELECT count(*) FROM auth_user) AS accounts,
            (SELECT count(*) FROM anime_tracker_listentry) AS entries,
            (SELECT count(*) FROM anime_tracker_animerating) AS ratings,
            (SELECT count(*) FROM anime_tracker_episodeprogress) AS progress;"
    ' < "$dir/afime.dump"
}

if [[ $# == 2 && $1 == --verify ]]; then
    verify "$2" postgres:16
    exit 0
fi
if [[ $# != 3 || ! $1 =~ ^[a-f0-9]{12,64}$ ]]; then
    echo "Использование: bash scripts/postgres-backup.sh --verify ПАПКА_КОПИИ" >&2
    exit 2
fi

db=$1
mkdir -p -- "$2"
dir=$(mktemp -d "$2/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
echo "Копия PostgreSQL: $dir"
image=$("${engine[@]}" inspect --format '{{.Image}}' "$db")
"${engine[@]}" exec "$db" sh -ec 'exec pg_dump -Fc --no-owner --no-privileges -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$dir/afime.dump.partial"
test -s "$dir/afime.dump.partial"
mv -- "$dir/afime.dump.partial" "$dir/afime.dump"
(cd -- "$dir" && sha256sum afime.dump > afime.dump.sha256)
printf '%s\n' "$3" > "$dir/metadata.txt"
verify "$dir" "$image"
touch "$dir/verified"
echo "Проверка восстановления прошла успешно."
