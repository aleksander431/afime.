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

# Hash only the files copied into each service image. The manifest also pins
# the actual local image ID, so interrupted builds cannot poison a rollback.
build_digest() (
    set -euo pipefail
    cd "$release" || exit 1
    case "$1" in
        web|migrate|sync)
            set -- Dockerfile requirements.txt manage.py anime_tracker ;;
        jacred)
            set -- jacred.Dockerfile scripts/jacred-rutracker-1391.patch scripts/JacredLog.cs ;;
        jacred-refresh)
            set -- jacred.Dockerfile scripts/jacred-cron-job.sh scripts/jacred-schedule.sh ;;
        torrserver)
            set -- torrserver.Dockerfile scripts/torrserver-*.patch ;;
        rutracker-refresh)
            set -- rutracker.Dockerfile scripts/rutracker_refresh.py ;;
        *) exit 2 ;;
    esac
    find .dockerignore "$@" -type f ! -name '*.pyc' ! -path '*/__pycache__/*' -print0 |
        LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1
)

build_changes() {
    local services service digest image manifest="$root/releases/.images-$project"
    local -a pending=()
    local before running container
    services=$("${compose[@]}" config --services)
    # Older tags do not include the new build inputs. Let Compose build them.
    if [[ ! -f "$release/rutracker.Dockerfile" ]]; then
        "${compose[@]}" build
        : > "$manifest"
        return
    fi
    local -A hashes=()
    while read -r service; do
        case "$service" in
            web|migrate|sync|jacred|jacred-refresh|torrserver|rutracker-refresh) ;;
            *) continue ;;
        esac
        digest=$(build_digest "$service") || return 1
        hashes[$service]=$digest
        image=$("${docker_command[@]}" image inspect --format '{{.Id}}' "$project-$service" 2>/dev/null || true)
        # Bootstrap the first upgrade from a known local release, without
        # trusting an unrelated image that happens to have the same tag.
        if [[ ! -f $manifest && -n $image && $previous =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ && $previous != unknown && $previous != "${release##*/}" ]]; then
            before=$(release="$root/releases/$previous" build_digest "$service" 2>/dev/null || true)
            if [[ $before == "$digest" ]]; then
                container=$("${compose[@]}" ps -aq "$service")
                running=$("${docker_command[@]}" inspect --format '{{.Image}}' "$container" 2>/dev/null || true)
                if [[ $running == "$image" ]]; then continue; fi
            fi
        fi
        if [[ -z $image || ! -f $manifest ]] || ! grep -Fxq "$service $digest $image" "$manifest"; then
            pending+=("$service")
        fi
    done <<< "$services"
    if (( ${#pending[@]} )); then
        echo "Сборка: ${pending[*]}"
        "${compose[@]}" build "${pending[@]}" || return 1
    fi
    : > "$manifest.tmp"
    for service in "${!hashes[@]}"; do
        image=$("${docker_command[@]}" image inspect --format '{{.Id}}' "$project-$service") || return 1
        printf '%s %s %s\n' "$service" "${hashes[$service]}" "$image" >> "$manifest.tmp"
    done
    mv -f -- "$manifest.tmp" "$manifest"
}
