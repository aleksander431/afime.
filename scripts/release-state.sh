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
    [[ $mode == base || $mode == rutracker || $mode == lite || $mode == lite-search ]] || { echo "Некорректный профиль в $state" >&2; exit 1; }
else
    # Older installations did not record their profile. Include stopped services.
    tracker=$("${docker_command[@]}" ps -aq --filter "label=com.docker.compose.project=$project" --filter label=com.docker.compose.service=rutracker-refresh)
    if [[ -n $tracker ]]; then mode=rutracker; fi
fi
previous_mode=$mode
if [[ -n ${requested_mode:-} ]]; then
    if [[ ( -n $db || -f $state ) && $mode != "$requested_mode" && ( $mode == lite* || $requested_mode == lite* ) ]]; then
        echo "Для другой конфигурации Lite выберите отдельную установку и имя проекта Compose." >&2
        exit 1
    fi
    mode=$requested_mode
fi
if [[ $mode == rutracker ]]; then profile=(--profile rutracker); fi

configure_lite() {
    if [[ $mode == lite* ]]; then
        [[ -f "$release/compose.lite.yaml" ]] || { echo "Релиз не поддерживает Lite." >&2; return 1; }
        compose+=(-f "$release/compose.lite.yaml")
        if [[ $mode == lite-search ]]; then
            [[ -f "$release/compose.search.yaml" ]] || { echo "Релиз не поддерживает поиск Lite." >&2; return 1; }
            compose+=(-f "$release/compose.search.yaml" --profile search)
        fi
    fi
    if [[ -f "$release/compose.solver.yaml" ]] && { [[ $mode == rutracker ]] || grep -Eq '^AFIME_FLARESOLVERR=1[[:space:]]*$' "$root/.env"; }; then
        compose+=(-f "$release/compose.solver.yaml" --profile solver)
    fi
}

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
