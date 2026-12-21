#!/usr/bin/env bash
set -euo pipefail

# Invoked only on the manager. No Docker socket or deployment secret in the website.
: "${WEBSITE_SERVICE_ID:?Set WEBSITE_SERVICE_ID to the numeric website service ID}"
[[ "$WEBSITE_SERVICE_ID" =~ ^[1-9][0-9]*$ ]]
cd "${BUMBLECD_INSTALL_DIR:-/opt/bumblecd}/deploy"
image=ghcr.io/digglepress/bumblecd-website
docker pull --quiet "$image:live" >/dev/null
refs=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$image:live")
while read -r ref; do
  if [[ "$ref" == "$image"@sha256:* ]]; then
    exec docker compose exec -T web python manage.py publish_website "$WEBSITE_SERVICE_ID" "${ref#*@}"
  fi
done <<< "$refs"
echo "Cannot resolve website image digest" >&2
exit 1
