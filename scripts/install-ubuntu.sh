#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'EOF'
Использование: bash afime-ubuntu.run [--directory ПАПКА] [--no-admin] [--flaresolverr] [--rutracker | --lite [--search]]

По умолчанию afime устанавливается в ~/afime и доступен на 127.0.0.1:8000.
--lite       Только плеер, история и совместный просмотр.
--search     Дополнительно включить поиск раздач для Lite.
--no-admin   Не открывать диалог создания администратора.
--flaresolverr  Включить FlareSolverr для ручного поиска при новой установке.
--rutracker  Настроить RuTracker и запустить его фоновое обновление.
EOF
}

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

install_dir="$HOME/afime"
create_admin=1
profile=()
requested_mode=
search=0
solver=0
while (( $# )); do
    case "$1" in
        --directory)
            (( $# >= 2 )) && [[ -n "$2" && "$2" != --* ]] || fail 'Укажи папку после --directory.'
            install_dir=$2
            shift 2
            ;;
        --no-admin) create_admin=0; shift ;;
        --lite) [[ -z $requested_mode ]] || fail 'Выберите один режим.'; requested_mode=lite; shift ;;
        --search) search=1; shift ;;
        --flaresolverr) solver=1; shift ;;
        --rutracker) [[ -z $requested_mode ]] || fail 'Выберите один режим.'; requested_mode=rutracker; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; fail "Неизвестный параметр: $1" ;;
    esac
done

if (( search )); then
    [[ $requested_mode == lite ]] || fail '--search используется вместе с --lite.'
    requested_mode=lite-search
fi

. /etc/os-release
[[ ${ID:-} == ubuntu ]] || fail 'Этот пакет предназначен для Ubuntu.'
case "$(dpkg --print-architecture)" in
    amd64|arm64) ;;
    *) fail 'Пакет рассчитан на amd64 и arm64.' ;;
esac

archive_hash='@AFIME_ARCHIVE_SHA256@'
[[ "$archive_hash" =~ ^[a-f0-9]{64}$ ]] || fail 'Сначала собери пакет через scripts/package-ubuntu.py.'
archive() {
    awk '/^__AFIME_ARCHIVE_END__$/ { exit } copying { print } /^__AFIME_ARCHIVE__$/ { copying=1 }' "$0" | base64 -d
}
archive_digest=$(archive | sha256sum) || fail 'Не удалось прочитать архив afime.'
[[ ${archive_digest%% *} == "$archive_hash" ]] || fail 'Контрольная сумма архива не совпала. Скачай пакет заново.'

