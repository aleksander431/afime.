#!/bin/sh
set -eu

config=/app/config/init.yaml
defaults=/app/defaults/init.yaml
if [ ! -f "$config" ]; then
    echo custom
    exit 0
fi

# Match the template shipped with the pinned image and preserve edited configs.
umask 077
prepared=$(mktemp /app/config/.afime-init.XXXXXX)
trap 'rm -f -- "$prepared"' EXIT
sed -e '/^flaresolverr:/,/^[^[:space:]]/ s@^  url: http://127\.0\.0\.1:8191/v1$@  url: http://flaresolverr:8191/v1@' \
    -e '/^flaresolverr:/,/^[^[:space:]]/ s@^  crawlUrl: http://127\.0\.0\.1:8193/v1$@  crawlUrl: ""@' \
    -e '/^cffetch:/,/^[^[:space:]]/ s@^  enable: true$@  enable: false@' \
    "$defaults" > "$prepared"

if cmp -s "$config" "$defaults"; then
    if cmp -s "$prepared" "$defaults"; then
        echo 'Штатные настройки JacRed для RuTracker изменились.' >&2
        exit 1
    fi
    mv -f -- "$prepared" "$config"
elif ! cmp -s "$config" "$prepared"; then
    echo custom
    exit 0
fi

if cmp -s "$config" /app/init.yaml; then
    echo ready
else
    echo restart
fi
