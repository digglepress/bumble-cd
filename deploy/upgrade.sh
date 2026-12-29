#!/usr/bin/env bash
#
# Upgrade BumbleCD to a pinned release image, with a database backup, .env merge,
# pull retries, and an automatic rollback if the new version never becomes healthy.
#
#   sudo ./deploy/upgrade.sh --latest
#   sudo ./deploy/upgrade.sh --image ghcr.io/OWNER/bumblecd@sha256:…
#
# Environment:
#   BUMBLECD_REPO=digglepress/bumble-cd
#   BUMBLECD_ENV_FILE=deploy/.env
#   BUMBLECD_REQUIRE_SIGNATURE=1
#   BUMBLECD_COSIGN_IDENTITY=https://github.com/OWNER/REPO/.github/workflows/release.yml@refs/tags/v1.2.3
#   BUMBLECD_HEALTH_TIMEOUT=180

set -euo pipefail

log()  { printf '\033[1;33m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

IMAGE=""
USE_LATEST=0
VERSION=""
REPO="${BUMBLECD_REPO:-digglepress/bumble-cd}"
while [ "$#" -gt 0 ]; do
    case "$1" in
        --image) [ "$#" -ge 2 ] || die "--image needs a reference."; IMAGE="$2"; shift 2 ;;
        --latest) USE_LATEST=1; shift ;;
        --version) [ "$#" -ge 2 ] || die "--version needs a release tag."; VERSION="$2"; shift 2 ;;
        --repo) [ "$#" -ge 2 ] || die "--repo needs OWNER/REPO."; REPO="$2"; shift 2 ;;
        --env) [ "$#" -ge 2 ] || die "--env needs a path."; BUMBLECD_ENV_FILE="$2"; shift 2 ;;
        -h|--help)
            printf '%s\n' \
                "Usage:" \
                "  sudo ./deploy/upgrade.sh --latest [--repo OWNER/REPO]" \
                "  sudo ./deploy/upgrade.sh --version vX.Y.Z [--repo OWNER/REPO]" \
                "  sudo ./deploy/upgrade.sh --image repo@sha256:…"
            exit 0
            ;;
        *) die "Unknown option: $1" ;;
    esac
done

[ "$(uname -s)" = "Linux" ] || die "upgrade.sh targets a Linux manager."
if [ "$(id -u)" -eq 0 ]; then SUDO=""; elif command -v sudo >/dev/null 2>&1; then SUDO="sudo"; else die "run as root or install sudo."; fi

SCRIPT="${BASH_SOURCE[0]}"
DEPLOY_DIR="$(cd "$(dirname "${SCRIPT}")" && pwd)"
ENV_FILE="${BUMBLECD_ENV_FILE:-${DEPLOY_DIR}/.env}"
[ -f "${ENV_FILE}" ] || die "cannot find ${ENV_FILE}."
[ -f "${DEPLOY_DIR}/docker-compose.yml" ] || die "cannot find deploy/docker-compose.yml."
if grep -q '^WAGGLE_SECRET_KEY=' "${ENV_FILE}" && ! grep -q '^BUMBLECD_SECRET_KEY=' "${ENV_FILE}"; then
    die "Run the matching BumbleCD installer once to migrate this installation before upgrading."
fi
exec 9>>"${ENV_FILE}.upgrade.lock"
flock -n 9 || die "another control-plane upgrade is already running."

