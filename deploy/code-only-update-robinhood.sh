#!/usr/bin/env bash
set -euo pipefail

APP_DIR="/opt/robinhood-launcher"
SERVICE="robinhood-launcher.service"
PATCH_ARCHIVE="${1:-/tmp/robinhood-http-patch.tar.gz}"
CONFIG_PATCH="${2:-}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
STAGE_DIR="/opt/robinhood-launcher.http-stage-${STAMP}"
BACKUP_DIR="/opt/robinhood-launcher.code-backup-${STAMP}"
FAILED_DIR="/opt/robinhood-launcher.code-failed-${STAMP}"
APP_SWAPPED=0

if [[ ${EUID} -ne 0 ]]; then
    echo "code-only-update-robinhood.sh must run as root" >&2
    exit 1
fi

test -d "${APP_DIR}"
test -f "${PATCH_ARCHIVE}"
if [[ -n "${CONFIG_PATCH}" ]]; then
    test -f "${CONFIG_PATCH}"
fi
systemctl is-active --quiet "${SERVICE}"

# A code-only deployment must never execute queued launches during the swap.
curl -fsS http://127.0.0.1:8789/api/status \
    | python3 -c 'import json,sys; r=json.load(sys.stdin)["runtime"]; assert r["master"]["enabled"] is False; assert not r.get("wallet_groups", {}).get("operation_running", False)'

cp -a "${APP_DIR}" "${STAGE_DIR}"
tar -xzf "${PATCH_ARCHIVE}" -C "${STAGE_DIR}"
rm -f "${STAGE_DIR}/hotspot_radar/pons_volume.py"
if [[ -n "${CONFIG_PATCH}" ]]; then
    python3 -c '
import json
import pathlib
import sys

target_path = pathlib.Path(sys.argv[1])
patch_path = pathlib.Path(sys.argv[2])
target = json.loads(target_path.read_text(encoding="utf-8"))
patch = json.loads(patch_path.read_text(encoding="utf-8"))
allowed = {
    "launch_tax_rate_bps",
    "meme_accounts",
    "discovery_queries",
    "x_stream_discovery_queries",
    "x_stream_discovery_rule_names",
    "pons_copy_enabled",
    "pons_factory_address",
    "pons_api_base",
    "pons_copy_poll_seconds",
    "pons_copy_max_age_seconds",
    "pons_initial_buy_threshold_wei",
    "pons_trusted_deployers",
}
if not isinstance(target, dict) or not isinstance(patch, dict):
    raise ValueError("hotspot config and patch must be JSON objects")
if not set(patch).issubset(allowed):
    raise ValueError("config patch contains a non-feature key")
target.update(patch)
if "pons_copy_enabled" in patch:
    for key in (
        "pons_volume_monitor_enabled",
        "pons_volume_poll_seconds",
        "pons_volume_window_seconds",
        "pons_volume_threshold_usd",
        "pons_volume_max_age_seconds",
    ):
        target.pop(key, None)
target_path.write_text(
    json.dumps(target, ensure_ascii=False, indent=2) + "\n",
    encoding="utf-8",
)
' "${STAGE_DIR}/hotspot_config.json" "${CONFIG_PATCH}"
fi
/opt/robinhood-launcher-venv/bin/python -m compileall -q \
    "${STAGE_DIR}/hotspot_radar" "${STAGE_DIR}/run_hotspot.py"
/opt/robinhood-launcher-venv/bin/python -c '
import sys

sys.path.insert(0, sys.argv[1])
import hotspot_radar.server  # noqa: F401
' "${STAGE_DIR}"

restore_previous() {
    systemctl stop "${SERVICE}" >/dev/null 2>&1 || true
    if [[ ${APP_SWAPPED} -eq 1 ]]; then
        if [[ -d "${APP_DIR}" ]]; then
            mv "${APP_DIR}" "${FAILED_DIR}"
        fi
        if [[ -d "${BACKUP_DIR}" ]]; then
            mv "${BACKUP_DIR}" "${APP_DIR}"
        fi
    fi
    systemctl start "${SERVICE}" || true
}

trap 'restore_previous' ERR

systemctl stop "${SERVICE}"
mv "${APP_DIR}" "${BACKUP_DIR}"
APP_SWAPPED=1
mv "${STAGE_DIR}" "${APP_DIR}"
systemctl start "${SERVICE}"

for _ in $(seq 1 60); do
    if curl -fsS http://127.0.0.1:8789/api/health >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

curl -fsS http://127.0.0.1:8789/api/health >/dev/null
curl -fsS http://127.0.0.1:8789/api/status \
    | python3 -c 'import json,sys; assert json.load(sys.stdin)["runtime"]["master"]["enabled"] is False'
systemctl is-active --quiet "${SERVICE}"

trap - ERR
echo "ROBINHOOD_CODE_UPDATE_OK"
echo "APP_BACKUP=${BACKUP_DIR}"
