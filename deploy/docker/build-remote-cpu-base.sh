#!/bin/sh
set -eu

TAG=${1:-4.1.0}
docker build -f docker/Dockerfile.platform.cpu-base -t "astro-workbench-platform:$TAG" .
docker build -f docker/Dockerfile.agent.cpu-base -t "astro-workbench-agent-runtime:$TAG" .
