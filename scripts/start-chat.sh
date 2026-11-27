#!/usr/bin/env bash
set -euo pipefail

cd /mnt/data/galaxy_decomposition_evaluation/code/platform_v4_local
exec python3 -m uvicorn app.chat_service:app --host 0.0.0.0 --port 8030