project=${AFIME_COMPOSE_PROJECT:-${COMPOSE_PROJECT_NAME:-afime}}
[[ "$project" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || fail 'Недопустимое имя проекта Compose.'

mkdir -p -- "$install_dir"
root=$(cd -- "$install_dir" && pwd -P)
umask 077
mkdir -p -- "$root/releases" "$root/scripts"
exec 9>"$root/releases/.update.lock"
flock -n 9 || fail 'В этой папке уже выполняется установка или обновление afime.'

staging=$(mktemp -d "$root/releases/.install.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT
release="$root/releases/package-${archive_hash:0:16}"
if [[ ! -d "$release" ]]; then
    mkdir -- "$staging/source"
    archive | tar -xzf - -C "$staging/source" --no-same-owner
    for file in compose.yaml Dockerfile .env.example scripts/update-ubuntu.sh scripts/release-state.sh scripts/postgres-backup.sh scripts/configure-rutracker.sh; do
        [[ -f "$staging/source/$file" ]] || fail "В архиве отсутствует $file."
    done
    mv -T -- "$staging/source" "$release"
fi

admin=()
if (( EUID != 0 )); then
    admin=(sudo)
fi

docker_packages=()
compose_package=docker-compose-v2
buildx_package=docker-buildx
if [[ $(dpkg-query -W -f='${db:Status-Status}' docker-ce-cli 2>/dev/null || true) == installed ]]; then
    compose_package=docker-compose-plugin
    buildx_package=docker-buildx-plugin
fi
command -v docker >/dev/null || docker_packages+=(docker.io)
docker compose version >/dev/null 2>&1 || docker_packages+=("$compose_package")
docker buildx version >/dev/null 2>&1 || docker_packages+=("$buildx_package")
if (( ${#docker_packages[@]} )); then
    echo 'Устанавливаем Docker и недостающие компоненты через APT.'
    "${admin[@]}" apt-get update
    "${admin[@]}" apt-get install -y --no-remove "${docker_packages[@]}"
fi

docker_command=(docker)
if ! docker info >/dev/null 2>&1; then
    docker_command=("${admin[@]}" docker)
    if ! "${docker_command[@]}" info >/dev/null 2>&1; then
        "${admin[@]}" systemctl start docker
    fi
fi
"${docker_command[@]}" info >/dev/null || fail 'Docker не запустился. Проверь состояние службы docker.'
"${docker_command[@]}" compose version >/dev/null
"${docker_command[@]}" buildx version >/dev/null

existing=1
if (( solver )) && [[ -f "$root/.env" ]] && ! grep -Eq '^AFIME_FLARESOLVERR=1[[:space:]]*$' "$root/.env"; then
    fail "Для существующей установки укажите AFIME_FLARESOLVERR=1 в .env."
fi
if [[ ! -f "$root/.env" ]]; then
    existing=0
    if "${docker_command[@]}" volume inspect "${project}_postgres_data" >/dev/null 2>&1; then
        fail "Проект $project уже содержит базу. Запусти установщик в папке с её .env или укажи другое имя через AFIME_COMPOSE_PROJECT."
    fi
    django_key=$(od -An -N48 -v -tx1 /dev/urandom | tr -d '[:space:]')
    postgres_password=$(od -An -N32 -v -tx1 /dev/urandom | tr -d '[:space:]')
    while IFS= read -r line || [[ -n "$line" ]]; do
        case "$line" in
            AFIME_FLARESOLVERR=*) printf 'AFIME_FLARESOLVERR=%s\n' "$solver" ;;
            DJANGO_SECRET_KEY=*) printf 'DJANGO_SECRET_KEY=%s\n' "$django_key" ;;
            POSTGRES_PASSWORD=*) printf 'POSTGRES_PASSWORD=%s\n' "$postgres_password" ;;
            *) printf '%s\n' "$line" ;;
        esac
    done < "$release/.env.example" > "$staging/.env"
    mv -T -- "$staging/.env" "$root/.env"
fi

if (( ! existing )) && [[ -z $requested_mode && ! -f "$root/releases/.state-$project" && -t 0 && -t 1 ]]; then
    echo '1. Full — каталог, плеер и совместный просмотр'
    echo '2. Lite — плеер, история и совместный просмотр'
    echo '3. Lite с поиском раздач'
    read -rp 'Выберите режим [1] ' choice
    case "$choice" in
        ""|1) ;; 2) requested_mode=lite ;; 3) requested_mode=lite-search ;;
        *) fail 'Неизвестный режим.' ;;
    esac
fi
source "$release/scripts/release-state.sh"
if [[ -n $db ]]; then existing=1; fi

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
if (( existing )); then backup_before_change; fi
build_changes
if (( ${#profile[@]} )); then
    echo 'Подготавливаем JacRed для RuTracker.'
    "${compose[@]}" up -d --no-build --wait --wait-timeout 240 jacred flaresolverr
    rutracker_config=$("${compose[@]}" exec -T jacred sh -s < "$release/scripts/configure-rutracker.sh")
    case "$rutracker_config" in
        restart) "${compose[@]}" restart jacred ;;
        ready) ;;
        custom) echo 'JacRed использует свой конфиг. Проверь настройки RuTracker в README.' ;;
        *) fail 'Не удалось проверить настройки RuTracker в JacRed.' ;;
    esac
fi
"${compose[@]}" up -d --no-build --wait --wait-timeout 240
record_release
for file in postgres-backup.sh release-state.sh update-ubuntu.sh; do
    install -m 700 -- "$release/scripts/$file" "$root/scripts/$file.tmp"
    mv -f -- "$root/scripts/$file.tmp" "$root/scripts/$file"
done
if (( ${#profile[@]} )); then
    echo 'Сервис обновления RuTracker запущен. Его журнал доступен через Compose.'
    printf '%q ' "${compose[@]}" logs --tail 30 rutracker-refresh
    echo
fi

admin_status=$("${compose[@]}" exec -T web python manage.py shell -c \
    'from django.contrib.auth import get_user_model; print(int(get_user_model().objects.filter(is_superuser=True, is_active=True).exists()))')
if [[ ${admin_status##*$'\n'} == 0 ]]; then
    if (( create_admin )) && [[ -t 0 && -t 1 ]]; then
        echo 'Создай первый аккаунт администратора.'
        "${compose[@]}" exec web python manage.py createsuperuser
    else
        printf 'Команда создания администратора: '
        printf '%q ' "${compose[@]}" exec web python manage.py createsuperuser
        echo
    fi
fi

printf 'afime установлен в %s. Открой http://%s/\n' "$root" "$("${compose[@]}" port web 8000)"
exit 0
: <<'__AFIME_ARCHIVE_END__'
__AFIME_ARCHIVE__
__AFIME_ARCHIVE_END__
