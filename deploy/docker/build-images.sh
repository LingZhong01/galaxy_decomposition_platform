#!/bin/sh
set -eu

HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CODE_ROOT=$(CDPATH= cd -- "$HERE/../../.." && pwd)
AGENT_ROOT="$CODE_ROOT/agent"
TAG=${1:-4.1.0}

docker buildx build --load \
  --build-context platform_source="$CODE_ROOT/platform_v4_local" \
  --build-context claude_source=/home/ad/.local/share/claude/versions \
  -f "$HERE/Dockerfile.platform" \
  -t "astro-workbench-platform:$TAG" \
  "$HERE"

docker buildx build --load \
  --build-context communication_source="$AGENT_ROOT/communication_service" \
  --build-context mcp_main_source="$AGENT_ROOT/new_version/galaxy_morphology_mcp" \
  --build-context mcp_restrict_source="$AGENT_ROOT/new_version/galaxy_morphology_mcp_restrict_disk_bulge_bar_agn" \
  --build-context galfit_source=/usr/local/bin \
  --build-context claude_source=/home/ad/.local/share/claude/versions \
  -f "$HERE/Dockerfile.agent" \
  -t "astro-workbench-agent-runtime:$TAG" \
  "$HERE"

if [ "${BUILD_GALFITS_GPU:-0}" = "1" ]; then
  docker buildx build --load \
    --build-arg AGENT_BASE_IMAGE="astro-workbench-agent-runtime:$TAG" \
    --build-context galfits_source="$AGENT_ROOT/GalfitS_zezhong" \
    -f "$HERE/Dockerfile.agent.galfits" \
    -t "astro-workbench-agent-galfits:$TAG" \
    "$HERE"
fi
