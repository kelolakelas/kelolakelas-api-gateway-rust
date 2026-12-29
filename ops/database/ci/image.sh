#!/usr/bin/env bash
set -euo pipefail

IMAGE="${KEL_DB_IMAGE:-kel290-db}"
docker build -t "$IMAGE" .
python3 -B ci/image_smoke.py "$IMAGE"
