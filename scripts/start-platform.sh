#!/usr/bin/env bash
set -euo pipefail

cd /mnt/data/galaxy_decomposition_evaluation/code/platform_v4_local

export PLATFORM_PUBLIC_URL="${PLATFORM_PUBLIC_URL:-http://10.15.48.208:4173}"
export CHAT_SERVICE_URL="${CHAT_SERVICE_URL:-http://10.15.48.208:8030}"
export COMMUNICATION_SERVICE_URL="${COMMUNICATION_SERVICE_URL:-http://10.15.48.208:8010}"
export PLATFORM_STORAGE_ROOT="${PLATFORM_STORAGE_ROOT:-/mnt/data/galaxy_decomposition_evaluation/code/agent/oss_simulation_database}"
export PLATFORM_RUNTIME_ROOT="${PLATFORM_RUNTIME_ROOT:-/mnt/data/galaxy_decomposition_evaluation/code/platform_v4_local/runtime}"
export MODEL_SETTINGS_KEY_FILE="${MODEL_SETTINGS_KEY_FILE:-${PLATFORM_RUNTIME_ROOT}/model-settings.key}"
export MPLCONFIGDIR="${MPLCONFIGDIR:-${PLATFORM_RUNTIME_ROOT}/matplotlib}"
export FIT_EXECUTION_MODE="${FIT_EXECUTION_MODE:-remote}"

exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port 4173
