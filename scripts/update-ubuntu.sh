#!/usr/bin/env bash
set -euo pipefail

if (( $# > 1 )); then
    echo "Использование: bash scripts/update-ubuntu.sh [тег релиза | --backup-only]" >&2
    exit 2
fi

root=$(pwd -P)
if [[ ! -f "$root/.env" ]]; then
    echo "Запусти обновление из папки afime с действующим файлом .env." >&2
    exit 1
fi

repository=${AFIME_GITHUB_REPO:-aleksander431/afime.}
project=${AFIME_COMPOSE_PROJECT:-${COMPOSE_PROJECT_NAME:-afime}}
if [[ ! "$project" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then echo "Недопустимое имя проекта Compose." >&2; exit 1; fi
umask 077
mkdir -p -- "$root/releases"
exec 9>"$root/releases/.update.lock"
if ! flock -n 9; then
    echo "Обновление afime уже выполняется." >&2
    exit 1
fi

docker_command=(docker)
if [[ ${AFIME_DOCKER_SUDO:-0} == 1 ]]; then
    docker_command=(sudo docker)
fi
profile=()
requested_mode=
source "$(dirname -- "$0")/release-state.sh"
tag=${1:-}
if [[ $tag == --backup-only ]]; then
    release=backup-only
    backup_before_change
    exit 0
fi
if [[ -z "$tag" ]]; then
    tag=$(gh release view --repo "$repository" --json tagName --jq .tagName)
fi
if [[ ! "$tag" =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]]; then
    echo "Недопустимый тег релиза: $tag" >&2
    exit 1
fi
release="$root/releases/$tag"
if [[ ! -f "$release/compose.yaml" ]]; then
    staging=$(mktemp -d "$root/releases/.incoming.XXXXXX")
    trap 'rm -rf -- "$staging"' EXIT
    gh release download "$tag" --repo "$repository" --archive=tar.gz --output "$staging/source.tar.gz"
    mkdir -- "$staging/source"
    tar -xzf "$staging/source.tar.gz" --strip-components=1 -C "$staging/source"
    if [[ ! -f "$staging/source/compose.yaml" || ! -f "$staging/source/Dockerfile" ]]; then
        echo "В релизе $tag не найдены файлы afime для Docker Compose." >&2
        exit 1
    fi
    mv -T -- "$staging/source" "$release"
fi

compose=("${docker_command[@]}" compose --env-file "$root/.env" -f "$release/compose.yaml" -p "$project" "${profile[@]}")
configure_lite
if [[ -c /dev/dri/renderD128 && -f "$release/compose.vaapi.yaml" && ${AFIME_VAAPI:-auto} != off ]]; then
    AFIME_RENDER_GID=$(stat -c %g /dev/dri/renderD128)
    export AFIME_RENDER_GID
    # sudo normally clears the caller's environment. Forward only the device GID.
    if [[ ${compose[0]} == sudo ]]; then
        compose=(sudo "AFIME_RENDER_GID=$AFIME_RENDER_GID" "${compose[@]:1}")
    fi
    compose+=(-f "$release/compose.vaapi.yaml")
fi
"${compose[@]}" config --quiet
backup_before_change
build_changes
if ! "${compose[@]}" up -d --no-build --wait --wait-timeout 120; then
    echo "Обновление не завершено. Предыдущая версия: $previous. Проверь контейнеры и миграции перед возвратом." >&2
    exit 1
fi
record_release
echo "afime обновлён до $tag."
