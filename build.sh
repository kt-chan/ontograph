#!/usr/bin/env bash
set -euo pipefail

IMAGE_NAME="${1:-oceanstore-graphengine}"
IMAGE_TAG="${2:-latest}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Building ${IMAGE_NAME}:${IMAGE_TAG} from ${SCRIPT_DIR}/docker/Dockerfile..."
docker build -f "${SCRIPT_DIR}/docker/Dockerfile" -t "${IMAGE_NAME}:${IMAGE_TAG}" "${SCRIPT_DIR}"
echo "Build complete: ${IMAGE_NAME}:${IMAGE_TAG}"
