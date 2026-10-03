#!/usr/bin/env bash
set -euo pipefail

DOMAIN="app.example.invalid"
APP_USER="rb-launcher"
APP_DIR="/opt/robinhood-launcher"
VENV_DIR="/opt/robinhood-launcher-venv"
STATE_DIR="/var/lib/robinhood-launcher"
DATABASE_PATH="${STATE_DIR}/hotspot_radar.db"
ENV_TARGET="/etc/robinhood-launcher.env"
RELEASE_ARCHIVE="/tmp/robinhood-launcher-release.tar.gz"
WALLET_ARCHIVE="/tmp/robinhood-launcher-wallets.tar.gz"
ENV_UPLOAD="/tmp/robinhood-launcher.env"
RELEASE_DIR="/tmp/robinhood-launcher-release"
NGINX_SITE="/etc/nginx/sites-available/${DOMAIN}"
NGINX_ENABLED="/etc/nginx/sites-enabled/${DOMAIN}"
AUTH_FILE="/etc/nginx/.htpasswd-rb-launcher"
AUTH_USER="rbadmin"

cleanup() {
    rm -f "${RELEASE_ARCHIVE}" "${WALLET_ARCHIVE}" "${ENV_UPLOAD}"
    rm -rf "${RELEASE_DIR}"
}
trap cleanup EXIT

if [[ ${EUID} -ne 0 ]]; then
    echo "install-robinhood-launcher.sh must run as root" >&2
    exit 1
fi

test -f "${RELEASE_ARCHIVE}"
test -f "${WALLET_ARCHIVE}"
test -f "${ENV_UPLOAD}"

if ! python3 -m venv --help >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y python3-venv
fi
if ! command -v certbot >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y certbot
fi
if ! command -v htpasswd >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y apache2-utils
fi
if ! command -v tesseract >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y tesseract-ocr
fi

rm -rf "${RELEASE_DIR}"
mkdir -p "${RELEASE_DIR}"
tar -xzf "${RELEASE_ARCHIVE}" -C "${RELEASE_DIR}"
test -f "${RELEASE_DIR}/run_hotspot.py"
test -f "${RELEASE_DIR}/fund_wallets.py"
test -f "${RELEASE_DIR}/requirements-hotspot.txt"
test -f "${RELEASE_DIR}/hotspot_config.json"
test -d "${RELEASE_DIR}/hotspot_radar"

if ! id -u "${APP_USER}" >/dev/null 2>&1; then
    useradd --system --home-dir "${STATE_DIR}" --create-home --shell /usr/sbin/nologin "${APP_USER}"
fi

systemctl stop robinhood-launcher.service >/dev/null 2>&1 || true
rm -rf "${APP_DIR}"
install -d -o root -g root -m 0755 "${APP_DIR}"
cp -a \
    "${RELEASE_DIR}/run_hotspot.py" \
    "${RELEASE_DIR}/fund_wallets.py" \
    "${RELEASE_DIR}/hotspot_config.json" \
    "${RELEASE_DIR}/requirements-hotspot.txt" \
    "${RELEASE_DIR}/hotspot_radar" \
    "${APP_DIR}/"
chown -R root:root "${APP_DIR}"
find "${APP_DIR}" -type d -exec chmod 0755 {} +
find "${APP_DIR}" -type f -exec chmod 0644 {} +

python3 -m venv --clear "${VENV_DIR}"
"${VENV_DIR}/bin/pip" install --disable-pip-version-check --no-cache-dir \
    -r "${APP_DIR}/requirements-hotspot.txt"
chown -R root:root "${VENV_DIR}"

install -d -o "${APP_USER}" -g "${APP_USER}" -m 0700 \
    "${STATE_DIR}" "${STATE_DIR}/wallets"
if tar -tzf "${WALLET_ARCHIVE}" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
    echo "wallet archive contains an unsafe path" >&2
    exit 1
fi
find "${STATE_DIR}/wallets" -mindepth 1 -maxdepth 1 -type f -delete
tar -xzf "${WALLET_ARCHIVE}" -C "${STATE_DIR}/wallets"
test -f "${STATE_DIR}/wallets/registry.json"
chown -R "${APP_USER}:${APP_USER}" "${STATE_DIR}/wallets"
find "${STATE_DIR}/wallets" -type d -exec chmod 0700 {} +
find "${STATE_DIR}/wallets" -type f -exec chmod 0600 {} +

