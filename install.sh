#!/usr/bin/env bash
# One command for the whole server: Docker on Linux, the media apps, and their accounts.
#
#   curl -fsSL https://raw.githubusercontent.com/Cosmin-Mare/jellyfin-kit/main/install.sh | bash
#
# Flags go after bash -s --, for example: bash -s -- --yes --no-vpn
set -euo pipefail

REPO_TARBALL="${JELLYFIN_KIT_URL:-https://github.com/Cosmin-Mare/jellyfin-kit/archive/refs/heads/main.tar.gz}"

script_dir() {
  if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
    cd "$(dirname "${BASH_SOURCE[0]}")" && pwd
  fi
}

fetch_installer() {
  local dest="$1"
  local tmp base item
  tmp="$(mktemp -d)"
  if ! curl -fsSL "$REPO_TARBALL" | tar -xz -C "$tmp" --strip-components=1; then
    rm -rf "$tmp"
    return 1
  fi
  mkdir -p "$dest"
  # Refresh the program files. Leave a server that is already here alone:
  # config, media, downloads, .env, and credentials.txt.
  shopt -s dotglob nullglob
  for item in "$tmp"/*; do
    base="$(basename "$item")"
    case "$base" in
      config|media|downloads|.env|credentials.txt)
        continue
        ;;
    esac
    rm -rf "${dest:?}/${base:?}"
    mv "$item" "${dest}/${base}"
  done
  shopt -u dotglob nullglob
  rm -rf "$tmp"
}

HERE="$(script_dir || true)"
if [[ -z "${HERE}" || ! -f "${HERE}/stacklib.py" ]]; then
  if [[ -n "${HERE}" ]]; then
    DEST="${JELLYFIN_DIR:-$HERE}"
  else
    DEST="${JELLYFIN_DIR:-${HOME:-/tmp}/jellyfin-kit}"
  fi
  echo "Saving the installer to ${DEST}"
  if fetch_installer "$DEST"; then
    echo "Installer files are in ${DEST}"
    export JELLYFIN_KIT_REFRESHED=1
  elif [[ -f "${DEST}/stacklib.py" ]]; then
    echo "Could not download the latest installer. Using the copy in ${DEST}."
    echo "Check the network, then rerun the same curl command to update."
  else
    echo "Could not download the installer from GitHub." >&2
    echo "Check the network, then rerun:" >&2
    echo "  curl -fsSL https://raw.githubusercontent.com/Cosmin-Mare/jellyfin-kit/main/install.sh | bash" >&2
    exit 1
  fi
  exec bash "${DEST}/install.sh" "$@"
fi

ROOT="$HERE"
cd "$ROOT"
echo "Working in ${ROOT}"

wants_update=0
for arg in "$@"; do
  [[ "$arg" == "--update" ]] && wants_update=1
done
# --update from a saved copy: fetch the newest installer first, then run that one.
# A git checkout is left alone, because the download would overwrite local edits.
if [[ "$wants_update" == 1 && -z "${JELLYFIN_KIT_REFRESHED:-}" ]]; then
  if [[ -d "${ROOT}/.git" ]]; then
    echo "This is a git checkout. Run git pull here to get the newest installer."
    echo "Continuing with the installer files that are here now."
  elif fetch_installer "$ROOT"; then
    echo "Installer updated in ${ROOT}"
    JELLYFIN_KIT_REFRESHED=1 exec bash "${ROOT}/install.sh" "$@"
  else
    echo "Could not download the newest installer. Updating with the copy in ${ROOT}."
  fi
fi

# Run a command as root: directly when this already is root, else through sudo.
as_root() {
  if [[ "$(id -u)" == 0 ]]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    echo "This step needs root: $*" >&2
    echo "Install sudo, or rerun the same command as root." >&2
    return 1
  fi
}

# Install packages with whichever package manager this Linux has.
# Names are the Debian ones; the few that differ are mapped here.
install_packages() {
  local pkgs=("$@")
  if command -v apt-get >/dev/null 2>&1; then
    as_root env DEBIAN_FRONTEND=noninteractive apt-get update
    as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "${pkgs[@]}"
  elif command -v dnf >/dev/null 2>&1; then
    as_root dnf install -y "${pkgs[@]}"
  elif command -v yum >/dev/null 2>&1; then
    as_root yum install -y "${pkgs[@]}"
  elif command -v pacman >/dev/null 2>&1; then
    pkgs=("${pkgs[@]/#python3/python}")
    as_root pacman -Sy --noconfirm --needed "${pkgs[@]}"
  elif command -v zypper >/dev/null 2>&1; then
    as_root zypper --non-interactive install "${pkgs[@]}"
  elif command -v apk >/dev/null 2>&1; then
    as_root apk add --no-cache "${pkgs[@]}"
  else
    echo "Install ${pkgs[*]} with your package manager, then rerun the same command." >&2
    return 1
  fi
}

python_ok() {
  # A real Python 3.9 or newer. On a Mac, /usr/bin/python3 can be a stub that
  # only offers to install the developer tools, so run it instead of trusting
  # that the file exists.
  command -v python3 >/dev/null 2>&1 &&
    python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' >/dev/null 2>&1
}

ensure_python() {
  if python_ok; then
    echo "Python 3 is already installed."
    return
  fi
  if [[ "$(uname -s)" != "Linux" ]]; then
    echo "This needs Python 3.9 or newer." >&2
    echo "On a Mac, run: xcode-select --install   (or install Python from https://www.python.org/downloads/)" >&2
    echo "Then rerun the same command." >&2
    exit 1
  fi
  echo "Python 3.9 or newer is missing. Installing it..."
  install_packages python3 || exit 1
  if ! python_ok; then
    echo "The Python this system installs is older than 3.9. Install Python 3.9 or newer, then rerun." >&2
    exit 1
  fi
}

docker_ready() {
  docker info >/dev/null 2>&1 || as_root docker info >/dev/null 2>&1
}

allow_container_forwarding() {
  # Some hosts keep an old iptables-legacy FORWARD DROP policy while Docker
  # writes its rules with iptables-nft. Containers can then see published
  # ports on the host and still be unable to reach each other.
  if ! command -v iptables-legacy >/dev/null 2>&1; then
    return
  fi
  policy="$(as_root iptables-legacy -S FORWARD 2>/dev/null | awk 'NR==1 && $1=="-P" && $2=="FORWARD" {print $3}')"
  if [[ "$policy" == "DROP" ]]; then
    echo "Allowing Docker containers to reach each other."
    as_root iptables-legacy -P FORWARD ACCEPT
  fi
}

start_docker_daemon() {
  if ! docker_ready; then
    if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
      as_root systemctl enable --now docker || true
    elif command -v rc-service >/dev/null 2>&1; then
      as_root rc-update add docker default >/dev/null 2>&1 || true
      as_root rc-service docker start || true
    fi
  fi
  if ! docker_ready; then
    echo "Starting the Docker daemon..."
    if ! pgrep -x dockerd >/dev/null 2>&1; then
      as_root mkdir -p /var/log
      as_root sh -c 'dockerd >/var/log/dockerd.log 2>&1 &'
    fi
    for _ in $(seq 1 40); do
      if docker_ready; then
        break
      fi
      sleep 1
    done
  fi
  if ! docker_ready; then
    echo "Docker is installed, but the daemon did not start." >&2
    echo "On Linux, run: sudo systemctl start docker" >&2
    echo "On macOS or Windows, open Docker Desktop." >&2
    echo "Then rerun the same command. Log: /var/log/dockerd.log" >&2
    exit 1
  fi
  allow_container_forwarding
}

install_docker() {
  if [[ "$(uname -s)" != "Linux" ]]; then
    echo "Docker is not installed." >&2
    echo "Install Docker Desktop, start it, then rerun the same command." >&2
    echo "https://docs.docker.com/desktop/" >&2
    exit 1
  fi
  echo "Installing Docker..."
  # Docker's own script covers Ubuntu, Debian, Raspberry Pi OS, Fedora, RHEL,
  # CentOS, Rocky, Alma, and Oracle Linux. The others use their own packages.
  if command -v pacman >/dev/null 2>&1; then
    install_packages docker docker-compose || exit 1
  elif command -v zypper >/dev/null 2>&1; then
    install_packages docker docker-compose || exit 1
  elif command -v apk >/dev/null 2>&1; then
    install_packages docker docker-cli-compose || exit 1
  else
    if ! command -v curl >/dev/null 2>&1; then
      install_packages curl ca-certificates || exit 1
    fi
    curl -fsSL https://get.docker.com | as_root sh || {
      echo "Docker's install script failed. Read the lines above." >&2
      echo "Install Docker for this system from https://docs.docker.com/engine/install/ and rerun." >&2
      exit 1
    }
  fi
}

ensure_docker() {
  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    if docker_ready; then
      echo "Docker is already installed and running."
    else
      echo "Docker is already installed, but the daemon is not running."
      echo "Starting it. If this fails: sudo systemctl start docker"
      echo "On macOS or Windows, open Docker Desktop, then rerun this command."
      start_docker_daemon
    fi
    return
  fi
  if command -v docker >/dev/null 2>&1; then
    echo "Docker is installed, and the Compose plugin is missing."
  fi
  install_docker
  start_docker_daemon
}

need_docker=1
for arg in "$@"; do
  case "$arg" in
    --help|-h|--render-only|--dry-run)
      need_docker=0
      ;;
  esac
done

ensure_python
if [[ "$need_docker" == 1 ]]; then
  ensure_docker
fi

exec python3 "$ROOT/stacklib.py" "$@"
