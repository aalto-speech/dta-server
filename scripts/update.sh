#!/usr/bin/env bash
# Update the whole DTA stack on a deployment server (staging or production) in one go:
#
#   1. pull both images (app + inference) for the server's DTA_TAG, while the stack runs
#   2. stop the stack
#   3. run every database migration that ships with the new release (idempotent)
#   4. start the stack and check that the app answers, directly and through Caddy
#   5. remove the replaced images to free disk
#
# Config files (Caddyfile, compose.yaml, the systemd unit, this script) are only checked
# unless you pass --config, which shows each diff and asks before replacing: production's
# compose.yaml has hand-made GPU settings.
#
# Supported for updating to releases after v1.5.1, from v1.5.1 or later. Older versions may
# work but are not guaranteed.
#
# Usage (on the server, as the user that owns the stack):
#
#   ~/dta/update.sh              # the normal update
#   ~/dta/update.sh --config     # also review and update the config files
#
# Full guide: docs/UPDATING.md
set -euo pipefail

# ---------------------------------------------------------------------------- settings
APP_DIR="${APP_DIR:-${HOME}/dta}"
ENV_FILE="${ENV_FILE:-${HOME}/.config/dta/env}"
SERVICE="dta-compose.service"
SERVICE_FILE="${HOME}/.config/systemd/user/${SERVICE}"
GITHUB_REPO="${GITHUB_REPO:-aalto-speech/dta-server}"
GITHUB_TOKEN="${GITHUB_TOKEN:-}"
APP_IMAGE="ghcr.io/aalto-speech/dta-server"
INFERENCE_IMAGE="ghcr.io/aalto-speech/dta-server/inference"
DB_VOLUME="${DB_VOLUME:-dta_database}"
CONTAINERS=(dta dta-inference caddy)
# Seconds to wait for the app to answer after the restart.
APP_WAIT="${APP_WAIT:-90}"

# Config files: repo path, and where each lives on this server.
CONFIG_REPO_PATHS=("Caddyfile" "compose.yaml" "dta-compose.service" "scripts/update.sh")
config_local_path() {
  case "$1" in
  dta-compose.service) echo "${SERVICE_FILE}" ;;
  *) echo "${APP_DIR}/$(basename "$1")" ;;
  esac
}

UPDATE_CONFIG=0
ASSUME_YES=0
FORCE=0

usage() {
  cat <<EOF
Usage: $(basename "$0") [OPTIONS]

Update the DTA stack: pull new images, migrate the database, restart, verify.

Options:
  -c, --config   Also update the config files (Caddyfile, compose.yaml, ${SERVICE},
                 this script). Shows each file's diff and asks before replacing it;
                 the old file is kept as <file>.bak.
  -f, --force    Restart and migrate even if the images did not change.
  -y, --yes      Do not ask for confirmation (config diffs are still printed).
  -h, --help     Show this help.

The image tag comes from DTA_TAG in ${ENV_FILE}
(unset = latest = production, staging = staging, vX.Y.Z = a pinned release / rollback).
Supported for releases after v1.5.1, updating from v1.5.1 or later.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
  -c | --config) UPDATE_CONFIG=1 ;;
  -f | --force) FORCE=1 ;;
  -y | --yes) ASSUME_YES=1 ;;
  -h | --help) usage; exit 0 ;;
  *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done

# ---------------------------------------------------------------------------- helpers
if [[ -t 1 ]]; then
  BOLD=$'\e[1m' GREEN=$'\e[32m' YELLOW=$'\e[33m' RED=$'\e[31m' RESET=$'\e[0m'
else
  BOLD="" GREEN="" YELLOW="" RED="" RESET=""
fi
STEP=0
step() { STEP=$((STEP + 1)); printf '\n%s[%d] %s%s\n' "${BOLD}" "${STEP}" "$*" "${RESET}"; }
info() { printf '    %s\n' "$*"; }
ok() { printf '    %s✔ %s%s\n' "${GREEN}" "$*" "${RESET}"; }
warn() { printf '    %s! %s%s\n' "${YELLOW}" "$*" "${RESET}"; }
die() { printf '\n%s✘ %s%s\n' "${RED}" "$*" "${RESET}" >&2; exit 1; }

confirm() {
  [[ "${ASSUME_YES}" == 1 ]] && return 0
  local reply=""
  read -r -p "    $1 [y/N] " reply </dev/tty || true
  [[ "${reply}" =~ ^[Yy]([Ee][Ss])?$ ]]
}

image_id() { podman image inspect --format '{{.Id}}' "$1" 2>/dev/null || true; }