install -o root -g root -m 0600 "${ENV_UPLOAD}" "${ENV_TARGET}"
sed -i 's/\r$//' "${ENV_TARGET}"
sed -i '/^[[:space:]]*HOTSPOT_PUBLISH_MODE=/d' "${ENV_TARGET}"
sed -i '/^[[:space:]]*HOTSPOT_LIVE_CONFIRMATION=/d' "${ENV_TARGET}"
printf '\n# The authenticated frontend master switch is the operational start/stop gate.\nHOTSPOT_PUBLISH_MODE=portal\nHOTSPOT_LIVE_CONFIRMATION=LIVE_FLAP_TOKEN_LAUNCH_IS_IRREVERSIBLE\n' >> "${ENV_TARGET}"

cd "${APP_DIR}"
runuser -u "${APP_USER}" -- "${VENV_DIR}/bin/python" - <<PY
from hotspot_radar.storage import HotspotStore

store = HotspotStore("${DATABASE_PATH}")
store.set_runtime("automation_enabled", False)
store.close()
PY

install -o root -g root -m 0644 \
    "${RELEASE_DIR}/deploy/robinhood-launcher.service" \
    /etc/systemd/system/robinhood-launcher.service
systemctl daemon-reload
systemctl enable --now robinhood-launcher.service
systemctl restart robinhood-launcher.service

for _ in $(seq 1 40); do
    if curl --fail --silent --show-error \
        http://127.0.0.1:8789/api/health >/dev/null; then
        break
    fi
    sleep 1
done
curl --fail --silent --show-error http://127.0.0.1:8789/api/health >/dev/null

install -d -o root -g root -m 0755 /var/www/letsencrypt
if [[ ! -f "/etc/letsencrypt/live/${DOMAIN}/fullchain.pem" ]]; then
    install -o root -g root -m 0644 \
        "${RELEASE_DIR}/deploy/app.example.invalid.bootstrap.nginx.conf" \
        "${NGINX_SITE}"
    ln -sfn "${NGINX_SITE}" "${NGINX_ENABLED}"
    nginx -t
    systemctl reload nginx

    certbot certonly \
        --webroot \
        --webroot-path /var/www/letsencrypt \
        --domains "${DOMAIN}" \
        --cert-name "${DOMAIN}" \
        --preferred-challenges http \
        --non-interactive \
        --agree-tos \
        --register-unsafely-without-email \
        --keep-until-expiring
fi

install -d -o root -g root -m 0755 /etc/letsencrypt/renewal-hooks/deploy
install -o root -g root -m 0755 \
    "${RELEASE_DIR}/deploy/certbot-reload-nginx.sh" \
    /etc/letsencrypt/renewal-hooks/deploy/robinhood-launcher-reload-nginx

GENERATED_PASSWORD=""
if [[ ! -f "${AUTH_FILE}" ]]; then
    GENERATED_PASSWORD="REPLACE_ME"
    htpasswd -bcB "${AUTH_FILE}" "${AUTH_USER}" "${GENERATED_PASSWORD}" \
        >/dev/null
fi
chown root:www-data "${AUTH_FILE}"
chmod 0640 "${AUTH_FILE}"

install -o root -g root -m 0644 \
    "${RELEASE_DIR}/deploy/app.example.invalid.nginx.conf" \
    "${NGINX_SITE}"
ln -sfn "${NGINX_SITE}" "${NGINX_ENABLED}"
nginx -t
systemctl reload nginx

systemctl is-active --quiet robinhood-launcher.service
systemctl is-active --quiet nginx.service
curl --fail --silent --show-error http://127.0.0.1:8789/api/health >/dev/null
UNAUTH_STATUS="$(curl --silent --output /dev/null --write-out '%{http_code}' \
    "https://${DOMAIN}/api/health")"
test "${UNAUTH_STATUS}" = "401"
if [[ -n "${GENERATED_PASSWORD}" ]]; then
    curl --fail --silent --show-error \
        --user "${AUTH_USER}:${GENERATED_PASSWORD}" \
        "https://${DOMAIN}/api/health" >/dev/null
fi

echo "DEPLOYMENT_OK"
echo "LAUNCHER_URL=https://${DOMAIN}/"
echo "LAUNCHER_USER=${AUTH_USER}"
if [[ -n "${GENERATED_PASSWORD}" ]]; then
    echo "LAUNCHER_PASSWORD=${GENERATED_PASSWORD}"
else
    echo "LAUNCHER_PASSWORD=unchanged"
fi