if [ "${USE_LATEST}" -eq 1 ] || [ -n "${VERSION}" ]; then
    command -v curl >/dev/null 2>&1 || die "curl is required for --latest/--version."
    case "${REPO}" in */*) ;; *) die "--repo must be OWNER/REPO." ;; esac
    if [ -n "${VERSION}" ]; then
        RELEASE_BASE="https://github.com/${REPO}/releases/download/${VERSION}"
    else
        RELEASE_BASE="https://github.com/${REPO}/releases/latest/download"
    fi
    TMP_DIR="$(mktemp -d)"
    trap 'rm -rf "${TMP_DIR}"' EXIT
    log "Fetching release metadata from ${RELEASE_BASE}"
    curl -fsSL "${RELEASE_BASE}/bumblecd-release.env" -o "${TMP_DIR}/bumblecd-release.env" ||
        die "could not fetch bumblecd-release.env from ${RELEASE_BASE}."
    if curl -fsSL "${RELEASE_BASE}/bumblecd-release.env.sha256" -o "${TMP_DIR}/bumblecd-release.env.sha256" 2>/dev/null; then
        ( cd "${TMP_DIR}" && sha256sum -c bumblecd-release.env.sha256 >/dev/null ) ||
            die "bumblecd-release.env checksum verification failed."
    fi
    [ -n "${IMAGE}" ] || IMAGE="$(sed -n 's/^BUMBLECD_IMAGE=//p' "${TMP_DIR}/bumblecd-release.env" | head -n 1)"
    BUMBLECD_IMAGE_DIGEST="${BUMBLECD_IMAGE_DIGEST:-$(sed -n 's/^BUMBLECD_IMAGE_DIGEST=//p' "${TMP_DIR}/bumblecd-release.env" | head -n 1)}"
    BUMBLECD_COSIGN_IDENTITY="${BUMBLECD_COSIGN_IDENTITY:-$(sed -n 's/^BUMBLECD_COSIGN_IDENTITY=//p' "${TMP_DIR}/bumblecd-release.env" | head -n 1)}"
    BUMBLECD_COSIGN_ISSUER="${BUMBLECD_COSIGN_ISSUER:-$(sed -n 's/^BUMBLECD_COSIGN_ISSUER=//p' "${TMP_DIR}/bumblecd-release.env" | head -n 1)}"
    rm -rf "${TMP_DIR}"
    trap - EXIT
fi

[ -n "${IMAGE}" ] || die "Specify --image, --latest, or --version."
if [ "${BUMBLECD_UPGRADE_MANAGED:-0}" = 1 ]; then
    [[ "${IMAGE}" =~ ^ghcr\.io/digglepress/bumblecd@sha256:[a-f0-9]{64}$ ]] ||
        die "the release must publish a digest for the BumbleCD image."
fi
case "${IMAGE}" in
    *@sha256:*) ;;
    *)
        [ "${BUMBLECD_ALLOW_UNPINNED:-0}" = "1" ] || \
            die "release images must be pinned by digest (repo@sha256:…)."
        warn "upgrading to an unpinned image: ${IMAGE}"
        ;;
esac

compose() { ${SUDO} docker compose --env-file "${ENV_FILE}" -f "${DEPLOY_DIR}/docker-compose.yml" "$@"; }

verify_signature() {
    if [ -n "${BUMBLECD_IMAGE_DIGEST:-}" ]; then
        local actual="${IMAGE##*@}"
        [ "${actual}" = "${BUMBLECD_IMAGE_DIGEST}" ] ||
            die "image digest mismatch: expected ${BUMBLECD_IMAGE_DIGEST}, got ${actual}."
    fi
    if command -v cosign >/dev/null 2>&1 && [ -n "${BUMBLECD_COSIGN_IDENTITY:-}" ]; then
        log "Verifying the release signature"
        cosign verify \
            --certificate-identity "${BUMBLECD_COSIGN_IDENTITY}" \
            --certificate-oidc-issuer "${BUMBLECD_COSIGN_ISSUER:-https://token.actions.githubusercontent.com}" \
            "${IMAGE}" >/dev/null || die "the image signature did not verify."
    elif [ "${BUMBLECD_REQUIRE_SIGNATURE:-0}" = "1" ]; then
        die "BUMBLECD_REQUIRE_SIGNATURE=1 requires cosign and BUMBLECD_COSIGN_IDENTITY."
    else
        warn "signature verification skipped; set BUMBLECD_REQUIRE_SIGNATURE=1 in production."
    fi
}

OLD_IMAGE="$(compose ps -q web 2>/dev/null | head -n 1 | xargs -r ${SUDO} docker inspect --format '{{.Config.Image}}' 2>/dev/null || true)"
[ -n "${OLD_IMAGE}" ] || OLD_IMAGE="$(sed -n 's/^BUMBLECD_IMAGE=//p' "${ENV_FILE}" | tail -n 1)"
[ -n "${OLD_IMAGE}" ] || OLD_IMAGE="bumblecd:latest"

verify_signature
if [ "${BUMBLECD_UPGRADE_MANAGED:-0}" = 1 ]; then
    current="$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "${OLD_IMAGE}")"
    current="v${current#v}"
    [[ "${current}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] ||
        die "cannot determine the version of the running release image."
    if [ "${VERSION}" = "${current}" ] && [ "${IMAGE}" = "${OLD_IMAGE}" ]; then
        log "This release is already installed."
        exit 0
    fi
    if [ "${VERSION}" = "${current}" ] ||
        [ "$(printf '%s\n' "${current}" "${VERSION}" | sort -V | tail -n 1)" != "${VERSION}" ]; then
        die "a one-click upgrade requires a release newer than ${current}."
    fi
fi

command -v python3 >/dev/null || die "Safe upgrades require Python 3 on the manager. Refresh the installer."
python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "Safe upgrades require Python 3.8 or newer."
command -v curl >/dev/null || die "Safe upgrades require curl."
# Keep the exclusive lock on fd 9 through the entire monitored upgrade.
exec python3 -I -u "${DEPLOY_DIR}/safe_upgrade.py" "${ENV_FILE}" "${OLD_IMAGE}" "${IMAGE}" "${VERSION}"
