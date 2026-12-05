#!/usr/bin/env bash
#
# AIQAV EC2 bootstrap script (Amazon Linux 2023 & Ubuntu 22.04+).
#
# Idempotently provisions a single raw Amazon EC2 t3.micro to run:
#   - Nginx (:80) serving the compiled React SPA (/var/www/aiqav) and proxying /api + /health
#   - FastAPI (127.0.0.1:8000) via Gunicorn + Uvicorn under systemd
#   - Optional one-time RDS PostgreSQL IAM Read-Only role & sample schema setup

set -euo pipefail

APP_USER="${APP_USER:-aiqav}"
APP_GROUP="${APP_GROUP:-aiqav}"
APP_ROOT="${APP_ROOT:-/opt/aiqav}"
REPO_URL="${REPO_URL:-https://github.com/shreyanshx/AI-Query-Analyser-Validator.git}"
REPO_BRANCH="${REPO_BRANCH:-feature/sql-analyzer-platform}"
REPO_DIR="${APP_ROOT}/AI-Query-Analyser-Validator"
WEB_ROOT="${WEB_ROOT:-/var/www/aiqav}"
ENV_DIR="${ENV_DIR:-/etc/aiqav}"
BACKEND_ENV_FILE="${ENV_DIR}/backend.env"
FRONTEND_ENV_FILE="${ENV_DIR}/frontend.env"
PYTHON_VERSION="${PYTHON_VERSION:-3.11}"
NODE_MAJOR="${NODE_MAJOR:-20}"

log() { printf '\n==> %s\n' "$*"; }

require_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    echo "This script must be run as root (use sudo)." >&2
    exit 1
  fi
}

ensure_swap() {
  # t3.micro has 1 GiB RAM; a 2 GiB swapfile prevents OOM kills during Vite/Monaco bundling.
  if ! swapon --show | grep -q '/swapfile'; then
    log "Configuring 2G /swapfile for t3.micro build stability"
    if [[ ! -f /swapfile ]]; then
      dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
      chmod 600 /swapfile
      mkswap /swapfile >/dev/null
    fi
    swapon /swapfile || true
    if ! grep -q '^/swapfile ' /etc/fstab; then
      echo '/swapfile swap swap defaults 0 0' >> /etc/fstab
    fi
  fi
}

detect_pkg_mgr() {
  if command -v dnf >/dev/null 2>&1; then
    echo "dnf"
  elif command -v apt-get >/dev/null 2>&1; then
    echo "apt"
  else
    echo "unsupported"
  fi
}

install_packages_dnf() {
  log "Installing packages via dnf (Amazon Linux 2023)"
  dnf -y install git nginx gcc "python${PYTHON_VERSION}" "python${PYTHON_VERSION}-devel" || \
    dnf -y install git nginx gcc python3.11 python3.11-devel

  if ! command -v node >/dev/null 2>&1 || [[ "$(node -v | sed 's/v\([0-9]*\).*/\1/')" -lt "${NODE_MAJOR}" ]]; then
    curl -fsSL "https://rpm.nodesource.com/setup_${NODE_MAJOR}.x" | bash -
    dnf -y install nodejs
  fi
}

install_packages_apt() {
  log "Installing packages via apt (Ubuntu/Debian)"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y software-properties-common curl ca-certificates git nginx gcc
  if ! command -v "python${PYTHON_VERSION}" >/dev/null 2>&1; then
    add-apt-repository -y ppa:deadsnakes/ppa || true
    apt-get update -y
    apt-get install -y "python${PYTHON_VERSION}" "python${PYTHON_VERSION}-venv" "python${PYTHON_VERSION}-dev"
  fi

  if ! command -v node >/dev/null 2>&1 || [[ "$(node -v | sed 's/v\([0-9]*\).*/\1/')" -lt "${NODE_MAJOR}" ]]; then
    curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" | bash -
    apt-get install -y nodejs
  fi
}

install_packages() {
  case "$(detect_pkg_mgr)" in
    dnf) install_packages_dnf ;;
    apt) install_packages_apt ;;
    *) echo "Unsupported package manager (need dnf or apt-get)." >&2; exit 1 ;;
  esac
}

ensure_user_and_dirs() {
  log "Ensuring application user '${APP_USER}' and directories exist"
  if ! getent group "${APP_GROUP}" >/dev/null 2>&1; then
    groupadd --system "${APP_GROUP}"
  fi
  if ! id "${APP_USER}" >/dev/null 2>&1; then
    useradd --system --gid "${APP_GROUP}" --home-dir "${APP_ROOT}" \
      --shell /usr/sbin/nologin "${APP_USER}" 2>/dev/null || \
    useradd --system --gid "${APP_GROUP}" --home-dir "${APP_ROOT}" \
      --shell /sbin/nologin "${APP_USER}"
  fi
  mkdir -p "${APP_ROOT}" "${WEB_ROOT}" "${ENV_DIR}"
  chown -R "${APP_USER}:${APP_GROUP}" "${APP_ROOT}"
}

