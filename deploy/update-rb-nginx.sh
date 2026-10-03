#!/usr/bin/env bash
set -euo pipefail

SOURCE="${1:-/tmp/app.example.invalid.nginx.conf}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
BACKUP_DIR="/etc/nginx/backups"

if [[ ${EUID} -ne 0 ]]; then
    echo "update-rb-nginx.sh must run as root" >&2
    exit 1
fi

test -f "${SOURCE}"
mapfile -t MATCHES < <(
    grep -RIl "server_name app.example.invalid" \
        /etc/nginx/sites-enabled /etc/nginx/conf.d 2>/dev/null || true
)
if [[ ${#MATCHES[@]} -ne 1 ]]; then
    echo "expected one active app.example.invalid config; found ${#MATCHES[@]}" >&2
    exit 1
fi

ACTIVE="$(readlink -f "${MATCHES[0]}")"
install -d -o root -g root -m 0700 "${BACKUP_DIR}"
BACKUP="${BACKUP_DIR}/$(basename "${ACTIVE}").${STAMP}"
cp -a "${ACTIVE}" "${BACKUP}"

restore() {
    cp -a "${BACKUP}" "${ACTIVE}" || true
    nginx -t >/dev/null 2>&1 && systemctl reload nginx || true
}
trap restore ERR

install -o root -g root -m 0644 "${SOURCE}" "${ACTIVE}"
nginx -t
systemctl reload nginx
systemctl is-active --quiet nginx

trap - ERR
echo "RB_NGINX_UPDATE_OK"
echo "NGINX_BACKUP=${BACKUP}"