# Image a container was created from; empty if there is no such container.
container_image_id() { podman container inspect --format '{{.Image}}' "$1" 2>/dev/null || true; }

# True if every container runs and the app answers.
stack_is_up() {
  local name
  for name in "${CONTAINERS[@]}"; do
    [[ "$(podman container inspect --format '{{.State.Running}}' "${name}" 2>/dev/null)" == true ]] || return 1
  done
  app_get /status >/dev/null
}

# True if any of the stack's containers exists, running or not.
containers_exist() {
  local name
  for name in "${CONTAINERS[@]}"; do
    if podman container exists "${name}"; then return 0; fi
  done
  return 1
}

# The release the app image was built from: "1.5.0" on releases, "staging-<sha>" on dev.
image_version() {
  podman image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$1" 2>/dev/null |
    sed -n 's/^DTA_SERVER_VERSION=//p'
}

# Git ref matching an image version, so config and migrations come from the same commit.
version_to_ref() {
  case "$1" in
  staging-*) echo "${1#staging-}" ;;
  "" | 0.0.0-dev) echo "main" ;;
  *) echo "v$1" ;;
  esac
}

TMP_DIR="$(mktemp -d)"
chmod 700 "${TMP_DIR}"
trap 'rm -rf "${TMP_DIR}"' EXIT

# The token goes in a curl config file, not argv, to keep it out of the process list.
CURL_ARGS=(-fsSL --retry 2)
if [[ -n "${GITHUB_TOKEN}" ]]; then
  printf 'header = "Authorization: Bearer %s"\n' "${GITHUB_TOKEN}" >"${TMP_DIR}/curlrc"
  chmod 600 "${TMP_DIR}/curlrc"
  CURL_ARGS+=(--config "${TMP_DIR}/curlrc")
fi
gh_raw() { # <repo path> <output file>
  curl "${CURL_ARGS[@]}" -H "Accept: application/vnd.github.raw" \
    "https://api.github.com/repos/${GITHUB_REPO}/contents/$1?ref=${REF}" -o "$2"
}
gh_list() { # <repo dir>  -> file names, one per line
  curl "${CURL_ARGS[@]}" -H "Accept: application/vnd.github+json" \
    "https://api.github.com/repos/${GITHUB_REPO}/contents/$1?ref=${REF}" -o "${TMP_DIR}/listing.json" &&
    python3 -I -c 'import json, sys; print("\n".join(e["name"] for e in json.load(open(sys.argv[1]))))' \
      "${TMP_DIR}/listing.json"
}

app_get() { # <path>  -> body of http://localhost:8000<path> inside the app container
  podman exec dta python -c \
    "import sys, urllib.request; print(urllib.request.urlopen('http://localhost:8000$1', timeout=5).read().decode())" \
    2>/dev/null
}

# ---------------------------------------------------------------------------- preflight
step "Checking the server"
[[ "${EUID}" -ne 0 ]] || die "Run this as the user that owns the stack (e.g. ubuntu), not root."
command -v podman >/dev/null || die "podman is not installed."
command -v python3 >/dev/null || die "python3 is not installed (needed for database migrations)."
[[ -d "${APP_DIR}" ]] || die "App directory ${APP_DIR} not found. Is this a DTA server?"
[[ -f "${ENV_FILE}" ]] || die "Env file ${ENV_FILE} not found. Is this a DTA server?"

