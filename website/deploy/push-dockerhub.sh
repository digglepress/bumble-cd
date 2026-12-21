#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${DOCKERHUB_USERNAME:-}" && -z "${DOCKERHUB_TOKEN:-}" ]]; then
  echo "::notice::Docker Hub publishing is disabled. Set DOCKERHUB_USERNAME and DOCKERHUB_TOKEN."
  exit 0
fi
: "${DOCKERHUB_USERNAME:?Set DOCKERHUB_USERNAME}"
: "${DOCKERHUB_TOKEN:?Set DOCKERHUB_TOKEN}"

namespace="${DOCKERHUB_NAMESPACE:-$DOCKERHUB_USERNAME}"
if [[ ! "$namespace" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
  echo "::error::Expected a Docker Hub account or organization name."
  exit 1
fi
target="docker.io/$namespace/bumblecd-website"
docker tag "$IMAGE:$GITHUB_RUN_ID" "$target:$GITHUB_RUN_ID"
docker tag "$IMAGE:$GITHUB_RUN_ID" "$target:latest"
printf '%s' "$DOCKERHUB_TOKEN" | docker login docker.io --username "$DOCKERHUB_USERNAME" --password-stdin
docker push "$target:$GITHUB_RUN_ID"
docker push "$target:latest"
