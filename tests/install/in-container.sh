#!/bin/sh
# Run the installer inside a fresh Linux container, the way a new user would.
#
#   docker run --rm -v "$PWD":/src:ro debian:12 sh /src/tests/install/in-container.sh bootstrap
#   docker run --rm --privileged -v /var/lib/docker -v "$PWD":/src:ro fedora:42 \
#     sh /src/tests/install/in-container.sh full
#
# The container starts as root with no Python, no sudo, and no Docker. Only curl
# and bash are added first, because the install command itself is curl | bash.
#
# bootstrap: the piped install path with --dry-run. The installer has to fetch
#            itself, install Python with the distro's package manager, and pass
#            its unit tests on that Python.
# full:      the real install, --yes --no-vpn, a second run, then --update. The installer installs Docker and
#            starts it without systemd, brings the stack up, and links it.
#            Needs --privileged. Then smoke.py checks the result.
set -eu

MODE="${1:-bootstrap}"

echo "== $(. /etc/os-release && echo "$PRETTY_NAME") ($(uname -m)), mode: $MODE"

# Only what a user needs to type the install command, and only when missing.
# (Rocky and Alma ship curl-minimal; asking for curl there conflicts with it.)
missing=""
for tool in curl bash tar gzip; do
  command -v "$tool" >/dev/null 2>&1 || missing="$missing $tool"
done
if [ -n "$missing" ]; then
  echo "Adding the tools the install command needs:$missing"
  # shellcheck disable=SC2086
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq $missing ca-certificates >/dev/null
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q $missing >/dev/null
  elif command -v pacman >/dev/null 2>&1; then
    pacman -Sy --noconfirm --needed $missing >/dev/null
  elif command -v zypper >/dev/null 2>&1; then
    zypper --non-interactive --quiet install $missing >/dev/null
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache -q $missing ca-certificates
  fi
fi

for tool in python3 sudo; do
  if command -v "$tool" >/dev/null 2>&1; then
    echo "note: $tool is already in this image"
  fi
done

# The repo as GitHub would serve it: one top-level folder in a tarball.
work="$(mktemp -d)"
mkdir -p "$work/jellyfin-kit-main"
tar -C /src --exclude=.git --exclude=__pycache__ --exclude=config --exclude=media --exclude=downloads \
  --exclude=.env --exclude=credentials.txt -cf - . | tar -C "$work/jellyfin-kit-main" -xf -
tar -C "$work" -czf "$work/main.tar.gz" jellyfin-kit-main
export JELLYFIN_KIT_URL="file://$work/main.tar.gz"
export HOME="${HOME:-/root}"
KIT="$HOME/jellyfin-kit"

if [ "$MODE" = "bootstrap" ]; then
  bash -s -- --dry-run </src/install.sh
  test -f "$KIT/stacklib.py"
  python3 -c 'import sys; print("python", sys.version.split()[0])'
  cd "$KIT"
  python3 -m unittest discover -s tests
  bash install.sh --render-only
  grep -q "container_name: bazarr" docker-compose.yml
  bash uninstall.sh --help >/dev/null
  echo "== bootstrap passed"
  exit 0
fi

if [ "$MODE" = "full" ]; then
  bash -s -- --yes --no-vpn </src/install.sh
  python3 "$KIT/tests/install/smoke.py" "$KIT"
  echo "== second run must change nothing and still pass"
  (cd "$KIT" && bash install.sh --yes --no-vpn)
  python3 "$KIT/tests/install/smoke.py" "$KIT"
  echo "== --update refreshes the installer, pulls images, and keeps the links"
  (cd "$KIT" && bash install.sh --yes --no-vpn --update)
  python3 "$KIT/tests/install/smoke.py" "$KIT"
  echo "== full install passed"
  exit 0
fi

echo "Unknown mode: $MODE (use bootstrap or full)" >&2
exit 2
