#!/usr/bin/env bash
set -euo pipefail

IMAGE_NAME="${1:-oceanstore-graphengine}"
IMAGE_TAG="${2:-latest}"
CONTAINER_NAME="${CONTAINER_NAME:-oceanstore-graphengine}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Remove any existing container with the same name
if docker ps -a --format '{{.Names}}' | grep -qx "${CONTAINER_NAME}"; then
  echo "Removing existing container ${CONTAINER_NAME}..."
  docker rm -f "${CONTAINER_NAME}"
fi

ENV_ARGS=()
if [ -f "${SCRIPT_DIR}/.env" ]; then
  ENV_ARGS+=(--env-file "${SCRIPT_DIR}/.env" -v "${SCRIPT_DIR}/.env:/app/.env:ro")
fi

mkdir -p "${SCRIPT_DIR}/logs" "${SCRIPT_DIR}/exports"

echo "Starting ${CONTAINER_NAME} from ${IMAGE_NAME}:${IMAGE_TAG}..."
docker run -d \
  --name "${CONTAINER_NAME}" \
  "${ENV_ARGS[@]}" \
  --add-host=host.docker.internal:host-gateway \
  -p 8081:8081 \
  -p 8082:8082 \
  -p 7687:7687 \
  -p 5432:5432 \
  -p 3306:3306 \
  -v "${SCRIPT_DIR}/logs:/app/logs" \
  -v "${SCRIPT_DIR}/logs/memgraph:/var/log/memgraph" \
  -v "${SCRIPT_DIR}/exports:/app/exports" \
  -v "${SCRIPT_DIR}/config/supervisord.conf:/etc/supervisor/conf.d/supervisord.conf:ro" \
  "${IMAGE_NAME}:${IMAGE_TAG}"

echo "Container ${CONTAINER_NAME} is running."
echo "  Frontend: http://localhost:8081"
echo "  Backend:  http://localhost:8082"
echo "  Memgraph: bolt://localhost:7687"