sync_repo() {
  log "Syncing application source (${REPO_BRANCH}) into ${REPO_DIR}"
  git config --system --add safe.directory "${REPO_DIR}" || true
  if [[ -d "${REPO_DIR}/.git" ]]; then
    git -C "${REPO_DIR}" fetch --all --prune
    git -C "${REPO_DIR}" checkout "${REPO_BRANCH}"
    git -C "${REPO_DIR}" reset --hard "origin/${REPO_BRANCH}"
  else
    git clone --branch "${REPO_BRANCH}" "${REPO_URL}" "${REPO_DIR}"
  fi
  chown -R "${APP_USER}:${APP_GROUP}" "${REPO_DIR}"
}

build_frontend() {
  log "Building React frontend and publishing to ${WEB_ROOT}"
  if [[ -f "${FRONTEND_ENV_FILE}" ]]; then
    cp "${FRONTEND_ENV_FILE}" "${REPO_DIR}/frontend/.env.production"
  fi
  pushd "${REPO_DIR}/frontend" >/dev/null
  NODE_OPTIONS="--max-old-space-size=1024" npm ci
  NODE_OPTIONS="--max-old-space-size=1024" npm run build
  popd >/dev/null

  rm -rf "${WEB_ROOT:?}/"*
  cp -r "${REPO_DIR}/frontend/dist/." "${WEB_ROOT}/"
  chown -R "${APP_USER}:${APP_GROUP}" "${WEB_ROOT}"
}

build_backend() {
  log "Creating backend virtualenv and installing dependencies"
  pushd "${REPO_DIR}/backend" >/dev/null
  "python${PYTHON_VERSION}" -m venv .venv
  ./.venv/bin/python -m pip install --upgrade pip
  ./.venv/bin/pip install -e .
  ./.venv/bin/pip install gunicorn uvicorn
  popd >/dev/null
  chown -R "${APP_USER}:${APP_GROUP}" "${REPO_DIR}/backend/.venv"
}

ensure_backend_env() {
  log "Ensuring backend environment file at ${BACKEND_ENV_FILE}"
  if [[ ! -f "${BACKEND_ENV_FILE}" ]]; then
    grep -E '^[A-Z]' "${REPO_DIR}/.env.example" | grep -v '^VITE_' > "${BACKEND_ENV_FILE}" || true
    echo "  -> Created ${BACKEND_ENV_FILE} from .env.example placeholders."
  fi
  chmod 640 "${BACKEND_ENV_FILE}"
  chown root:"${APP_GROUP}" "${BACKEND_ENV_FILE}"
}

initialize_rds_if_configured() {
  if [[ -n "${RDS_HOST:-}" && -n "${RDS_MASTER_SECRET_ARN:-}" ]]; then
    log "Initializing RDS PostgreSQL read-only IAM role and sample schema"
    "${REPO_DIR}/backend/.venv/bin/python" "${REPO_DIR}/deployment/init_rds_readonly.py"
  fi
}

install_nginx_conf() {
  log "Installing Nginx site configuration"
  local src="${REPO_DIR}/deployment/nginx/aiqav.conf"
  if [[ -d /etc/nginx/sites-available ]]; then
    cp "${src}" /etc/nginx/sites-available/aiqav.conf
    ln -sf /etc/nginx/sites-available/aiqav.conf /etc/nginx/sites-enabled/aiqav.conf
    [[ -f /etc/nginx/sites-enabled/default ]] && rm -f /etc/nginx/sites-enabled/default
  else
    mkdir -p /etc/nginx/conf.d
    cat <<'NGINXMAIN' > /etc/nginx/nginx.conf
user nginx;
worker_processes auto;
error_log /var/log/nginx/error.log notice;
pid /run/nginx.pid;
include /usr/share/nginx/modules/*.conf;

events {
    worker_connections 1024;
}

http {
    log_format main '$remote_addr - $remote_user [$time_local] "$request" '
                    '$status $body_bytes_sent "$http_referer" '
                    '"$http_user_agent" "$http_x_forwarded_for"';
    access_log /var/log/nginx/access.log main;
    sendfile on;
    tcp_nopush on;
    keepalive_timeout 65;
    types_hash_max_size 4096;
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    include /etc/nginx/conf.d/*.conf;
}
NGINXMAIN
    cp "${src}" /etc/nginx/conf.d/aiqav.conf
  fi
  nginx -t
}

install_systemd_unit() {
  log "Installing systemd unit for the backend"
  cp "${REPO_DIR}/deployment/systemd/aiqav-backend.service" /etc/systemd/system/aiqav-backend.service
  systemctl daemon-reload
}

enable_services() {
  log "Enabling and (re)starting services"
  systemctl enable --now aiqav-backend
  systemctl restart aiqav-backend
  systemctl enable --now nginx
  systemctl restart nginx
}

main() {
  require_root
  ensure_swap
  install_packages
  ensure_user_and_dirs
  sync_repo
  build_frontend
  build_backend
  ensure_backend_env
  initialize_rds_if_configured
  install_nginx_conf
  install_systemd_unit
  enable_services
  log "Bootstrap complete. FastAPI on 127.0.0.1:8000; Nginx serving ${WEB_ROOT} on :80."
}

main "$@"
