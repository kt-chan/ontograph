#!/usr/bin/env bash
set -euo pipefail

chmod 777 -R ./logs
chmod u+x ./*.sh

docker compose -f ./docker/docker-compose.yaml up -d
