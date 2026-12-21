#!/usr/bin/env bash
# Sourced under the install/update lock, after Docker is available.
state="$root/releases/.state-$project"
db=$("${docker_command[@]}" ps -aq --no-trunc --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=db)
if [[ $db == *$'\n'* ]]; then
    echo "Найдено несколько контейнеров БД для $project. Обновление остановлено." >&2
    exit 1
fi
previous=unknown
mode=base
if [[ -f $state ]]; then
    read -r previous mode < "$state"
    [[ $mode == base || $mode == rutracker ]] || { echo "Некорректный профиль в $state" >&2; exit 1; }
else
    # Older installations did not record their profile. Include stopped services.
    tracker=$("${docker_command[@]}" ps -aq --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=rutracker-refresh)
    if [[ -n $tracker ]]; then mode=rutracker; fi
fi
previous_mode=$mode
if (( ${#profile[@]} )); then mode=rutracker; fi
if [[ $mode == rutracker ]]; then profile=(--profile rutracker); fi

backup_before_change() {
    if [[ -z $db ]]; then
        echo "Контейнер PostgreSQL проекта $project не найден. Проверь имя проекта и запусти его БД." >&2
        exit 1
    fi
    local helper
    helper="$(dirname -- "${BASH_SOURCE[0]}")/postgres-backup.sh"
    AFIME_DOCKER_SUDO=$(( ${#docker_command[@]} - 1 )) bash "$helper" "$db" "$root/backups" \
        "project=$project previous=$previous profile=$previous_mode target=${release##*/}"
}

record_release() {
    printf '%s %s\n' "${release##*/}" "$mode" > "$state.tmp"
    mv -f -- "$state.tmp" "$state"
}
