#!/bin/sh
set -eu

case "${GALAXY_MCP_VARIANT:-restrict}" in
  main)
    GALAXY_MCP_ROOT=/opt/mcp/main
    ;;
  restrict|restrict_disk_bulge_bar_agn)
    GALAXY_MCP_ROOT=/opt/mcp/restrict
    ;;
  *)
    echo "Unsupported GALAXY_MCP_VARIANT: ${GALAXY_MCP_VARIANT}" >&2
    exit 64
    ;;
esac

export GALAXY_MCP_ROOT
export PYTHONPATH="${GALAXY_MCP_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"
exec "$@"