DTA_TAG="$(sed -n 's/^[[:space:]]*DTA_TAG=["'\'']\{0,1\}\([^"'\''[:space:]]*\).*/\1/p' "${ENV_FILE}" | tail -n1)"
TAG="${DTA_TAG:-latest}"
info "Image tag:   ${TAG}  (DTA_TAG in ${ENV_FILE})"

# Compare against the running containers, not the tag: the tag moves on pull, so a re-run
# after a failed update (or a manual pull) would otherwise skip it, migrations included.
OLD_TAG_APP_ID="$(image_id "${APP_IMAGE}:${TAG}")"
OLD_TAG_INF_ID="$(image_id "${INFERENCE_IMAGE}:${TAG}")"
OLD_APP_ID="$(container_image_id dta)"
OLD_INF_ID="$(container_image_id dta-inference)"
# No containers: the tag is the best guess of what ran last.
OLD_APP_ID="${OLD_APP_ID:-${OLD_TAG_APP_ID}}"
OLD_INF_ID="${OLD_INF_ID:-${OLD_TAG_INF_ID}}"
STACK_UP=0
if stack_is_up; then STACK_UP=1; fi
OLD_VERSION="$(image_version "${OLD_APP_ID}")"
if [[ "${STACK_UP}" == 1 ]]; then
  info "Running now: ${OLD_VERSION:-unknown}"
else
  warn "The stack is not fully running (stopped, or a previous update failed)."
  info "Last version: ${OLD_VERSION:-unknown}"
fi

# ---------------------------------------------------------------------------- pull
step "Pulling new images (the stack keeps running meanwhile)"
for image in "${APP_IMAGE}:${TAG}" "${INFERENCE_IMAGE}:${TAG}"; do
  info "${image}"
  if ! podman pull --quiet "${image}" >/dev/null; then
    die "Could not pull ${image}. The running stack was not touched; re-run to finish.
  If this says 'unauthorized', the ghcr login expired; see 'GitHub Container Registry
  (ghcr) access' in docs/WORKFLOW.md."
  fi
done

NEW_APP_ID="$(image_id "${APP_IMAGE}:${TAG}")"
NEW_INF_ID="$(image_id "${INFERENCE_IMAGE}:${TAG}")"
NEW_VERSION="$(image_version "${APP_IMAGE}:${TAG}")"
REF="$(version_to_ref "${NEW_VERSION}")"

IMAGES_CHANGED=0
if [[ "${OLD_APP_ID}" != "${NEW_APP_ID}" || "${OLD_INF_ID}" != "${NEW_INF_ID}" ]]; then
  IMAGES_CHANGED=1
  ok "New version: ${NEW_VERSION:-unknown}"
  if [[ "${OLD_APP_ID}" != "${NEW_APP_ID}" ]]; then info "app image changed"; fi
  if [[ "${OLD_INF_ID}" != "${NEW_INF_ID}" ]]; then info "inference image changed"; fi
else
  ok "Images are already up to date (${NEW_VERSION:-unknown})"
fi
# A stack that is down or broken still needs migrating and starting.
UPDATE_NEEDED="${IMAGES_CHANGED}"
if [[ "${STACK_UP}" == 0 ]]; then
  UPDATE_NEEDED=1
  info "The database will be migrated and the stack started."
fi

# ---------------------------------------------------------------------------- config
step "Checking config files against ${GITHUB_REPO}@${REF}"
CHANGED_CONFIG=()
for repo_path in "${CONFIG_REPO_PATHS[@]}"; do
  local_path="$(config_local_path "${repo_path}")"
  remote="${TMP_DIR}/config.$(basename "${repo_path}")"
  if ! gh_raw "${repo_path}" "${remote}" 2>/dev/null; then
    warn "${repo_path}: could not fetch, skipped"
    continue
  fi
  if [[ -f "${local_path}" ]] && cmp -s "${remote}" "${local_path}"; then
    info "${repo_path}: up to date"
  else
    CHANGED_CONFIG+=("${repo_path}")
    warn "${repo_path}: differs from the release"
  fi
done

CONFIG_APPLIED=0
if [[ ${#CHANGED_CONFIG[@]} -gt 0 && "${UPDATE_CONFIG}" == 1 ]]; then
  for repo_path in "${CHANGED_CONFIG[@]}"; do
    local_path="$(config_local_path "${repo_path}")"
    remote="${TMP_DIR}/config.$(basename "${repo_path}")"
    printf '\n    %s--- %s%s\n' "${BOLD}" "${local_path}" "${RESET}"
    diff -u --label "current ${local_path}" --label "release ${repo_path}" \
      "${local_path}" "${remote}" 2>/dev/null | sed 's/^/    /' || true
    if [[ "${repo_path}" == "compose.yaml" ]] && grep -q 'nvidia.com/gpu' "${local_path}" 2>/dev/null &&
      ! grep -q '^[^#]*nvidia.com/gpu' "${remote}"; then
      warn "The current compose.yaml gives the scorer the GPU and the release version does not."
      warn "If you replace it, re-add 'devices: [nvidia.com/gpu=all]' to the inference service"
      warn "(docs/SETUP.md, 'GPU runtime') or production scoring will run on the CPU / fail."
    fi
    if [[ "${repo_path}" == "compose.yaml" ]] && grep -q '^[^#]*network_mode: host' "${local_path}" 2>/dev/null &&
      ! grep -q '^[^#]*network_mode: host' "${remote}"; then
      warn "The current compose.yaml runs Caddy on the host network and the release version does not."
      warn "If you replace it, re-apply that setup (docs/SETUP.md, 'Client addresses') or Caddy"
      warn "sees every client as one address and the per-IP rate limits count everyone together."
    fi
    if confirm "Replace ${local_path}?"; then
      [[ -f "${local_path}" ]] && cp -p "${local_path}" "${local_path}.bak"
      mkdir -p "$(dirname "${local_path}")"
      # mv, not cp: a new inode is safe even for this script while it runs.
      if [[ "${repo_path}" == *.sh ]]; then chmod 755 "${remote}"; else chmod 644 "${remote}"; fi
      mv "${remote}" "${local_path}"
      ok "Updated ${local_path} (old copy: ${local_path}.bak)"
      CONFIG_APPLIED=1
    else
      info "Kept ${local_path}"
    fi
  done
elif [[ ${#CHANGED_CONFIG[@]} -gt 0 ]]; then
  info "Not changing them. Re-run with --config to review the diffs and update."
fi

# Without this key the app runs normally, so a missing one would only be noticed when a
# deletion request cannot be fulfilled. Releases before v1.7.0 do not use it.
uses_maintainer_key() { grep -qs '^[^#]*MAINTAINER_DELETE_KEY' "$1"; }
LOCAL_COMPOSE="$(config_local_path compose.yaml)"
KEY_PROBLEMS=()
if uses_maintainer_key "${LOCAL_COMPOSE}" || uses_maintainer_key "${TMP_DIR}/config.compose.yaml"; then
  # Only whether it has a value: the key itself is never printed.
  if ! grep -Eq "^[[:space:]]*MAINTAINER_DELETE_KEY=[\"']?[^\"'[:space:]]" "${ENV_FILE}"; then
    KEY_PROBLEMS+=("not set in ${ENV_FILE}")
  fi
  if ! uses_maintainer_key "${LOCAL_COMPOSE}"; then
    KEY_PROBLEMS+=("not passed to the app in ${LOCAL_COMPOSE}")
  fi
fi
if [[ ${#KEY_PROBLEMS[@]} -gt 0 ]]; then
  for problem in "${KEY_PROBLEMS[@]}"; do warn "MAINTAINER_DELETE_KEY is ${problem}"; done
  info "Until it is, maintainers cannot delete users who have a confirmed token."
  info "See v1.7.0 under 'Schema changes' in docs/UPDATING.md, then re-run with --force."
fi

if [[ "${UPDATE_NEEDED}" == 0 && "${CONFIG_APPLIED}" == 0 && "${FORCE}" == 0 ]]; then
  printf '\n%sNothing to update.%s (Use --force to restart and re-check migrations anyway.)\n' \
    "${GREEN}" "${RESET}"
  exit 0
fi

# ---------------------------------------------------------------------------- migrations
# Fetched before the stack stops, so a network problem does not cause downtime.
step "Fetching database migrations for ${REF}"
MIGRATIONS=()
if names="$(gh_list scripts/dta_production 2>/dev/null)"; then
  while IFS= read -r name; do
    [[ "${name}" =~ ^migrate_v[0-9_]+\.py$ ]] || continue
    gh_raw "scripts/dta_production/${name}" "${TMP_DIR}/${name}" ||
      die "Could not fetch ${name}. The running stack was not touched; re-run to finish."
    MIGRATIONS+=("${TMP_DIR}/${name}")
  done < <(printf '%s\n' "${names}" | sort -V)
  info "${#MIGRATIONS[@]} migration script(s) found"
else
  die "Could not list scripts/dta_production at ${REF}. The running stack was not touched;
  re-run to finish.
  (Private repo? Set GITHUB_TOKEN.)"
fi

# Also looked up before the stop. A missing volume means a wrong name, not a new server:
# carrying on would start the new app without migrating the real database.
DB_DIR="$(podman volume inspect --format '{{.Mountpoint}}' "${DB_VOLUME}" 2>/dev/null)" ||
  die "Database volume ${DB_VOLUME} not found. The running stack was not touched.
  Find its name with 'podman volume ls' and re-run with DB_VOLUME=<name>."
DB_PATH="${DB_DIR}/dta.db"

# ---------------------------------------------------------------------------- stop
step "Stopping the stack"
systemctl --user daemon-reload # in case the unit file changed, now or in a failed run
systemctl --user stop "${SERVICE}"
# systemd skips the unit's 'compose down' if the unit had failed or was never started, so
# make sure: the migrations need the app stopped, and the start needs new containers.
if containers_exist; then
  (cd "${APP_DIR}" && podman compose down) || true
fi
if containers_exist; then
  die "The stack's containers could not be removed, so the database was not migrated.
  Look at: podman ps -a"
fi
ok "Stopped"

# ---------------------------------------------------------------------------- migrate
step "Migrating the database"
if [[ ! -f "${DB_PATH}" ]]; then
  info "No database yet in volume ${DB_VOLUME}; the app creates it on start."
else
  info "Database: ${DB_PATH}"
  for script in "${MIGRATIONS[@]}"; do
    info "$(basename "${script}")"
    # Each script backs up the database first, and is a no-op if already applied.
    if ! python3 -I "${script}" --db "${DB_PATH}" --apply 2>&1 | sed 's/^/      /'; then
      # Left stopped on purpose: the app on a half-migrated schema could write bad data.
      die "Database migration $(basename "${script}") failed; the stack is left STOPPED.
  Read the output above. The pre-migration backup sits next to the database
  (${DB_DIR}/dta.db.pre-*). When fixed, start with: systemctl --user start ${SERVICE}"
    fi
  done
  ok "Database is on the current schema"
fi

# ---------------------------------------------------------------------------- start
step "Starting the stack"
STARTED=0
if systemctl --user start "${SERVICE}"; then
  STARTED=1
  ok "Started"
else
  warn "${SERVICE} failed to start. Check: journalctl --user -u ${SERVICE}"
fi

# ---------------------------------------------------------------------------- verify
step "Checking that the app answers"
HEALTHY=0
for ((i = 0; STARTED == 1 && i < APP_WAIT; i += 3)); do
  if status="$(app_get /status)"; then
    HEALTHY=1
    ok "App:       ${status}"
    break
  fi
  sleep 3
done

if [[ "${HEALTHY}" == 1 ]]; then
  DOMAIN="$(sed -n 's/^[[:space:]]*DOMAIN=["'\'']\{0,1\}\([^"'\''[:space:]]*\).*/\1/p' "${ENV_FILE}" | tail -n1)"
  DOMAIN="${DOMAIN:-localhost}"
  if curl -fsSk --max-time 10 --resolve "${DOMAIN}:8443:127.0.0.1" \
    "https://${DOMAIN}:8443/api/v1/ping" >/dev/null 2>&1; then
    ok "Caddy:     https://${DOMAIN}/api/v1/ping answers"
  else
    warn "Caddy:     https://${DOMAIN}/api/v1/ping did not answer. Check: podman logs caddy"
  fi

  if health="$(podman exec dta-inference curl -fsS --max-time 5 http://localhost:8000/health 2>/dev/null)"; then
    ok "Scorer:    ${health}"
  else
    info "Scorer:    still loading the model (~30 s on GPU, ~10 min on CPU)."
    info "           Follow with: podman logs -f dta-inference   (wait for \"ready:\")"
  fi
fi

# ---------------------------------------------------------------------------- result
if [[ "${HEALTHY}" != 1 ]]; then
  if [[ "${STARTED}" == 1 ]]; then
    printf '\n%s✘ The app did not answer within %ss.%s\n' "${RED}" "${APP_WAIT}" "${RESET}" >&2
  else
    printf '\n%s✘ The stack did not start.%s\n' "${RED}" "${RESET}" >&2
  fi
  echo "  Look at:  podman ps -a;  podman logs dta" >&2
  if [[ -n "${OLD_APP_ID}" && "${IMAGES_CHANGED}" == 1 ]]; then
    cat >&2 <<EOF
  The previous images were kept. To roll back to them:
    podman tag ${OLD_APP_ID:0:12} ${APP_IMAGE}:${TAG}
    podman tag ${OLD_INF_ID:0:12} ${INFERENCE_IMAGE}:${TAG}
    systemctl --user restart ${SERVICE}
EOF
  fi
  exit 1
fi

step "Cleaning up replaced images"
# Pre-pull tag images too: after an interrupted run they differ from the running ones.
REMOVED=" "
for old in "${OLD_APP_ID}" "${OLD_INF_ID}" "${OLD_TAG_APP_ID}" "${OLD_TAG_INF_ID}"; do
  if [[ -z "${old}" || "${old}" == "${NEW_APP_ID}" || "${old}" == "${NEW_INF_ID}" ||
    "${REMOVED}" == *" ${old} "* ]]; then
    continue
  fi
  REMOVED+="${old} "
  # Fails harmlessly if the image is still tagged (e.g. as a :vX.Y.Z rollback target).
  podman rmi "${old}" >/dev/null 2>&1 && info "removed ${old:0:12}" || true
done
ok "Done"

printf '\n%s✔ Update complete: %s → %s%s\n' "${GREEN}" "${OLD_VERSION:-unknown}" "${NEW_VERSION:-unknown}" "${RESET}"
