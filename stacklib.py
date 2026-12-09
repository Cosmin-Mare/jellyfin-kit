#!/usr/bin/env python3
"""One-command installer for the automated Jellyfin stack.

The manual guide creates Docker services and then asks you to click through
Jellyfin, qBittorrent, Sonarr, Radarr, Prowlarr, and the request app.
This module creates those accounts and links the apps over their HTTP APIs.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import json
import os
import re
import secrets
import select
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, fields
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping


ROOT = Path(__file__).resolve().parent
ENV_PATH = ROOT / ".env"
CREDENTIALS_PATH = ROOT / "credentials.txt"

TV_CATEGORY = "tv-sonarr"
MOVIE_CATEGORY = "radarr"
SONARR_SYNC_CATEGORIES = [5000, 5010, 5020, 5030, 5040, 5045, 5050, 5090]
RADARR_SYNC_CATEGORIES = [2000, 2010, 2020, 2030, 2040, 2045, 2050, 2060, 2070, 2080, 2090]

# The images the stack runs, and the version of each one this installer was last
# checked against. The setup talks to each app's API, so a new major release can
# change what it expects. Put IMAGE_TAG_<NAME> in .env to run another version,
# for example IMAGE_TAG_SONARR=4.0.21. Set it to latest to follow the newest build.
IMAGE_REPOS = {
    "JELLYFIN": "ghcr.io/linuxserver/jellyfin",
    "QBITTORRENT": "ghcr.io/linuxserver/qbittorrent",
    "PROWLARR": "lscr.io/linuxserver/prowlarr",
    "SONARR": "ghcr.io/linuxserver/sonarr",
    "RADARR": "ghcr.io/linuxserver/radarr",
    "SEERR": "ghcr.io/seerr-team/seerr",
    "BAZARR": "ghcr.io/linuxserver/bazarr",
    "FLARESOLVERR": "ghcr.io/flaresolverr/flaresolverr",
    "GLUETUN": "qmcgaw/gluetun",
}
IMAGE_TAGS = {
    "JELLYFIN": "version-12.2ubu2604",
    "QBITTORRENT": "5.2.4",
    "PROWLARR": "2.6.5",
    "SONARR": "4.0.20",
    "RADARR": "6.4.4",
    "SEERR": "v3.5.0",
    "BAZARR": "1.6.2",
    "FLARESOLVERR": "v3.5.2",
    "GLUETUN": "v3.41.3",
}
IMAGE_TAG_PREFIX = "IMAGE_TAG_"


def image_reference(name: str) -> str:
    """Compose image line value: the repository, and a tag that .env can override."""
    return f"{IMAGE_REPOS[name]}:${{{IMAGE_TAG_PREFIX}{name}:-{IMAGE_TAGS[name]}}}"


class SetupError(RuntimeError):
    """The stack could not be configured."""


@dataclass
class Settings:
    puid: str = "1000"
    pgid: str = "1000"
    tz: str = "America/New_York"
    config_dir: str = "./config"
    media_dir: str = "./media"
    download_dir: str = "./downloads"
    admin_user: str = "admin"
    admin_password: str = ""
    jellyfin_port: str = "8096"
    qbit_port: str = "8080"
    prowlarr_port: str = "9696"
    flaresolverr_port: str = "8191"
    sonarr_port: str = "8989"
    radarr_port: str = "7878"
    seerr_port: str = "5055"
    bazarr_port: str = "6767"
    subtitle_languages: str = "en"
    use_vpn: str = "1"
    vpn_service_provider: str = "ivpn"
    vpn_type: str = "openvpn"
    openvpn_user: str = ""
    openvpn_password: str = ""
    wireguard_private_key: str = ""
    wireguard_addresses: str = ""
    remote_access: str = "local"
    cloudflare_api_token: str = ""
    cloudflare_hostname: str = ""
    cloudflare_seerr_hostname: str = ""
    cloudflare_account_id: str = ""
    cloudflare_tunnel_id: str = ""
    cloudflare_tunnel_token: str = ""
    public_jellyfin_url: str = ""
    public_seerr_url: str = ""
    max_quality: str = "1080"

    @classmethod
    def from_mapping(cls, data: Mapping[str, str]) -> "Settings":
        known = {item.name for item in fields(cls)}
        values = {}
        for key, value in data.items():
            attr = key.lower()
            if attr in known:
                values[attr] = value
        return cls(**values)

    def as_env(self) -> dict[str, str]:
        return {item.name.upper(): str(getattr(self, item.name)) for item in fields(self)}

    @property
    def vpn_enabled(self) -> bool:
        return self.use_vpn.strip() not in {"0", "false", "no", "off"}


def load_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    data: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        try:
            parsed = shlex.split(line, posix=True)
        except ValueError:
            continue
        if len(parsed) != 1 or "=" not in parsed[0]:
            continue
        key, value = parsed[0].split("=", 1)
        data[key] = value
    return data


def merged_env() -> dict[str, str]:
    """File values, overridden by the process environment."""
    data = load_env_file(ENV_PATH)
    for item in fields(Settings):
        key = item.name.upper()
        if os.environ.get(key, "") != "":
            data[key] = os.environ[key]
    for key, value in os.environ.items():
        if key.startswith("GLUETUN_") and value != "":
            data[key] = value
    return data


def write_private_file(path: Path, text: str) -> None:
    """Write a file only its owner can read. It is never readable by others, even briefly."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        handle = os.fdopen(fd, "w", encoding="utf-8")
    except BaseException:
        os.close(fd)
        raise
    with handle:
        handle.write(text)
    os.chmod(path, 0o600)


def write_env_file(path: Path, settings: Settings, extra: Mapping[str, str] | None = None) -> None:
    lines = [
        "# Generated by install.sh. Mode 600. Do not commit.",
        "",
    ]
    for key, value in settings.as_env().items():
        lines.append(f"{key}={shlex.quote(value)}")
    # Keep image versions the user chose in .env. This file is rewritten on every run.
    chosen = {
        key: value
        for key, value in load_env_file(path).items()
        if key.startswith(IMAGE_TAG_PREFIX) and key.removeprefix(IMAGE_TAG_PREFIX) in IMAGE_REPOS and value
    }
    if chosen:
        lines.append("")
        lines.append("# Image versions chosen by you. Remove a line to use the version this installer ships.")
        for key, value in chosen.items():
            lines.append(f"{key}={shlex.quote(value)}")
    if extra:
        lines.append("")
        lines.append("# Extra Gluetun variables. Prefix GLUETUN_ is stripped in compose.")
        for key, value in extra.items():
            lines.append(f"{key}={shlex.quote(value)}")
    write_private_file(path, "\n".join(lines) + "\n")


def host_timezone() -> str:
    timezone = Path("/etc/timezone")
    if timezone.exists():
        value = timezone.read_text(encoding="utf-8").strip()
        if value:
            return value
    link = Path("/etc/localtime")
    if link.is_symlink():
        target = os.readlink(link)
        marker = "zoneinfo/"
        if marker in target:
            return target.split(marker, 1)[1]
    return "Etc/UTC"


MIN_ADMIN_PASSWORD = 6


def generate_password(length: int = 20) -> str:
    alphabet = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def password_problem(password: str) -> str:
    """Empty when every app in the stack can accept this password."""
    if len(password) < MIN_ADMIN_PASSWORD:
        return (
            f"That password is {len(password)} characters. "
            "qBittorrent refuses a password shorter than 6, and the same password is used for every app."
        )
    return ""


def prompt_admin_password(current: str, assume_yes: bool) -> str:
    if current and not password_problem(current):
        return current
    if current and password_problem(current):
        message = password_problem(current)
        if assume_yes or not can_prompt():
            raise SetupError(
                message + "\n\nSet ADMIN_PASSWORD to at least 6 characters and rerun ./install.sh."
            )
        print(message)
        print("Enter a new password of at least 6 characters. Press Enter to use a generated one.")
    while True:
        generated = generate_password()
        chosen = prompt(
            "Admin password (Jellyfin, Seerr, Sonarr, Radarr, Bazarr, Prowlarr, qBittorrent)",
            generated,
            secret=True,
            assume_yes=assume_yes,
        )
        problem = password_problem(chosen)
        if not problem:
            return chosen
        print(problem)
        print("Try again, or press Enter to use a generated password.")


def qbittorrent_password_secret(password: str) -> str:
    """PBKDF2-HMAC-SHA512 secret in qBittorrent's salt:hash form.

    Matches Utils::Password::PBKDF2::generate: 16-byte salt, 100000 rounds,
    64-byte digest, both pieces base64-encoded and joined with a colon.
    """
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, 100_000, dklen=64)
    return base64.b64encode(salt).decode("ascii") + ":" + base64.b64encode(digest).decode("ascii")


def qbittorrent_password_ini(password: str) -> str:
    """qBittorrent 5 reads the salt:hash text inside @ByteArray(), not a second base64 layer."""
    secret = qbittorrent_password_secret(password)
    return f'"@ByteArray({secret})"'


def verify_qbittorrent_secret(secret: str, password: str) -> bool:
    salt_b64, digest_b64 = secret.split(":", 1)
    salt = base64.b64decode(salt_b64)
    expected = base64.b64decode(digest_b64)
    actual = hashlib.pbkdf2_hmac("sha512", password.encode("utf-8"), salt, 100_000, dklen=64)
    return secrets.compare_digest(actual, expected)


def can_prompt() -> bool:
    """True when a person can answer, including curl | bash where stdin is the script."""
    if sys.stdin.isatty():
        return True
    return os.path.exists("/dev/tty")


def read_answer(prompt_text: str) -> str | None:
    if sys.stdin.isatty():
        try:
            return input(prompt_text)
        except EOFError:
            return None
    try:
        tty = open("/dev/tty", "r", encoding="utf-8")
    except OSError:
        return None
    try:
        print(prompt_text, end="", flush=True)
        line = tty.readline()
    finally:
        tty.close()
    if not line:
        return None
    return line


def prompt(label: str, default: str = "", secret: bool = False, assume_yes: bool = False) -> str:
    if assume_yes or not can_prompt():
        return default
    if secret:
        if default:
            print(f"{label}: press Enter to keep the generated password.")
        typed = getpass.getpass(f"{label}: ")
        return typed or default
    shown = f" [{default}]" if default else ""
    typed_line = read_answer(f"{label}{shown}: ")
    if typed_line is None:
        return default
    return typed_line.strip() or default


def confirm(label: str, default: bool = True, assume_yes: bool = False) -> bool:
    if assume_yes or not can_prompt():
        return default
    hint = "Y/n" if default else "y/N"
    typed_line = read_answer(f"{label} [{hint}]: ")
    if typed_line is None:
        return default
    typed = typed_line.strip().lower()
    if not typed:
        return default
    return typed in {"y", "yes"}


def render_compose(
    use_vpn: bool,
    gluetun_env: Iterable[str] = (),
    cloudflare: bool = False,
    cloudflare_local: bool = False,
) -> str:
    """Compose file for the guide's stack, plus Seerr for requests."""
    reserved = {
        "PUID",
        "PGID",
        "TZ",
        "VPN_SERVICE_PROVIDER",
        "VPN_TYPE",
        "OPENVPN_USER",
        "OPENVPN_PASSWORD",
        "WIREGUARD_PRIVATE_KEY",
        "WIREGUARD_ADDRESSES",
        "FIREWALL_OUTBOUND_SUBNETS",
        "UPDATER_PERIOD",
    }
    extra_lines = [
        f"      - {name}=${{GLUETUN_{name}}}"
        for name in gluetun_env
        if name not in reserved
    ]
    extra_block = ("\n" + "\n".join(extra_lines)) if extra_lines else ""
    if use_vpn:
        download_services = """
  gluetun:
    image: @IMAGE_GLUETUN@
    container_name: gluetun
    cap_add:
      - NET_ADMIN
    devices:
      - /dev/net/tun:/dev/net/tun
    ports:
      - "${QBIT_PORT:-8080}:8080"
      - "6881:6881"
      - "6881:6881/udp"
      - "${PROWLARR_PORT:-9696}:9696"
      - "${FLARESOLVERR_PORT:-8191}:8191"
    volumes:
      - ${CONFIG_DIR}/gluetun:/gluetun
    environment:
      - PUID=${PUID}
      - PGID=${PGID}
      - TZ=${TZ}
      - VPN_SERVICE_PROVIDER=${VPN_SERVICE_PROVIDER}
      - VPN_TYPE=${VPN_TYPE}
      - OPENVPN_USER=${OPENVPN_USER}
      - OPENVPN_PASSWORD=${OPENVPN_PASSWORD}
      - WIREGUARD_PRIVATE_KEY=${WIREGUARD_PRIVATE_KEY}
      - WIREGUARD_ADDRESSES=${WIREGUARD_ADDRESSES}
      - "FIREWALL_OUTBOUND_SUBNETS=${FIREWALL_OUTBOUND_SUBNETS:-172.16.0.0/12,192.168.0.0/16,10.0.0.0/8}"
      - "UPDATER_PERIOD=${UPDATER_PERIOD:-24h}"
{extra_block}
    restart: unless-stopped

  qbittorrent:
    image: @IMAGE_QBITTORRENT@
    container_name: qbittorrent
    environment:
      - PUID=${PUID}
      - PGID=${PGID}
      - TZ=${TZ}
      - WEBUI_PORT=8080
      - TORRENTING_PORT=6881
    volumes:
      - ${CONFIG_DIR}/qbittorrent:/config
      - ${DOWNLOAD_DIR}:/downloads
    network_mode: service:gluetun
    depends_on:
      - gluetun
    restart: unless-stopped

  prowlarr:
    image: @IMAGE_PROWLARR@
    container_name: prowlarr
    environment:
      - PUID=${PUID}
      - PGID=${PGID}
      - TZ=${TZ}
    volumes:
      - ${CONFIG_DIR}/prowlarr:/config
    network_mode: service:gluetun
    depends_on:
      - gluetun
    restart: unless-stopped

  flaresolverr:
    image: @IMAGE_FLARESOLVERR@
    container_name: flaresolverr
    environment:
      - LOG_LEVEL=info
      - TZ=${TZ}
    network_mode: service:gluetun
    depends_on:
      - gluetun
    restart: unless-stopped
"""
    else:
        download_services = """
  qbittorrent:
    image: @IMAGE_QBITTORRENT@
    container_name: qbittorrent
    environment:
      - PUID=${PUID}
      - PGID=${PGID}
      - TZ=${TZ}
      - WEBUI_PORT=8080
      - TORRENTING_PORT=6881
    volumes:
      - ${CONFIG_DIR}/qbittorrent:/config
      - ${DOWNLOAD_DIR}:/downloads
    ports:
      - "${QBIT_PORT:-8080}:8080"
      - "6881:6881"
      - "6881:6881/udp"
    restart: unless-stopped

  prowlarr:
    image: @IMAGE_PROWLARR@
    container_name: prowlarr
    environment:
      - PUID=${PUID}
      - PGID=${PGID}
      - TZ=${TZ}
    volumes:
      - ${CONFIG_DIR}/prowlarr:/config
    ports:
      - "${PROWLARR_PORT:-9696}:9696"
    restart: unless-stopped

  flaresolverr:
    image: @IMAGE_FLARESOLVERR@
    container_name: flaresolverr
    environment:
      - LOG_LEVEL=info
      - TZ=${TZ}
    ports:
      - "${FLARESOLVERR_PORT:-8191}:8191"
    restart: unless-stopped
"""
    if extra_block:
        download_services = download_services.replace("{extra_block}", extra_block)
    else:
        download_services = download_services.replace("\n{extra_block}", "")
    rendered = f"""name: jellyfin

services:
  jellyfin:
    image: @IMAGE_JELLYFIN@
    container_name: jellyfin
    environment:
      - PUID=${{PUID}}
      - PGID=${{PGID}}
      - TZ=${{TZ}}
    volumes:
      - ${{CONFIG_DIR}}/jellyfin:/config
      - ${{MEDIA_DIR}}:/media
    ports:
      - "${{JELLYFIN_PORT:-8096}}:8096"
    restart: unless-stopped
{download_services}
  sonarr:
    image: @IMAGE_SONARR@
    container_name: sonarr
    environment:
      - PUID=${{PUID}}
      - PGID=${{PGID}}
      - TZ=${{TZ}}
    volumes:
      - ${{CONFIG_DIR}}/sonarr:/config
      - ${{MEDIA_DIR}}/tv:/tv
      - ${{DOWNLOAD_DIR}}:/downloads
    ports:
      - "${{SONARR_PORT:-8989}}:8989"
    restart: unless-stopped

  radarr:
    image: @IMAGE_RADARR@
    container_name: radarr
    environment:
      - PUID=${{PUID}}
      - PGID=${{PGID}}
      - TZ=${{TZ}}
    volumes:
      - ${{CONFIG_DIR}}/radarr:/config
      - ${{MEDIA_DIR}}/movies:/movies
      - ${{DOWNLOAD_DIR}}:/downloads
    ports:
      - "${{RADARR_PORT:-7878}}:7878"
    restart: unless-stopped

  bazarr:
    image: @IMAGE_BAZARR@
    container_name: bazarr
    environment:
      - PUID=${{PUID}}
      - PGID=${{PGID}}
      - TZ=${{TZ}}
    volumes:
      - ${{CONFIG_DIR}}/bazarr:/config
      - ${{MEDIA_DIR}}/movies:/movies
      - ${{MEDIA_DIR}}/tv:/tv
    ports:
      - "${{BAZARR_PORT:-6767}}:6767"
    depends_on:
      - sonarr
      - radarr
    restart: unless-stopped

  seerr:
    image: @IMAGE_SEERR@
    container_name: seerr
    user: "${{PUID}}:${{PGID}}"
    environment:
      - LOG_LEVEL=info
      - TZ=${{TZ}}
    volumes:
      - ${{CONFIG_DIR}}/seerr:/app/config
    ports:
      - "${{SEERR_PORT:-5055}}:5055"
    depends_on:
      - jellyfin
      - sonarr
      - radarr
    restart: unless-stopped
"""
    # The credentials file is mode 600. The image's default user cannot read it.
    # Root can, which is also how an existing cloudflared container is usually run.
    if cloudflare_local:
        rendered += """
  cloudflared:
    image: cloudflare/cloudflared:latest
    container_name: cloudflared
    user: "0:0"
    command: tunnel --no-autoupdate --config /etc/cloudflared/config.yml run
    volumes:
      - ${CONFIG_DIR}/cloudflared/config.yml:/etc/cloudflared/config.yml:ro
      - ${CONFIG_DIR}/cloudflared/credentials.json:/etc/cloudflared/credentials.json:ro
    depends_on:
      - jellyfin
      - seerr
    restart: unless-stopped
"""
    elif cloudflare:
        rendered += """
  cloudflared:
    image: cloudflare/cloudflared:latest
    container_name: cloudflared
    command: tunnel --no-autoupdate run
    environment:
      - TUNNEL_TOKEN=${CLOUDFLARE_TUNNEL_TOKEN}
    depends_on:
      - jellyfin
      - seerr
    restart: unless-stopped
"""
    for name in IMAGE_REPOS:
        rendered = rendered.replace(f"@IMAGE_{name}@", image_reference(name))
    return rendered


def write_qbittorrent_conf(config_dir: Path, username: str, password: str, use_vpn: bool) -> None:
    """Seed the WebUI account before qBittorrent generates a one-shot password."""
    conf_dir = config_dir / "qbittorrent" / "qBittorrent"
    conf_dir.mkdir(parents=True, exist_ok=True)
    conf_path = conf_dir / "qBittorrent.conf"
    if conf_path.exists():
        refresh_qbittorrent_account(conf_path, username, password)
        return
    interface = ""
    if use_vpn:
        interface = "\nSession\\Interface=tun0\nSession\\InterfaceName=tun0"
    password_ini = qbittorrent_password_ini(password)
    contents = f"""[BitTorrent]
Session\\AddTorrentStopped=false
Session\\DefaultSavePath=/downloads/completed
Session\\Port=6881
Session\\QueueingSystemEnabled=true
Session\\TempPath=/downloads/incomplete
Session\\TempPathEnabled=true{interface}

[LegalNotice]
Accepted=true

[Preferences]
Connection\\PortRangeMin=6881
Downloads\\SavePath=/downloads/completed
Downloads\\TempPath=/downloads/incomplete
Downloads\\TempPathEnabled=true
General\\Locale=en
WebUI\\Address=0.0.0.0
WebUI\\AuthSubnetWhitelistEnabled=false
WebUI\\CSRFProtection=false
WebUI\\ClickjackingProtection=true
WebUI\\HostHeaderValidation=false
WebUI\\LocalHostAuth=true
WebUI\\Password_PBKDF2={password_ini}
WebUI\\Port=8080
WebUI\\SecureCookie=false
WebUI\\ServerDomains=*
WebUI\\UseUPnP=false
WebUI\\Username={username}
"""
    conf_path.write_text(contents, encoding="utf-8")


def refresh_qbittorrent_account(conf_path: Path, username: str, password: str) -> None:
    """Update the WebUI login in an existing qBittorrent.conf and leave the other settings."""
    text = conf_path.read_text(encoding="utf-8")
    updated = _replace_conf_line(text, r"WebUI\Username", username)
    updated = _replace_conf_line(updated, r"WebUI\Password_PBKDF2", qbittorrent_password_ini(password))
    if updated != text:
        conf_path.write_text(updated, encoding="utf-8")


def _replace_conf_line(text: str, key: str, value: str) -> str:
    prefix = key + "="
    lines = text.splitlines()
    found = False
    for index, line in enumerate(lines):
        if line.startswith(prefix):
            lines[index] = prefix + value
            found = True
            break
    if not found:
        lines.append(prefix + value)
    return "\n".join(lines) + "\n"


def prepare_directories(settings: Settings) -> None:
    config_dir = (ROOT / settings.config_dir).resolve()
    media_dir = (ROOT / settings.media_dir).resolve()
    download_dir = (ROOT / settings.download_dir).resolve()
    for path in (
        config_dir,
        config_dir / "jellyfin",
        config_dir / "gluetun",
        config_dir / "qbittorrent",
        config_dir / "prowlarr",
        config_dir / "flaresolverr",
        config_dir / "sonarr",
        config_dir / "radarr",
        config_dir / "seerr",
        config_dir / "bazarr",
        media_dir / "tv",
        media_dir / "movies",
        download_dir / "completed",
        download_dir / "incomplete",
    ):
        path.mkdir(parents=True, exist_ok=True)
        _give_to_user(path, settings.puid, settings.pgid)
    write_qbittorrent_conf(config_dir, settings.admin_user, settings.admin_password, settings.vpn_enabled)
    for path in (config_dir, media_dir, download_dir):
        _give_tree_to_user(path, settings.puid, settings.pgid)


def _give_to_user(path: Path, puid: str, pgid: str) -> None:
    try:
        os.chmod(path, 0o775)
        os.chown(path, int(puid), int(pgid))
    except (PermissionError, ValueError):
        if shutil.which("sudo") is None:
            raise
        subprocess.run(["sudo", "chown", f"{puid}:{pgid}", str(path)], check=True)
        subprocess.run(["sudo", "chmod", "775", str(path)], check=True)


def _give_tree_to_user(path: Path, puid: str, pgid: str) -> None:
    try:
        uid = int(puid)
        gid = int(pgid)
    except ValueError:
        return
    needs_sudo = False
    for current, dirs, files_ in os.walk(path):
        try:
            os.chown(current, uid, gid)
            for name in dirs + files_:
                os.chown(Path(current) / name, uid, gid)
        except PermissionError:
            needs_sudo = True
            break
    if needs_sudo and shutil.which("sudo"):
        subprocess.run(["sudo", "chown", "-R", f"{puid}:{pgid}", str(path)], check=True)


class ApiClient:
    def __init__(self, base_url: str, timeout: float = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.cookies = CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))
        self.headers: dict[str, str] = {}

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        form: Mapping[str, Any] | None = None,
        expected: Iterable[int] = (200, 201, 202, 204),
        headers: Mapping[str, str] | None = None,
    ) -> tuple[int, Any]:
        url = self.base_url + path
        data = None
        req_headers = {"Accept": "application/json", **self.headers}
        if headers:
            req_headers.update(headers)
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        elif form is not None:
            data = urllib.parse.urlencode(form, doseq=True).encode("utf-8")
            req_headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as error:
            status = error.code
            raw = error.read()
        body: Any = raw.decode("utf-8", errors="replace") if raw else ""
        if body and "application/json" in req_headers.get("Accept", ""):
            try:
                body = json.loads(body)
            except json.JSONDecodeError:
                pass
        if status not in set(expected):
            detail = body if isinstance(body, str) else json.dumps(body)[:800]
            raise SetupError(f"{method} {url} returned {status}: {detail}")
        return status, body


def wait_until(label: str, check: Callable[[], bool], timeout: float = 240, pause: float = 2) -> None:
    deadline = time.time() + timeout
    last_error = "not ready"
    while time.time() < deadline:
        try:
            if check():
                return
        except Exception as error:  # noqa: BLE001 - keep polling through startup races
            last_error = str(error)
        time.sleep(pause)
    raise SetupError(f"Timed out waiting for {label}: {last_error}")


def jellyfin_is_ready(base_url: str) -> bool:
    """Jellyfin serves an HTML splash with 503 until the API answers JSON."""
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/System/Info/Public", timeout=5) as response:
            if response.status >= 500:
                return False
            payload = json.loads(response.read().decode("utf-8"))
    except Exception:
        return False
    return isinstance(payload, dict) and "StartupWizardCompleted" in payload


def service_is_up(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status < 500
    except urllib.error.HTTPError as error:
        return error.code < 500
    except Exception:
        return False


def read_api_key(config_xml: Path) -> str:
    if not config_xml.exists():
        return ""
    try:
        root = ET.parse(config_xml).getroot()
    except ET.ParseError:
        return ""
    value = root.findtext("ApiKey") or ""
    return value.strip()


def patch_servarr_auth(config_xml: Path) -> None:
    tree = ET.parse(config_xml)
    root = tree.getroot()
    for tag, value in (
        ("AuthenticationMethod", "External"),
        ("AuthenticationRequired", "DisabledForLocalAddresses"),
    ):
        element = root.find(tag)
        if element is None:
            element = ET.SubElement(root, tag)
        element.text = value
    tree.write(config_xml, encoding="utf-8", xml_declaration=True)


def cap_profile(profile: dict[str, Any], max_resolution: int = 1080) -> dict[str, Any]:
    """Allow qualities up to max_resolution and upgrade until the best allowed one."""

    def resolution(item: dict[str, Any]) -> int:
        quality = item.get("quality") or {}
        return int(quality.get("resolution") or 0)

    def quality_name(item: dict[str, Any]) -> str:
        quality = item.get("quality") or {}
        return str(quality.get("name") or item.get("name") or "")

    def walk(items: list[dict[str, Any]]) -> None:
        for item in items:
            children = item.get("items")
            if children:
                walk(children)
                item["allowed"] = any(child.get("allowed") for child in children)
                continue
            name = quality_name(item)
            res = resolution(item)
            if res > max_resolution or (max_resolution < 2160 and "2160" in name):
                item["allowed"] = False
            elif res >= 720:
                item["allowed"] = True

    def cutoff(items: list[dict[str, Any]]) -> int | None:
        best_id = None
        best_rank = -1
        for item in items:
            children = item.get("items")
            if children:
                nested = cutoff(children)
                child_res = max((resolution(child) for child in children), default=0)
                rank = child_res + (50 if "bluray" in quality_name(item).lower() else 0)
                if item.get("allowed") and nested is not None and rank >= best_rank and child_res <= max_resolution:
                    best_id = item.get("id", nested)
                    best_rank = rank
                continue
            if not item.get("allowed"):
                continue
            res = resolution(item)
            if res > max_resolution:
                continue
            name = quality_name(item).lower()
            rank = res + (50 if "bluray" in name else 0)
            quality_id = (item.get("quality") or {}).get("id")
            if quality_id is not None and rank >= best_rank:
                best_id = quality_id
                best_rank = rank
        return best_id

    items = profile.get("items") or []
    walk(items)
    chosen = cutoff(items)
    profile["upgradeAllowed"] = True
    if chosen is not None:
        profile["cutoff"] = chosen
    return profile


def cap_profile_at_1080(profile: dict[str, Any]) -> dict[str, Any]:
    return cap_profile(profile, 1080)


def max_resolution(settings: Settings) -> int:
    return 2160 if settings.max_quality.strip() in {"2160", "4k", "4K"} else 1080


def apply_field_values(fields: list[dict[str, Any]], overrides: Mapping[str, Any]) -> list[dict[str, Any]]:
    lowered = {str(key).lower(): value for key, value in overrides.items()}
    applied = []
    for field in fields:
        name = field["name"]
        value = field.get("value")
        if name.lower() in lowered:
            value = lowered[name.lower()]
        applied.append({"name": name, "value": value})
    return applied


def find_implementation(schemas: list[dict[str, Any]], implementation: str) -> dict[str, Any]:
    for schema in schemas:
        if schema.get("implementation") == implementation:
            return schema
    names = ", ".join(schema.get("implementation", "?") for schema in schemas)
    raise SetupError(f"Could not find {implementation} in schema ({names})")


FLARESOLVERR_TAG = "flaresolverr"
BAZARR_PROFILE_NAME = "jellyfin-kit"
# Subtitle sites Bazarr can search without an account. Embedded subtitles are read
# from the video file itself. Others, such as OpenSubtitles.com, need a login and are
# left for the user to add in Bazarr.
BAZARR_FREE_PROVIDERS = ["embeddedsubtitles", "yifysubtitles", "tvsubtitles", "gestdown", "subtitlecat"]
BAZARR_LANGUAGE_PROVIDERS = {
    "ro": ["titrari", "subtitrarinoi", "regielive"],
}


def read_bazarr_api_key(config_yaml: Path) -> str:
    """The apikey under auth: in Bazarr's config.yaml, without a YAML library."""
    if not config_yaml.exists():
        return ""
    try:
        text = config_yaml.read_text(encoding="utf-8")
    except OSError:
        return ""
    section = ""
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            section = line.split(":", 1)[0].strip()
            continue
        if section != "auth":
            continue
        key, _, value = line.strip().partition(":")
        if key == "apikey":
            return value.strip().strip("'\"")
    return ""


def parse_subtitle_languages(value: str) -> list[str]:
    """Two-letter codes from 'ro, en' or 'ro en'. Order is kept, duplicates dropped. English if empty."""
    codes = [part.strip().lower() for part in re.split(r"[,\s]+", value or "") if part.strip()]
    return list(dict.fromkeys(codes)) or ["en"]


def bazarr_profile_items(languages: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "id": index,
            "language": code,
            "audio_exclude": "False",
            "audio_only_include": "False",
            "hi": "False",
            "forced": "False",
        }
        for index, code in enumerate(languages, start=1)
    ]


def merge_bazarr_profile(profiles: list[dict[str, Any]], languages: list[str]) -> tuple[list[dict[str, Any]], int]:
    """Add or update this installer's language profile. Other profiles are kept as they are."""
    merged = [dict(profile) for profile in profiles]
    for profile in merged:
        if profile.get("name") == BAZARR_PROFILE_NAME:
            profile["items"] = bazarr_profile_items(languages)
            return merged, int(profile["profileId"])
    next_id = max((int(profile.get("profileId", 0)) for profile in merged), default=0) + 1
    merged.append(
        {
            "profileId": next_id,
            "name": BAZARR_PROFILE_NAME,
            "cutoff": None,
            "items": bazarr_profile_items(languages),
            "mustContain": [],
            "mustNotContain": [],
            "originalFormat": False,
            "tag": None,
        }
    )
    return merged, next_id


def bazarr_providers(languages: list[str]) -> list[str]:
    providers = list(BAZARR_FREE_PROVIDERS)
    for code in languages:
        providers.extend(BAZARR_LANGUAGE_PROVIDERS.get(code, []))
    return list(dict.fromkeys(providers))


class StackConfigurator:
    def __init__(
        self,
        settings: Settings,
        *,
        urls: Mapping[str, str] | None = None,
        config_dir: Path | None = None,
        restarter: Callable[[str], None] | None = None,
        log=print,
    ) -> None:
        self.settings = settings
        self.log = log
        self.config_dir = config_dir or (ROOT / settings.config_dir).resolve()
        self.restarter = restarter
        host = "127.0.0.1"
        self.urls = dict(
            urls
            or {
                "jellyfin": f"http://{host}:{settings.jellyfin_port}",
                "qbit": f"http://{host}:{settings.qbit_port}",
                "sonarr": f"http://{host}:{settings.sonarr_port}",
                "radarr": f"http://{host}:{settings.radarr_port}",
                "prowlarr": f"http://{host}:{settings.prowlarr_port}",
                "seerr": f"http://{host}:{settings.seerr_port}",
                "bazarr": f"http://{host}:{settings.bazarr_port}",
            }
        )
        if settings.vpn_enabled:
            self.qbit_host = "gluetun"
            self.prowlarr_internal = "http://gluetun:9696"
            self.flaresolverr_internal = "http://127.0.0.1:8191"
        else:
            self.qbit_host = "qbittorrent"
            self.prowlarr_internal = "http://prowlarr:9696"
            self.flaresolverr_internal = "http://flaresolverr:8191"
        self.api_keys: dict[str, str] = {}
        self.profile_ids: dict[str, int] = {}

    def configure(self) -> None:
        self.log("Creating the Jellyfin admin and movie/TV libraries...")
        self.setup_jellyfin()
        self.log("Setting the qBittorrent account, folders, and VPN bind...")
        self.setup_qbittorrent()
        self.log("Configuring Sonarr...")
        self.setup_servarr(
            "sonarr",
            root="/tv",
            category_field="tvCategory",
            category=TV_CATEGORY,
            sync_categories=SONARR_SYNC_CATEGORIES,
        )
        self.log("Configuring Radarr...")
        self.setup_servarr(
            "radarr",
            root="/movies",
            category_field="movieCategory",
            category=MOVIE_CATEGORY,
            sync_categories=RADARR_SYNC_CATEGORIES,
        )
        self.log("Linking Prowlarr to Sonarr and Radarr...")
        self.setup_prowlarr()
        self.log("Linking Bazarr to Sonarr and Radarr for subtitles...")
        self.setup_bazarr()
        self.log("Creating the Seerr request account and service links...")
        self.setup_seerr()

    def setup_jellyfin(self) -> None:
        client = ApiClient(self.urls["jellyfin"])
        wait_until("Jellyfin", lambda: jellyfin_is_ready(self.urls["jellyfin"]))
        _, public = client.request("GET", "/System/Info/Public")
        completed = bool(public.get("StartupWizardCompleted")) if isinstance(public, dict) else False
        auth_header = (
            'MediaBrowser Client="Jellyfin Installer", Device="installer", '
            'DeviceId="jellyfin-one-command", Version="12.0.0"'
        )
        startup_headers = {"Authorization": auth_header, "X-Emby-Authorization": auth_header}
        if not completed:
            client.request(
                "POST",
                "/Startup/Configuration",
                json_body={
                    "ServerName": "Jellyfin",
                    "UICulture": "en-US",
                    "MetadataCountryCode": "US",
                    "PreferredMetadataLanguage": "en",
                },
                headers=startup_headers,
            )
            self._create_jellyfin_admin(client, startup_headers, auth_header)
            self._add_jellyfin_libraries(client, auth_header, token=None)
            client.request(
                "POST",
                "/Startup/RemoteAccess",
                json_body={"EnableRemoteAccess": True},
                headers=startup_headers,
            )
            client.request("POST", "/Startup/Complete", headers=startup_headers)
        token = self._jellyfin_token(client, auth_header)
        self._add_jellyfin_libraries(client, auth_header, token)

    def _create_jellyfin_admin(self, client: ApiClient, startup_headers: dict[str, str], auth_header: str) -> None:
        """Set the admin password.

        Current Jellyfin creates the first user when GET /Startup/User runs.
        POST /Startup/User returns 404 until that user exists, and 403 once a password is set.
        """
        body = {"Name": self.settings.admin_user, "Password": self.settings.admin_password}
        self._read_jellyfin_first_user(client, startup_headers)
        try:
            client.request("POST", "/Startup/User", json_body=body, headers=startup_headers)
            return
        except SetupError as error:
            if "404" not in str(error):
                if "403" in str(error) or "400" in str(error):
                    self._jellyfin_token(client, auth_header)
                    return
                raise
        self._read_jellyfin_first_user(client, startup_headers)
        try:
            client.request("POST", "/Startup/User", json_body=body, headers=startup_headers)
        except SetupError as error:
            if "403" in str(error) or "400" in str(error):
                self._jellyfin_token(client, auth_header)
                return
            raise

    def _read_jellyfin_first_user(self, client: ApiClient, startup_headers: dict[str, str]) -> None:
        try:
            client.request("GET", "/Startup/User", headers=startup_headers)
        except SetupError as error:
            # Older servers create the user on POST and have no GET.
            if "404" not in str(error):
                raise

    def _jellyfin_token(self, client: ApiClient, auth_header: str) -> str:
        _, auth = client.request(
            "POST",
            "/Users/AuthenticateByName",
            json_body={"Username": self.settings.admin_user, "Pw": self.settings.admin_password},
            headers={"Authorization": auth_header, "X-Emby-Authorization": auth_header},
        )
        if not isinstance(auth, dict) or not auth.get("AccessToken"):
            raise SetupError("Jellyfin did not return an access token for the admin account.")
        return str(auth["AccessToken"])

    def _add_jellyfin_libraries(self, client: ApiClient, auth_header: str, token: str | None) -> None:
        headers = {"Authorization": auth_header, "X-Emby-Authorization": auth_header}
        if token:
            headers["Authorization"] = auth_header + f', Token="{token}"'
            headers["X-Emby-Token"] = token
        try:
            _, existing = client.request("GET", "/Library/VirtualFolders", headers=headers)
        except SetupError:
            if token is None:
                return
            raise
        names = set()
        if isinstance(existing, list):
            names = {str(item.get("Name", "")) for item in existing}
        libraries = (
            ("Movies", "movies", "/media/movies"),
            ("TV", "tvshows", "/media/tv"),
        )
        for name, collection, folder in libraries:
            if name in names:
                continue
            query = urllib.parse.urlencode(
                {
                    "name": name,
                    "collectionType": collection,
                    "paths": folder,
                    "refreshLibrary": "true",
                }
            )
            client.request(
                "POST",
                f"/Library/VirtualFolders?{query}",
                json_body={
                    "LibraryOptions": {
                        "Enabled": True,
                        "EnableRealtimeMonitor": True,
                        "EnableChapterImageExtraction": False,
                        "ExtractChapterImagesDuringLibraryScan": False,
                        "EnableInternetProviders": True,
                        "EnableAutomaticSeriesGrouping": False,
                        "PreferredMetadataLanguage": "en",
                        "MetadataCountryCode": "US",
                        "SeasonZeroDisplayName": "Specials",
                        "AutomaticRefreshIntervalDays": 0,
                        "PathInfos": [{"Path": folder}],
                    }
                },
                headers=headers,
            )

    def setup_qbittorrent(self) -> None:
        client = ApiClient(self.urls["qbit"])
        client.headers["Referer"] = self.urls["qbit"] + "/"
        wait_until("qBittorrent", lambda: service_is_up(self.urls["qbit"] + "/api/v2/app/version"))
        if not self._qbit_login(client, self.settings.admin_password):
            conf_path = self.config_dir / "qbittorrent" / "qBittorrent" / "qBittorrent.conf"
            if conf_path.exists():
                refresh_qbittorrent_account(conf_path, self.settings.admin_user, self.settings.admin_password)
            if self.restarter:
                self.log("qBittorrent still has the previous password. Restarting it with the current one...")
                self.restarter("qbittorrent")
                wait_until("qBittorrent", lambda: service_is_up(self.urls["qbit"] + "/api/v2/app/version"))
        if not self._qbit_login(client, self.settings.admin_password):
            temporary = self._temporary_qbit_password()
            if not temporary or not self._qbit_login(client, temporary):
                raise SetupError(
                    "Could not sign in to qBittorrent with the admin password or the temporary password.\n\n"
                    "Rerun ./install.sh and choose a new password when asked."
                )
        preferences = {
            "save_path": "/downloads/completed",
            "temp_path_enabled": True,
            "temp_path": "/downloads/incomplete",
            "web_ui_address": "0.0.0.0",
            "web_ui_username": self.settings.admin_user,
            "web_ui_password": self.settings.admin_password,
            "web_ui_host_header_validation_enabled": False,
            "web_ui_domain_list": "*",
            "web_ui_csrf_protection_enabled": False,
            "web_ui_secure_cookie_enabled": False,
            "web_ui_upnp_enabled": False,
        }
        if self.settings.vpn_enabled:
            preferences["current_network_interface"] = "tun0"
            preferences["current_interface_name"] = "tun0"
        try:
            client.request(
                "POST",
                "/api/v2/app/setPreferences",
                form={"json": json.dumps(preferences)},
                expected=(200,),
            )
        except SetupError as error:
            if "at least 6 characters" in str(error).lower():
                raise SetupError(
                    "qBittorrent refused the admin password because it is shorter than 6 characters.\n\n"
                    "Rerun ./install.sh. It will ask for a new password before continuing."
                ) from error
            raise
        for category in (TV_CATEGORY, MOVIE_CATEGORY):
            try:
                client.request(
                    "POST",
                    "/api/v2/torrents/createCategory",
                    form={"category": category},
                    expected=(200, 409),
                )
            except SetupError as error:
                if "409" not in str(error):
                    raise

    def _qbit_login(self, client: ApiClient, password: str) -> bool:
        try:
            status, body = client.request(
                "POST",
                "/api/v2/auth/login",
                form={"username": self.settings.admin_user, "password": password},
                expected=(200, 204),
            )
        except SetupError:
            return False
        # qBittorrent 5.2 answers a good login with 204 and an empty body.
        # Older releases answer 200 and the text "Ok."
        if status == 204:
            return True
        return isinstance(body, str) and body.strip().startswith("Ok")

    def _temporary_qbit_password(self) -> str:
        if shutil.which("docker") is None:
            return ""
        try:
            result = subprocess.run(
                ["docker", "logs", "qbittorrent"],
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError:
            return ""
        text = result.stdout + result.stderr
        patterns = (
            r"temporary password is provided for this session:\s*(\S+)",
            r"The WebUI administrator password is:\s*(\S+)",
            r"temporary password[^:\n]*:\s*(\S+)",
        )
        for pattern in patterns:
            match = re.search(pattern, text, flags=re.IGNORECASE)
            if match:
                return match.group(1).strip().strip(".")
        return ""

    def setup_servarr(
        self,
        name: str,
        *,
        root: str,
        category_field: str,
        category: str,
        sync_categories: list[int],
    ) -> None:
        client = self._servarr_client(name)
        self._set_servarr_account(client)
        self._ensure_root(client, root)
        self._enable_rename(client, name)
        self._cap_quality(client, name)
        self._ensure_download_client(client, category_field, category)
        self.api_keys[name] = read_api_key(self.config_dir / name / "config.xml") or client.headers.get(
            "X-Api-Key", ""
        )
        # Stash sync categories for Prowlarr; the schema default is used when present.
        setattr(self, f"_{name}_categories", sync_categories)

    def _servarr_client(self, name: str) -> ApiClient:
        config_xml = self.config_dir / name / "config.xml"
        api_version = "v3" if name in {"sonarr", "radarr"} else "v1"

        def ready() -> bool:
            return bool(read_api_key(config_xml)) and service_is_up(self.urls[name] + "/ping")

        wait_until(name, ready)
        client = ApiClient(self.urls[name])
        client.headers["X-Api-Key"] = read_api_key(config_xml)
        try:
            client.request("GET", f"/api/{api_version}/config/host")
            return client
        except SetupError as error:
            if "401" not in str(error) and "403" not in str(error):
                raise
        self.log(f"{name} rejected the API key until local auth was relaxed. Restarting it...")
        patch_servarr_auth(config_xml)
        try:
            os.chown(config_xml, int(self.settings.puid), int(self.settings.pgid))
        except (OSError, ValueError):
            pass
        if self.restarter:
            self.restarter(name)
        time.sleep(2)
        wait_until(name, ready)

        def authed() -> bool:
            try:
                client.headers["X-Api-Key"] = read_api_key(config_xml)
                client.request("GET", f"/api/{api_version}/config/host")
                return True
            except SetupError:
                return False

        wait_until(f"{name} API", authed)
        return client

    def _set_servarr_account(self, client: ApiClient) -> None:
        version = self._api_version(client)
        _, host = client.request("GET", f"/api/{version}/config/host")
        if not isinstance(host, dict):
            raise SetupError("Host config was not JSON.")
        host["username"] = self.settings.admin_user
        host["password"] = self.settings.admin_password
        host["passwordConfirmation"] = self.settings.admin_password
        host["authenticationMethod"] = "forms"
        host["authenticationRequired"] = "enabled"
        try:
            client.request("PUT", f"/api/{version}/config/host", json_body=host)
        except SetupError:
            host["authenticationMethod"] = "Forms"
            host["authenticationRequired"] = "Enabled"
            client.request("PUT", f"/api/{version}/config/host", json_body=host)

    def _api_version(self, client: ApiClient) -> str:
        if client.base_url == self.urls["prowlarr"]:
            return "v1"
        return "v3"

    def _ensure_root(self, client: ApiClient, path: str) -> None:
        version = self._api_version(client)
        _, folders = client.request("GET", f"/api/{version}/rootfolder")
        existing = {item.get("path") for item in folders} if isinstance(folders, list) else set()
        if path not in existing and path + "/" not in existing:
            client.request("POST", f"/api/{version}/rootfolder", json_body={"path": path}, expected=(200, 201))

    def _enable_rename(self, client: ApiClient, name: str) -> None:
        version = self._api_version(client)
        _, naming = client.request("GET", f"/api/{version}/config/naming")
        if not isinstance(naming, dict):
            return
        if name == "sonarr":
            naming["renameEpisodes"] = True
            naming["replaceIllegalCharacters"] = True
        elif name == "radarr":
            naming["renameMovies"] = True
            naming["replaceIllegalCharacters"] = True
        client.request("PUT", f"/api/{version}/config/naming", json_body=naming)
        _, media = client.request("GET", f"/api/{version}/config/mediamanagement")
        if isinstance(media, dict):
            media["copyUsingHardlinks"] = True
            client.request("PUT", f"/api/{version}/config/mediamanagement", json_body=media)

    def _cap_quality(self, client: ApiClient, name: str) -> None:
        version = self._api_version(client)
        _, profiles = client.request("GET", f"/api/{version}/qualityprofile")
        if not isinstance(profiles, list) or not profiles:
            raise SetupError(f"{name} did not return quality profiles.")
        profile = next((item for item in profiles if item.get("name") == "Any"), profiles[0])
        cap_profile(profile, max_resolution(self.settings))
        client.request("PUT", f"/api/{version}/qualityprofile/{profile['id']}", json_body=profile)
        self.profile_ids[name] = int(profile["id"])

    def _ensure_download_client(self, client: ApiClient, category_field: str, category: str) -> None:
        version = self._api_version(client)
        _, schemas = client.request("GET", f"/api/{version}/downloadclient/schema")
        schema = find_implementation(schemas, "QBittorrent")
        _, current = client.request("GET", f"/api/{version}/downloadclient")
        fields = apply_field_values(
            schema.get("fields") or [],
            {
                "host": self.qbit_host,
                "port": 8080,
                "useSsl": False,
                "username": self.settings.admin_user,
                "password": self.settings.admin_password,
                category_field: category,
            },
        )
        payload = {
            "enable": True,
            "protocol": "torrent",
            "priority": 1,
            "removeCompletedDownloads": True,
            "removeFailedDownloads": True,
            "name": "qBittorrent",
            "fields": fields,
            "implementation": schema.get("implementation", "QBittorrent"),
            "implementationName": schema.get("implementationName", "qBittorrent"),
            "configContract": schema.get("configContract", "QBittorrentSettings"),
            "infoLink": schema.get("infoLink", ""),
            "tags": [],
        }
        existing = next((item for item in current if item.get("name") == "qBittorrent"), None) if isinstance(current, list) else None
        if existing is None:
            try:
                client.request("POST", f"/api/{version}/downloadclient/test", json_body=payload, expected=(200, 201))
            except (SetupError, TimeoutError, OSError) as error:
                self.log(f"Warning: qBittorrent test from this app failed ({error}). Saving the client anyway.")
        if existing:
            payload["id"] = existing["id"]
            client.request("PUT", f"/api/{version}/downloadclient/{existing['id']}", json_body=payload)
        else:
            client.request("POST", f"/api/{version}/downloadclient", json_body=payload, expected=(200, 201))

    def setup_prowlarr(self) -> None:
        client = self._servarr_client("prowlarr")
        self._set_servarr_account(client)
        self.api_keys["prowlarr"] = read_api_key(self.config_dir / "prowlarr" / "config.xml")
        self._ensure_application(
            client,
            implementation="Sonarr",
            name="Sonarr",
            values={
                "prowlarrUrl": self.prowlarr_internal,
                "baseUrl": "http://sonarr:8989",
                "apiKey": self.api_keys["sonarr"],
                "syncCategories": SONARR_SYNC_CATEGORIES,
            },
        )
        self._ensure_application(
            client,
            implementation="Radarr",
            name="Radarr",
            values={
                "prowlarrUrl": self.prowlarr_internal,
                "baseUrl": "http://radarr:7878",
                "apiKey": self.api_keys["radarr"],
                "syncCategories": RADARR_SYNC_CATEGORIES,
            },
        )
        self._ensure_flaresolverr(client)

    def _ensure_application(self, client: ApiClient, *, implementation: str, name: str, values: Mapping[str, Any]) -> None:
        _, schemas = client.request("GET", "/api/v1/applications/schema")
        schema = find_implementation(schemas, implementation)
        fields = apply_field_values(schema.get("fields") or [], values)
        payload = {
            "syncLevel": "fullSync",
            "name": name,
            "fields": fields,
            "implementation": schema.get("implementation", implementation),
            "implementationName": schema.get("implementationName", implementation),
            "configContract": schema.get("configContract", f"{implementation}Settings"),
            "tags": [],
        }
        _, current = client.request("GET", "/api/v1/applications")
        existing = next((item for item in current if item.get("name") == name), None) if isinstance(current, list) else None
        if existing is None:
            try:
                client.request("POST", "/api/v1/applications/test", json_body=payload, expected=(200, 201))
            except SetupError as error:
                self.log(f"Warning: Prowlarr could not test {name} yet ({error}). Saving the link anyway.")
        if existing:
            payload["id"] = existing["id"]
            client.request("PUT", f"/api/v1/applications/{existing['id']}", json_body=payload)
        else:
            client.request("POST", "/api/v1/applications", json_body=payload, expected=(200, 201))

    def _ensure_flaresolverr(self, client: ApiClient) -> None:
        try:
            _, schemas = client.request("GET", "/api/v1/indexerProxy/schema")
        except SetupError as error:
            self.log(f"Warning: skipped FlareSolverr proxy ({error}).")
            return
        try:
            schema = find_implementation(schemas, "FlareSolverr")
        except SetupError:
            self.log("Warning: this Prowlarr build has no FlareSolverr proxy schema.")
            return
        fields = apply_field_values(schema.get("fields") or [], {"host": self.flaresolverr_internal})
        # Prowlarr only sends an indexer through a proxy that shares one of its tags.
        # An untagged proxy is never used, so the proxy gets this tag, and an
        # indexer behind Cloudflare's browser check gets the same tag.
        tag_id = self._ensure_prowlarr_tag(client, FLARESOLVERR_TAG)
        payload = {
            "name": "FlareSolverr",
            "fields": fields,
            "implementation": "FlareSolverr",
            "configContract": schema.get("configContract", "FlareSolverrSettings"),
            "tags": [tag_id],
        }
        _, current = client.request("GET", "/api/v1/indexerProxy")
        existing = next((item for item in current if item.get("name") == "FlareSolverr"), None) if isinstance(current, list) else None
        if existing:
            payload["id"] = existing["id"]
            client.request("PUT", f"/api/v1/indexerProxy/{existing['id']}", json_body=payload)
        else:
            client.request("POST", "/api/v1/indexerProxy", json_body=payload, expected=(200, 201))

    def _ensure_prowlarr_tag(self, client: ApiClient, label: str) -> int:
        _, tags = client.request("GET", "/api/v1/tag")
        for tag in tags if isinstance(tags, list) else []:
            if str(tag.get("label", "")).lower() == label:
                return int(tag["id"])
        _, created = client.request("POST", "/api/v1/tag", json_body={"label": label}, expected=(200, 201))
        return int(created["id"])

    def setup_bazarr(self) -> None:
        """Sign Bazarr in with the admin login, link Sonarr and Radarr, and set subtitle languages."""
        config_yaml = self.config_dir / "bazarr" / "config" / "config.yaml"
        url = self.urls["bazarr"]
        wait_until(
            "Bazarr",
            lambda: bool(read_bazarr_api_key(config_yaml)) and service_is_up(url + "/api/system/ping"),
        )
        client = ApiClient(url)
        client.headers["X-API-KEY"] = read_bazarr_api_key(config_yaml)
        languages = parse_subtitle_languages(self.settings.subtitle_languages)

        _, known = client.request("GET", "/api/system/languages")
        known_codes = {str(item.get("code2")) for item in known} if isinstance(known, list) else set()
        unknown = [code for code in languages if known_codes and code not in known_codes]
        if unknown:
            raise SetupError(
                f"Bazarr does not know the subtitle language code {', '.join(unknown)}.\n\n"
                "Use two-letter codes, such as SUBTITLE_LANGUAGES=ro,en in .env, then rerun ./install.sh."
            )
        enabled = [str(item["code2"]) for item in known if isinstance(known, list) and item.get("enabled")]
        _, profiles = client.request("GET", "/api/system/languages/profiles")
        profiles = profiles if isinstance(profiles, list) else []
        profiles, profile_id = merge_bazarr_profile(profiles, languages)
        # Keep providers the user turned on, such as an OpenSubtitles.com account.
        _, current = client.request("GET", "/api/system/settings")
        general = current.get("general", {}) if isinstance(current, dict) else {}
        chosen = general.get("enabled_providers") or []
        providers = list(dict.fromkeys([*bazarr_providers(languages), *[str(p) for p in chosen]]))

        form: dict[str, Any] = {
            "settings-general-use_sonarr": "true",
            "settings-general-use_radarr": "true",
            "settings-sonarr-ip": "sonarr",
            "settings-sonarr-port": "8989",
            "settings-sonarr-base_url": "/",
            "settings-sonarr-ssl": "false",
            "settings-sonarr-apikey": self.api_keys.get("sonarr", ""),
            "settings-radarr-ip": "radarr",
            "settings-radarr-port": "7878",
            "settings-radarr-base_url": "/",
            "settings-radarr-ssl": "false",
            "settings-radarr-apikey": self.api_keys.get("radarr", ""),
            "settings-general-serie_default_enabled": "true",
            "settings-general-serie_default_profile": str(profile_id),
            "settings-general-movie_default_enabled": "true",
            "settings-general-movie_default_profile": str(profile_id),
            "settings-general-enabled_providers": providers,
            "settings-auth-type": "form",
            "settings-auth-username": self.settings.admin_user,
            "settings-auth-password": self.settings.admin_password,
            "languages-enabled": sorted(set(enabled) | set(languages)),
            "languages-profiles": json.dumps(profiles),
        }
        client.request("POST", "/api/system/settings", form=form)
        self.api_keys["bazarr"] = client.headers["X-API-KEY"]

    def setup_seerr(self) -> None:
        client = ApiClient(self.urls["seerr"])
        wait_until("Seerr", lambda: service_is_up(self.urls["seerr"] + "/api/v1/settings/public"))
        _, public = client.request("GET", "/api/v1/settings/public")
        initialized = bool(public.get("initialized")) if isinstance(public, dict) else False
        self._login_seerr(client, with_server=not initialized)
        if not initialized:
            self._remember_seerr_external_url(client)
            self._enable_seerr_libraries(client)
        self._add_seerr_service(client, "sonarr", internal_port=8989, directory="/tv")
        self._add_seerr_service(client, "radarr", internal_port=7878, directory="/movies")
        if not initialized:
            self._set_seerr_main(client)
            client.request("POST", "/api/v1/settings/initialize", json_body={})

    def publish_remote_urls(self) -> None:
        """Point Seerr at the public Jellyfin and request addresses once remote access exists."""
        if not (self.settings.public_jellyfin_url or self.settings.public_seerr_url):
            return
        client = ApiClient(self.urls["seerr"])
        self._login_seerr(client, with_server=False)
        self._remember_seerr_external_url(client)
        self._set_seerr_main(client)

    def _login_seerr(self, client: ApiClient, *, with_server: bool) -> None:
        body: dict[str, Any] = {
            "username": self.settings.admin_user,
            "password": self.settings.admin_password,
            "email": f"{self.settings.admin_user}@jellyfin.local",
            "serverType": 2,
        }
        if with_server:
            body.update({"hostname": "jellyfin", "port": 8096, "useSsl": False, "urlBase": ""})
        try:
            client.request("POST", "/api/v1/auth/jellyfin", json_body=body)
        except SetupError as error:
            if not with_server or "hostname" not in str(error).lower():
                raise
            body.pop("hostname", None)
            body.pop("port", None)
            body.pop("useSsl", None)
            client.request("POST", "/api/v1/auth/jellyfin", json_body=body)

    def _remember_seerr_external_url(self, client: ApiClient) -> None:
        try:
            client.request(
                "POST",
                "/api/v1/settings/jellyfin",
                json_body={
                    "externalHostname": self.settings.public_jellyfin_url
                    or f"http://127.0.0.1:{self.settings.jellyfin_port}"
                },
            )
        except SetupError as error:
            self.log(f"Warning: left Seerr's public Jellyfin URL unset ({error}).")

    def _enable_seerr_libraries(self, client: ApiClient) -> None:
        try:
            client.request("POST", "/api/v1/settings/jellyfin/library/sync", json_body={})
            _, libraries = client.request("GET", "/api/v1/settings/jellyfin/library")
        except SetupError as error:
            self.log(f"Warning: Seerr could not list Jellyfin libraries yet ({error}).")
            return
        if not isinstance(libraries, list):
            return
        for library in libraries:
            library_id = library.get("id")
            if not library_id or library.get("enabled"):
                continue
            try:
                client.request(
                    "PUT",
                    f"/api/v1/settings/jellyfin/library/{urllib.parse.quote(str(library_id))}",
                    json_body={"enabled": True},
                )
            except SetupError as error:
                self.log(f"Warning: Seerr left library {library.get('name', library_id)} disabled ({error}).")

    def _add_seerr_service(self, client: ApiClient, name: str, internal_port: int, directory: str) -> None:
        _, current = client.request("GET", f"/api/v1/settings/{name}")
        if isinstance(current, list) and current:
            return
        profile_id = self.profile_ids.get(name, 1)
        external_port = self.settings.sonarr_port if name == "sonarr" else self.settings.radarr_port
        payload: dict[str, Any] = {
            "name": name.capitalize(),
            "hostname": name,
            "port": internal_port,
            "apiKey": self.api_keys.get(name, ""),
            "useSsl": False,
            "baseUrl": "",
            "activeProfileId": profile_id,
            "activeProfileName": "Any",
            "activeDirectory": directory,
            "is4k": False,
            "isDefault": True,
            "externalUrl": f"http://127.0.0.1:{external_port}",
            "syncEnabled": True,
            "preventSearch": False,
        }
        if name == "sonarr":
            payload["enableSeasonFolders"] = True
        else:
            payload["minimumAvailability"] = "released"
        try:
            client.request("POST", f"/api/v1/settings/{name}/test", json_body=payload, expected=(200, 201))
        except SetupError as error:
            self.log(f"Warning: Seerr could not test {name} ({error}). Saving the connection anyway.")
        client.request("POST", f"/api/v1/settings/{name}", json_body=payload, expected=(200, 201))

    def _set_seerr_main(self, client: ApiClient) -> None:
        try:
            _, main = client.request("GET", "/api/v1/settings/main")
        except SetupError:
            return
        if not isinstance(main, dict):
            return
        main.pop("apiKey", None)
        main["applicationTitle"] = "Requests"
        main["applicationUrl"] = (
            self.settings.public_seerr_url or f"http://127.0.0.1:{self.settings.seerr_port}"
        )
        main["mediaServerType"] = 2
        client.request("POST", "/api/v1/settings/main", json_body=main)


TUNNEL_NAME = "jellyfin"
REMOTE_MODES = {"local", "cloudflare", "forward"}


def normalize_remote_mode(value: str) -> str | None:
    aliases = {
        "tunnel": "cloudflare",
        "cloudflare": "cloudflare",
        "cf": "cloudflare",
        "port": "forward",
        "forward": "forward",
        "port-forward": "forward",
        "portforward": "forward",
        "upnp": "forward",
        "tailscale": "tailscale",
        "tailnet": "tailscale",
        "lan": "lan",
        "home": "lan",
        "wifi": "lan",
        "wi-fi": "lan",
        "local": "local",
        "none": "local",
        "off": "local",
    }
    return aliases.get(value.strip().lower())


def normalize_hostname(value: str) -> str:
    host = value.strip().lower()
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0].split(":", 1)[0].rstrip(".")
    if not re.fullmatch(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+", host):
        raise SetupError(
            f"The hostname {value.strip()!r} needs to look like watch.example.com.\n\n"
            "Rerun with CLOUDFLARE_HOSTNAME='watch.example.com'."
        )
    return host


def install_command(settings: Settings, remote: str) -> str:
    parts = ["./install.sh --yes"]
    if not settings.vpn_enabled:
        parts.append("--no-vpn")
    if remote != "local":
        parts.append(f"--remote {remote}")
    return " ".join(parts)


def cloudflare_setup_help(settings: Settings) -> str:
    rerun = install_command(settings, "cloudflare")
    forward = install_command(settings, "forward")
    return (
        "Cloudflare Tunnel still needs a domain that is already on Cloudflare, and an API token.\n\n"
        "1. Open https://dash.cloudflare.com and confirm the domain is listed as Active.\n"
        "2. Open https://dash.cloudflare.com/profile/api-tokens\n"
        "3. Choose Create Token, then Create Custom Token. Add:\n"
        "     Account    Cloudflare Tunnel    Edit\n"
        "     Zone       DNS                  Edit\n"
        "     Zone       Zone                 Read\n"
        "   Include your account, and include the zone for that domain.\n"
        "4. Copy the token and rerun:\n\n"
        f"     CLOUDFLARE_API_TOKEN='paste-token' CLOUDFLARE_HOSTNAME='watch.example.com' {rerun}\n\n"
        "Requests use requests.<your domain>. Set CLOUDFLARE_SEERR_HOSTNAME if you want a different name,\n"
        "or CLOUDFLARE_SEERR_HOSTNAME=off to keep requests on this computer.\n\n"
        "If you do not have a domain on Cloudflare, open the ports on your router instead:\n\n"
        f"     {forward}\n\n"
        "No domain, and the router cannot forward a port either? Use Tailscale:\n\n"
        f"     {install_command(settings, 'tailscale')}\n\n"
        "When Cloudflare rejects the token, the message names the missing permission. Add it on the\n"
        "token page and rerun the same command."
    )


def cloudflare_error_message(status: int, payload: Any, action: str) -> str:
    bits: list[str] = []
    if isinstance(payload, dict):
        for item in payload.get("errors") or []:
            if isinstance(item, dict) and item.get("message"):
                bits.append(str(item["message"]))
    detail = "; ".join(bits) or "Cloudflare returned an error"
    extra = ""
    lowered = detail.lower()
    if status in {401, 403} or "authentication" in lowered or "permission" in lowered or "unauthorized" in lowered:
        extra = (
            "\n\nThe token cannot do that yet. Open https://dash.cloudflare.com/profile/api-tokens, "
            "edit the token, and allow Account / Cloudflare Tunnel / Edit, Zone / DNS / Edit, "
            "and Zone / Zone / Read. Include the account and the domain's zone. Then rerun the same command."
        )
    elif status == 404 or ("account" in lowered and "not found" in lowered):
        extra = (
            "\n\nCheck CLOUDFLARE_ACCOUNT_ID. It is the short id in the dashboard URL, "
            "right after https://dash.cloudflare.com/"
        )
    return f"Cloudflare could not {action}: {detail}{extra}"


def zone_missing_message(hostname: str) -> str:
    return (
        f"Cloudflare has no zone that matches {hostname}.\n\n"
        "Add that domain and wait until the dashboard shows it as Active:\n"
        "  https://dash.cloudflare.com/?to=/:account/domains\n\n"
        "Use the nameservers Cloudflare shows on that page.\n"
        "Then rerun the same command. A token already saved in .env can stay there."
    )


def cloudflare_call(token: str, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    url = "https://api.cloudflare.com/client/v4" + path
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Content-Type", "application/json")
    request.add_header("Accept", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read().decode("utf-8", errors="replace")
            status = response.status
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", errors="replace")
        status = error.code
    except urllib.error.URLError as error:
        raise SetupError(
            "Could not reach Cloudflare's API.\n\n"
            "Check that this computer can open https://api.cloudflare.com, then rerun the same command.\n"
            f"Detail: {error.reason}"
        ) from error
    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        payload = {"success": False, "errors": [{"message": raw[:500] or "empty response"}]}
    if status >= 400 or not payload.get("success", False):
        action = f"{method} {path.split('?', 1)[0]}"
        raise SetupError(cloudflare_error_message(status, payload, action))
    return payload.get("result")


def find_cloudflare_account(settings: Settings, call: Callable[..., Any]) -> str:
    if settings.cloudflare_account_id.strip():
        return settings.cloudflare_account_id.strip()
    result = call("GET", "/accounts?per_page=50")
    accounts = result if isinstance(result, list) else []
    if len(accounts) == 1 and accounts[0].get("id"):
        return str(accounts[0]["id"])
    if not accounts:
        raise SetupError(
            "Cloudflare returned no account for this token.\n\n"
            "Create the token again and include your account under Account Resources.\n"
            "https://dash.cloudflare.com/profile/api-tokens"
        )
    listed = ", ".join(
        f"{item.get('name', 'account')} ({item.get('id', '')})" for item in accounts if item.get("id")
    )
    raise SetupError(
        f"This token can see more than one Cloudflare account: {listed}\n\n"
        "Rerun with CLOUDFLARE_ACCOUNT_ID set to the id you want.\n"
        "That id is also the first piece of the dashboard URL, after https://dash.cloudflare.com/"
    )


def find_cloudflare_zone(call: Callable[..., Any], hostname: str) -> dict[str, Any]:
    labels = hostname.split(".")
    suffixes = [".".join(labels[index:]) for index in range(0, max(len(labels) - 1, 1))]
    for name in suffixes:
        result = call("GET", "/zones?" + urllib.parse.urlencode({"name": name, "per_page": "5"}))
        zones = result if isinstance(result, list) else []
        if zones:
            return zones[0]
    raise SetupError(zone_missing_message(hostname))


def seerr_public_hostname(settings: Settings, zone_name: str) -> str | None:
    raw = settings.cloudflare_seerr_hostname.strip().lower()
    if raw in {"off", "none", "-"}:
        return None
    if raw:
        return normalize_hostname(raw)
    candidate = "requests." + zone_name
    if candidate == settings.cloudflare_hostname:
        return None
    return candidate


def find_named_tunnel(call: Callable[..., Any], account_id: str, settings: Settings) -> str | None:
    query = urllib.parse.urlencode({"is_deleted": "false", "per_page": "50", "name": TUNNEL_NAME})
    result = call("GET", f"/accounts/{account_id}/cfd_tunnel?{query}")
    tunnels = result if isinstance(result, list) else []
    wanted = settings.cloudflare_tunnel_id.strip()
    if wanted:
        for item in tunnels:
            if item.get("id") == wanted and not item.get("deleted_at"):
                return wanted
    for item in tunnels:
        if item.get("name") == TUNNEL_NAME and item.get("id") and not item.get("deleted_at"):
            return str(item["id"])
    return None


def tunnel_token_from_result(result: Any) -> str:
    if isinstance(result, str):
        return result.strip()
    if isinstance(result, dict) and isinstance(result.get("token"), str):
        return str(result["token"]).strip()
    return ""


def upsert_tunnel_dns(call: Callable[..., Any], zone_id: str, hostname: str, tunnel_id: str) -> None:
    target = f"{tunnel_id}.cfargotunnel.com"
    query = urllib.parse.urlencode({"name": hostname, "per_page": "5"})
    existing = call("GET", f"/zones/{zone_id}/dns_records?{query}")
    records = existing if isinstance(existing, list) else []
    body = {"type": "CNAME", "name": hostname, "content": target, "proxied": True, "ttl": 1}
    if not records:
        call("POST", f"/zones/{zone_id}/dns_records", body)
        return
    record = records[0]
    if record.get("type") != "CNAME":
        raise SetupError(
            f"DNS for {hostname} is already a {record.get('type', 'record')}, so the tunnel was left alone.\n\n"
            "In the Cloudflare dashboard, open DNS for that domain and delete or rename that record.\n"
            f"Then rerun the same command. The tunnel will add a CNAME to {target}."
        )
    if record.get("content") == target and record.get("proxied") is True:
        return
    record_id = record.get("id")
    if not record_id:
        raise SetupError(
            f"Cloudflare already has a DNS record for {hostname}, and it did not include an id to update.\n\n"
            "Delete that record in the dashboard DNS page, then rerun the same command."
        )
    call("PUT", f"/zones/{zone_id}/dns_records/{record_id}", body)


def provision_cloudflare(settings: Settings, call: Callable[..., Any] | None = None) -> str:
    """Create or reuse a tunnel, attach Jellyfin and Requests, and store the connector token."""
    api = call or (lambda method, path, body=None: cloudflare_call(settings.cloudflare_api_token, method, path, body))
    account_id = find_cloudflare_account(settings, api)
    settings.cloudflare_account_id = account_id
    zone = find_cloudflare_zone(api, settings.cloudflare_hostname)
    zone_id = str(zone.get("id", ""))
    zone_name = str(zone.get("name", ""))
    if not zone_id or not zone_name:
        raise SetupError(zone_missing_message(settings.cloudflare_hostname))
    seerr_host = seerr_public_hostname(settings, zone_name)
    tunnel_id = find_named_tunnel(api, account_id, settings)
    if tunnel_id is None:
        created = api(
            "POST",
            f"/accounts/{account_id}/cfd_tunnel",
            {"name": TUNNEL_NAME, "config_src": "cloudflare"},
        )
        if not isinstance(created, dict) or not created.get("id"):
            raise SetupError(
                "Cloudflare did not return a tunnel id.\n\n"
                "Rerun the same command. If it happens again, create the token once more with "
                "Cloudflare Tunnel Edit and try that token."
            )
        tunnel_id = str(created["id"])
        created_token = tunnel_token_from_result(created.get("token"))
        if created_token:
            settings.cloudflare_tunnel_token = created_token
    settings.cloudflare_tunnel_id = tunnel_id
    if not settings.cloudflare_tunnel_token:
        settings.cloudflare_tunnel_token = tunnel_token_from_result(
            api("GET", f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/token")
        )
    if not settings.cloudflare_tunnel_token:
        raise SetupError(
            "Cloudflare created the tunnel and did not return a connector token.\n\n"
            f"Open https://one.dash.cloudflare.com/ and copy the token for the tunnel named {TUNNEL_NAME}.\n"
            "Then rerun with CLOUDFLARE_TUNNEL_TOKEN='paste-token'."
        )
    ingress: list[dict[str, str]] = [
        {"hostname": settings.cloudflare_hostname, "service": "http://jellyfin:8096"},
    ]
    if seerr_host:
        ingress.append({"hostname": seerr_host, "service": "http://seerr:5055"})
    ingress.append({"service": "http_status:404"})
    api(
        "PUT",
        f"/accounts/{account_id}/cfd_tunnel/{tunnel_id}/configurations",
        {"config": {"ingress": ingress}},
    )
    upsert_tunnel_dns(api, zone_id, settings.cloudflare_hostname, tunnel_id)
    if seerr_host:
        upsert_tunnel_dns(api, zone_id, seerr_host, tunnel_id)
        settings.cloudflare_seerr_hostname = seerr_host
        settings.public_seerr_url = f"https://{seerr_host}"
    else:
        settings.cloudflare_seerr_hostname = "off"
        settings.public_seerr_url = ""
    settings.public_jellyfin_url = f"https://{settings.cloudflare_hostname}"
    requests = f" Requests: {settings.public_seerr_url}." if settings.public_seerr_url else ""
    return (
        "Cloudflare Tunnel is attached."
        f"{requests}\n"
        "The service addresses inside the tunnel are http://jellyfin:8096 and http://seerr:5055.\n"
        "Long videos can fail on a free Cloudflare plan. If playback stops, rerun with --remote forward."
    )


def tunnel_token_note(settings: Settings) -> str:
    jellyfin_host = settings.cloudflare_hostname or "watch.example.com"
    seerr_raw = settings.cloudflare_seerr_hostname.strip().lower()
    if settings.cloudflare_hostname:
        settings.public_jellyfin_url = f"https://{settings.cloudflare_hostname}"
    lines = [
        f"  {jellyfin_host}    http://jellyfin:8096",
    ]
    if seerr_raw not in {"off", "none", "-"}:
        seerr_host = seerr_raw or "requests.example.com"
        lines.append(f"  {seerr_host}    http://seerr:5055")
        if seerr_raw:
            settings.public_seerr_url = f"https://{seerr_host}"
    rerun = install_command(settings, "cloudflare")
    listed = "\n".join(lines)
    return (
        "A tunnel token is saved, so the connector can start. Hostnames still have to be attached in Cloudflare\n"
        "unless an API token is set. In the tunnel, add these public hostnames:\n\n"
        f"{listed}\n\n"
        "Those service addresses are the Docker names on the stack network.\n"
        "To have this command attach the hostnames for you, create an API token and rerun:\n\n"
        f"  CLOUDFLARE_API_TOKEN='paste-token' CLOUDFLARE_HOSTNAME='{jellyfin_host}' {rerun}"
    )


TUNNEL_ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def cloudflared_cert() -> Path | None:
    """Certificate from `cloudflared login`. Empty when this computer has not logged in."""
    chosen = os.environ.get("CLOUDFLARED_CERT", "").strip()
    path = Path(chosen) if chosen else Path.home() / ".cloudflared" / "cert.pem"
    return path if path.is_file() else None


def cloudflared_hostnames(text: str) -> list[str]:
    found: list[str] = []
    for line in text.splitlines():
        stripped = line.strip().lstrip("-").strip()
        if stripped.startswith("#") or ":" not in stripped:
            continue
        key, value = stripped.split(":", 1)
        if key.strip() == "hostname" and value.strip():
            found.append(value.strip())
    return found


def zone_from_hostnames(hostnames: Iterable[str]) -> str:
    """Parent domain shared by existing tunnel hostnames, such as ha.example.com -> example.com."""
    counts: dict[str, int] = {}
    for host in hostnames:
        labels = [part for part in host.strip(".").lower().split(".") if part]
        if len(labels) < 3:
            continue
        zone = ".".join(labels[-2:])
        counts[zone] = counts.get(zone, 0) + 1
    if not counts:
        return ""
    return max(counts, key=lambda zone: (counts[zone], len(zone)))


def parse_tunnel_table(text: str) -> list[tuple[str, str]]:
    """Rows of (id, name) from `cloudflared tunnel list`."""
    rows: list[tuple[str, str]] = []
    for line in text.splitlines():
        match = TUNNEL_ID_RE.search(line)
        if not match:
            continue
        rest = line[match.end():].split()
        if rest:
            rows.append((match.group(0), rest[0]))
    return rows


def parse_created_tunnel(text: str) -> str:
    match = re.search(r"with id\s+(" + TUNNEL_ID_RE.pattern + r")", text, flags=re.IGNORECASE)
    return match.group(1) if match else ""


def existing_cloudflared_hostnames() -> list[str]:
    found: list[str] = []
    for path in (Path.home() / ".cloudflared" / "config.yml",):
        if path.is_file():
            found.extend(cloudflared_hostnames(path.read_text(encoding="utf-8", errors="replace")))
    return found


def _name_list(names: list[str]) -> str:
    if len(names) <= 1:
        return names[0] if names else ""
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def local_cloudflare_config(tunnel_id: str, jellyfin_host: str, seerr_host: str | None) -> str:
    lines = [
        f"tunnel: {tunnel_id}",
        "credentials-file: /etc/cloudflared/credentials.json",
        "",
        "ingress:",
        f"  - hostname: {jellyfin_host}",
        "    service: http://jellyfin:8096",
    ]
    if seerr_host:
        lines.extend(
            [
                f"  - hostname: {seerr_host}",
                "    service: http://seerr:5055",
            ]
        )
    lines.extend(["  - service: http_status:404", ""])
    return "\n".join(lines)


def run_cloudflared(args: list[str]) -> subprocess.CompletedProcess[str]:
    if shutil.which("cloudflared") is None:
        raise SetupError(
            "cloudflared is not installed, so the existing login cannot be used.\n\n"
            "Install it, or create an API token and rerun with CLOUDFLARE_API_TOKEN.\n"
            "https://developers.cloudflare.com/cloudflare-one/connections/connect-apps/install-and-setup/installation/"
        )
    return subprocess.run(["cloudflared", *args], check=False, capture_output=True, text=True)


def provision_local_cloudflare(
    settings: Settings,
    run: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None,
    cert: Path | None = None,
    config_dir: Path | None = None,
    hostnames: Iterable[str] | None = None,
) -> str:
    """Attach Jellyfin to a new tunnel using the cloudflared login already on this computer.

    Tunnels that already exist for other programs are left alone.
    """
    runner = run or run_cloudflared
    certificate = cert if cert is not None else cloudflared_cert()
    if certificate is None:
        raise SetupError(cloudflare_setup_help(settings))
    known = list(hostnames) if hostnames is not None else existing_cloudflared_hostnames()
    if not settings.cloudflare_hostname:
        zone = zone_from_hostnames(known)
        if not zone:
            raise SetupError(
                "Cloudflare is already logged in on this computer, and the hostname was not set.\n\n"
                "Rerun with CLOUDFLARE_HOSTNAME='watch.example.com' and --remote cloudflare."
            )
        settings.cloudflare_hostname = normalize_hostname("watch." + zone)
    if settings.cloudflare_hostname in {item.lower() for item in known}:
        raise SetupError(
            f"{settings.cloudflare_hostname} is already used by another tunnel on this computer.\n\n"
            "Pick a different name with CLOUDFLARE_HOSTNAME and rerun."
        )
    zone_name = ".".join(settings.cloudflare_hostname.split(".")[1:])
    seerr_host = seerr_public_hostname(settings, zone_name)
    if seerr_host and seerr_host in {item.lower() for item in known}:
        raise SetupError(
            f"{seerr_host} is already used by another tunnel on this computer.\n\n"
            "Set CLOUDFLARE_SEERR_HOSTNAME to a free name, or off, and rerun."
        )

    listed = runner(["tunnel", "list"])
    if listed.returncode != 0:
        detail = (listed.stderr or listed.stdout or "cloudflared tunnel list failed").strip()
        raise SetupError(
            "The Cloudflare login on this computer could not list tunnels.\n\n"
            f"{detail}\n\n"
            "Run `cloudflared tunnel login` if that login has expired, then rerun ./install.sh --remote cloudflare."
        )
    tunnels = parse_tunnel_table((listed.stdout or "") + "\n" + (listed.stderr or ""))
    tunnel_id = next((item_id for item_id, name in tunnels if name == TUNNEL_NAME), "")
    if not tunnel_id:
        created = runner(["tunnel", "create", TUNNEL_NAME])
        output = (created.stdout or "") + "\n" + (created.stderr or "")
        tunnel_id = parse_created_tunnel(output)
        if created.returncode != 0 or not tunnel_id:
            detail = output.strip() or "cloudflared tunnel create failed"
            raise SetupError(
                "Cloudflare did not create the jellyfin tunnel.\n\n"
                f"{detail}"
            )
    settings.cloudflare_tunnel_id = tunnel_id

    source = certificate.parent / f"{tunnel_id}.json"
    if not source.is_file():
        raise SetupError(
            f"The tunnel {TUNNEL_NAME} exists, and its credentials file is missing.\n\n"
            f"Expected {source}.\n"
            "If that file was moved, put it back, or delete the tunnel in Cloudflare and rerun."
        )
    destination_dir = config_dir if config_dir is not None else (ROOT / settings.config_dir / "cloudflared")
    if not destination_dir.is_absolute():
        destination_dir = ROOT / destination_dir
    destination_dir.mkdir(parents=True, exist_ok=True)
    credentials = destination_dir / "credentials.json"
    credentials.write_bytes(source.read_bytes())
    os.chmod(credentials, 0o600)
    (destination_dir / "config.yml").write_text(
        local_cloudflare_config(tunnel_id, settings.cloudflare_hostname, seerr_host),
        encoding="utf-8",
    )

    for hostname in [settings.cloudflare_hostname, seerr_host]:
        if not hostname:
            continue
        routed = runner(["tunnel", "route", "dns", TUNNEL_NAME, hostname])
        if routed.returncode != 0:
            detail = (routed.stderr or routed.stdout or "cloudflared tunnel route dns failed").strip()
            if "already exists" in detail.lower():
                info = runner(["tunnel", "info", TUNNEL_NAME])
                info_text = (info.stdout or "") + "\n" + (info.stderr or "")
                if hostname in info_text:
                    continue
            raise SetupError(
                f"Cloudflare did not attach {hostname} to the jellyfin tunnel.\n\n"
                f"{detail}\n\n"
                "If that name is already a DNS record, delete or rename it in the dashboard, then rerun."
            )

    settings.public_jellyfin_url = f"https://{settings.cloudflare_hostname}"
    if seerr_host:
        settings.cloudflare_seerr_hostname = seerr_host
        settings.public_seerr_url = f"https://{seerr_host}"
    else:
        settings.cloudflare_seerr_hostname = "off"
        settings.public_seerr_url = ""
    requests = f" Requests: {settings.public_seerr_url}." if settings.public_seerr_url else ""
    kept = sorted({name for _item_id, name in tunnels if name != TUNNEL_NAME})
    word = "tunnel" if len(kept) == 1 else "tunnels"
    left = f" Left the existing {_name_list(kept)} {word} alone." if kept else ""
    return (
        "Cloudflare Tunnel is attached, using the login already on this computer."
        f"{requests}{left}\n"
        "The service addresses inside the tunnel are http://jellyfin:8096 and http://seerr:5055.\n"
        "Long videos can fail on a free Cloudflare plan. If playback stops, rerun with --remote forward."
    )


def tunnel_log_connected(text: str) -> bool:
    lowered = text.lower()
    return "registered tunnel connection" in lowered


def tunnel_log_rejected(text: str) -> bool:
    lowered = text.lower()
    return "invalid token" in lowered or "unauthorized: " in lowered or "token is invalid" in lowered


def cloudflared_logs() -> str:
    result = subprocess.run(
        docker_command() + ["logs", "--tail", "80", "cloudflared"],
        check=False,
        capture_output=True,
        text=True,
    )
    return ((result.stdout or "") + (result.stderr or "")).strip()


def tunnel_failed_message(settings: Settings, logs: str) -> str:
    tail = "\n".join(logs.splitlines()[-15:]) or "(no log yet)"
    local = f"http://127.0.0.1:{settings.jellyfin_port}"
    token_hint = (
        "The tunnel rejected the token. Replace CLOUDFLARE_TUNNEL_TOKEN in .env, or create a new API token\n"
        "and rerun with CLOUDFLARE_API_TOKEN. The old value is still in .env until you replace it."
        if tunnel_log_rejected(logs)
        else "The connector did not register."
    )
    return (
        "The media stack is up. The Cloudflare tunnel is not connected yet.\n\n"
        f"Jellyfin on this computer: {local}\n\n"
        f"{token_hint}\n"
        "Then check:\n"
        "  1. This computer can open outbound TCP port 7844.\n"
        "  2. docker logs cloudflared\n"
        f"  3. Rerun {install_command(settings, 'cloudflare')}\n\n"
        f"Latest tunnel log:\n{tail}"
    )


def wait_for_cloudflared(settings: Settings) -> None:
    deadline = time.time() + 45
    last = ""
    while time.time() < deadline:
        last = cloudflared_logs()
        if tunnel_log_connected(last):
            target = settings.public_jellyfin_url or "the hostname attached in Cloudflare"
            print(f"Tunnel connected. Open {target}")
            return
        if tunnel_log_rejected(last):
            break
        time.sleep(2)
    raise SetupError(tunnel_failed_message(settings, last))


def xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_upnp_service(xml_text: str, base_url: str) -> tuple[str, str] | None:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return None
    for service in root.iter():
        if xml_local_name(service.tag) != "service":
            continue
        service_type = ""
        control = ""
        for child in list(service):
            name = xml_local_name(child.tag)
            if name == "serviceType":
                service_type = (child.text or "").strip()
            elif name == "controlURL":
                control = (child.text or "").strip()
        if control and ("WANIPConnection" in service_type or "WANPPPConnection" in service_type):
            return urllib.parse.urljoin(base_url, control), service_type
    return None


def parse_upnp_value(xml_text: str, name: str) -> str:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return ""
    for element in root.iter():
        if xml_local_name(element.tag) == name and element.text:
            return element.text.strip()
    return ""


def upnp_soap_body(service_type: str, action: str, fields: Mapping[str, str]) -> bytes:
    rows = "".join(f"<{key}>{value}</{key}>" for key, value in fields.items())
    envelope = (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        f'<u:{action} xmlns:u="{service_type}">{rows}</u:{action}>'
        "</s:Body></s:Envelope>"
    )
    return envelope.encode("utf-8")


def http_exchange(
    url: str,
    data: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 8,
) -> tuple[int, str]:
    request = urllib.request.Request(url, data=data, headers=dict(headers or {}), method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as error:
        raise SetupError(str(error.reason)) from error


def discover_gateway_location(timeout: float = 3) -> str | None:
    targets = (
        "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
        "urn:schemas-upnp-org:service:WANIPConnection:1",
        "upnp:rootdevice",
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.settimeout(timeout)
        for target in targets:
            message = (
                "M-SEARCH * HTTP/1.1\r\n"
                "HOST: 239.255.255.250:1900\r\n"
                'MAN: "ssdp:discover"\r\n'
                "MX: 1\r\n"
                f"ST: {target}\r\n"
                "\r\n"
            ).encode("ascii")
            try:
                sock.sendto(message, ("239.255.255.250", 1900))
            except OSError:
                return None
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    data, _addr = sock.recvfrom(65535)
                except socket.timeout:
                    break
                text = data.decode("utf-8", errors="replace")
                for line in text.splitlines():
                    if line.lower().startswith("location:"):
                        location = line.split(":", 1)[1].strip()
                        if location:
                            return location
    finally:
        sock.close()
    return None


def lan_address() -> str:
    return read_lan_facts()[0]


def parse_default_route(text: str) -> tuple[str, str]:
    """Return (gateway, interface) from `ip route` or `ip -4 route` text."""
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "default" and parts[1] == "via" and "dev" in parts:
            return parts[2], parts[parts.index("dev") + 1]
    return "", ""


def parse_interface_address(text: str) -> tuple[str, int, str]:
    """Return (address, prefix, mac) from `ip addr` text."""
    address = ""
    prefix = 24
    mac = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("link/ether "):
            mac = stripped.split()[1]
        elif stripped.startswith("inet "):
            token = stripped.split()[1]
            if "/" in token:
                ip_text, prefix_text = token.split("/", 1)
                if not ip_text.startswith("127."):
                    address = ip_text
                    try:
                        prefix = int(prefix_text)
                    except ValueError:
                        prefix = 24
    return address, prefix, mac


def _linux_lan_facts() -> tuple[str, str, str, int, str]:
    """Return address, gateway, interface, prefix, mac. Empty strings when unknown."""
    route = subprocess.run(["ip", "-4", "route", "show", "default"], check=False, capture_output=True, text=True)
    gateway, interface = parse_default_route(route.stdout or "")
    if not interface:
        return "", gateway, "", 24, ""
    addr = subprocess.run(["ip", "-4", "addr", "show", "dev", interface], check=False, capture_output=True, text=True)
    link = subprocess.run(["ip", "link", "show", "dev", interface], check=False, capture_output=True, text=True)
    address, prefix, mac = parse_interface_address((addr.stdout or "") + "\n" + (link.stdout or ""))
    return address, gateway, interface, prefix, mac


def read_lan_facts() -> tuple[str, str, str, int, str]:
    """Best-effort LAN address, gateway, interface, prefix, and MAC."""
    if shutil.which("ip"):
        try:
            address, gateway, interface, prefix, mac = _linux_lan_facts()
        except OSError:
            address, gateway, interface, prefix, mac = "", "", "", 24, ""
        if address:
            return address, gateway, interface, prefix, mac
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("1.1.1.1", 80))
        address = sock.getsockname()[0]
    except OSError:
        address = ""
    finally:
        sock.close()
    if address.startswith("127."):
        address = ""
    return address, "", "", 24, ""


def match_network_provider(text: str) -> str:
    """Name the router or internet provider from a page title, banner, or model string."""
    lowered = text.lower()
    checks = (
        ("digi", ("digi", "rcs-rds", "rcs & rds")),
        ("orange", ("livebox", "orange romania", "orange")),
        ("vodafone", ("vodafone", "easybox")),
        ("telekom", ("telekom", "cosmote")),
        ("fritz", ("fritz!box", "fritzbox", "avm gmbh")),
        ("tplink", ("tp-link", "tplink", "archer", "tpencrypt")),
        ("asus", ("asuswrt", "rt-ax", "rt-ac", "asus")),
        ("netgear", ("netgear", "orbi")),
        ("unifi", ("unifi", "ubiquiti")),
        ("google", ("google wifi", "nest wifi")),
        ("openwrt", ("openwrt", "luci")),
        ("mikrotik", ("mikrotik", "routeros")),
    )
    for name, hints in checks:
        if any(hint in lowered for hint in hints):
            return name
    return "generic"


def meta_refresh_target(body: str, base: str) -> str:
    """The next page from a meta refresh, or empty. Many routers put the brand there, not on /."""
    match = re.search(r"<meta[^>]+http-equiv=[\"']?refresh[\"']?[^>]*>", body, flags=re.IGNORECASE)
    if not match:
        return ""
    target = re.search(r"url\s*=\s*([^\"'\s>;]+)", match.group(0), flags=re.IGNORECASE)
    if not target:
        return ""
    return urllib.parse.urljoin(base, target.group(1).strip())


def router_banner(gateway: str) -> str:
    if not gateway:
        return ""
    chunks = [gateway]
    base = f"http://{gateway}/"
    try:
        _status, body = http_exchange(base, timeout=3)
    except SetupError:
        body = ""
    refresh = meta_refresh_target(body, base)
    if refresh and refresh.rstrip("/") != base.rstrip("/"):
        try:
            _status, followed = http_exchange(refresh, timeout=3)
        except SetupError:
            followed = ""
        if followed:
            body = body + "\n" + followed[:4000]
    title = ""
    match = re.search(r"<title[^>]*>(.*?)</title>", body, flags=re.IGNORECASE | re.DOTALL)
    if match:
        title = re.sub(r"\s+", " ", match.group(1)).strip()
    chunks.append(title)
    chunks.append(body[:6000])
    return " ".join(chunks)


def provider_static_steps(provider: str, ip: str, gateway: str, mac: str) -> list[str]:
    reserve = f"Reserve this computer: MAC {mac or '(the MAC printed above)'}, address {ip}."
    pages = {
        "digi": [
            f"Your router looks like a Digi router. Open http://{gateway} in a browser on this network.",
            "Sign in with the password printed on the router sticker.",
            "Open Network or LAN, then DHCP. Digi sometimes labels this DHCP Binding or Address Reservation.",
            reserve,
            "Save. The player keeps this address after the router restarts.",
        ],
        "orange": [
            f"Your router looks like an Orange Livebox. Open http://{gateway} in a browser on this network.",
            "Sign in with the password printed on the Livebox sticker.",
            "Open Advanced setup (Configurare avansată), then Network, then DHCP.",
            "Add an address reservation. " + reserve,
            "Save. The player keeps this address after the router restarts.",
        ],
        "vodafone": [
            f"Your router looks like a Vodafone station. Open http://{gateway} in a browser on this network.",
            "Sign in with the password printed on the router sticker.",
            "Open Home network or LAN, then DHCP, then Add reservation or Static lease.",
            reserve,
            "Save. The player keeps this address after the router restarts.",
        ],
        "telekom": [
            f"Your router looks like a Telekom router. Open http://{gateway} in a browser on this network.",
            "Sign in with the password printed on the router sticker.",
            "Open Home network or LAN, then DHCP, then Address reservation.",
            reserve,
            "Save. The player keeps this address after the router restarts.",
        ],
        "fritz": [
            f"Your router looks like a Fritz!Box. Open http://{gateway} or http://fritz.box .",
            "Sign in with the Fritz!Box password.",
            "Open Home Network, then Network. Click this computer in the list.",
            "Turn on “Always assign this network device the same IPv4 address” and use " + ip + ".",
            "Apply. The player keeps this address after the router restarts.",
        ],
        "tplink": [
            f"Your router looks like a TP-Link. Open http://{gateway} or http://tplinkwifi.net .",
            "Sign in with the router password.",
            "Open Advanced, then Network, then DHCP Server, then Address Reservation, then Add.",
            reserve,
            "Save. The player keeps this address after the router restarts.",
        ],
        "asus": [
            f"Your router looks like an Asus router. Open http://{gateway} or http://router.asus.com .",
            "Sign in with the router password.",
            "Open LAN, then DHCP Server. Under Manually Assigned IP, add this computer.",
            reserve,
            "Apply. The player keeps this address after the router restarts.",
        ],
        "netgear": [
            f"Your router looks like a Netgear router. Open http://{gateway} or http://routerlogin.net .",
            "Sign in with the router password.",
            "Open Advanced, then Setup, then LAN Setup, then Address Reservation.",
            reserve,
            "Apply. The player keeps this address after the router restarts.",
        ],
        "unifi": [
            "Your network looks like UniFi.",
            "Open the UniFi Network app, then Client devices, then this computer.",
            "Turn on Fixed IP and set " + ip + ".",
            "Apply. The player keeps this address after the router restarts.",
        ],
        "google": [
            "Your network looks like Google Wifi or Nest Wifi.",
            "Open the Google Home app, then Wifi, then Settings, then Advanced networking, then DHCP IP reservations.",
            "Add this computer and set " + ip + f". Its MAC address is {mac or 'printed above'}.",
            "Save. The player keeps this address after the router restarts.",
        ],
        "openwrt": [
            f"Your router looks like OpenWrt. Open http://{gateway} .",
            "Sign in, then open Network, then DHCP and DNS, then Static Leases, then Add.",
            reserve,
            "Save and apply. The player keeps this address after the router restarts.",
        ],
        "mikrotik": [
            f"Your router looks like a MikroTik. Open http://{gateway} .",
            "Sign in, then open IP, then DHCP Server, then Leases.",
            "Find this computer and choose Make Static. " + reserve,
            "The player keeps this address after the router restarts.",
        ],
    }
    if provider in pages:
        return pages[provider]
    return [
        f"The router brand could not be recognized. Open http://{gateway} in a browser on this network.",
        "Sign in with the password printed on the router sticker.",
        "Find DHCP, LAN, or Address reservation. The name differs by brand.",
        reserve,
        "Save. The player keeps this address after the router restarts.",
    ]


def computer_static_steps(tool: str, interface: str, ip: str, prefix: int, gateway: str) -> list[str]:
    dns = "1.1.1.1,8.8.8.8"
    iface = interface or "eth0"
    if tool == "nmcli":
        return [
            "If you cannot sign in to the router, set the address on this computer instead. It is using NetworkManager.",
            "Find the connection name with: nmcli connection show --active",
            "Then, using that name:",
            f"  sudo nmcli connection modify \"CONNECTION-NAME\" ipv4.method manual ipv4.addresses {ip}/{prefix} ipv4.gateway {gateway or 'YOUR.ROUTER'} ipv4.dns \"{dns}\"",
            "  sudo nmcli connection up \"CONNECTION-NAME\"",
            "Skip this if you reserved the address in the router. Doing both can knock the computer off the network.",
        ]
    if tool == "netplan":
        return [
            "If you cannot sign in to the router, set the address on this computer instead. It is using netplan.",
            f"Edit the yaml file in /etc/netplan/ so {iface} contains:",
            "  dhcp4: false",
            f"  addresses: [{ip}/{prefix}]",
            "  routes:",
            "    - to: default",
            f"      via: {gateway or 'YOUR.ROUTER'}",
            "  nameservers:",
            f"    addresses: [{dns}]",
            "Then run: sudo netplan apply",
            "Skip this if you reserved the address in the router. Doing both can knock the computer off the network.",
        ]
    return [
        "If you cannot sign in to the router, set the same address in this computer's network settings.",
        f"Address {ip}/{prefix}, gateway {gateway or 'the router address above'}, DNS 1.1.1.1.",
        "Skip that if you reserved the address in the router. Doing both can knock the computer off the network.",
    ]


def host_network_tool() -> str:
    if shutil.which("nmcli") and Path("/etc/NetworkManager").exists():
        return "nmcli"
    if Path("/etc/netplan").is_dir() and any(Path("/etc/netplan").glob("*.yaml")):
        return "netplan"
    return "generic"


def web_ui_pages(settings: Settings) -> list[tuple[str, str]]:
    """Browser pages for this stack, in the order a person uses them."""
    return [
        ("Watch", settings.jellyfin_port),
        ("Search", settings.seerr_port),
        ("Movies", settings.radarr_port),
        ("TV", settings.sonarr_port),
        ("Subtitles", settings.bazarr_port),
        ("Indexers", settings.prowlarr_port),
        ("Downloads", settings.qbit_port),
    ]


def lan_page_lines(address: str, settings: Settings) -> list[str]:
    return [f"{label:<16} http://{address}:{port}" for label, port in web_ui_pages(settings)]


def lan_firewall_block(settings: Settings) -> str:
    ports = " ".join(port for _label, port in web_ui_pages(settings))
    return (
        "If a device on this Wi-Fi cannot open a page, this computer's firewall may be blocking it. Run:\n"
        f"  for port in {ports}; do\n"
        '    sudo ufw allow from 192.168.0.0/16 to any port "$port" proto tcp\n'
        '    sudo ufw allow from 10.0.0.0/8 to any port "$port" proto tcp\n'
        '    sudo ufw allow from 172.16.0.0/12 to any port "$port" proto tcp\n'
        "  done\n"
        "That opens every page to the home network. It does not open them to the internet."
    )


def lan_access_guide(
    settings: Settings,
    *,
    address: str,
    gateway: str = "",
    interface: str = "",
    prefix: int = 24,
    mac: str = "",
    provider: str = "generic",
    tool: str = "generic",
) -> str:
    lines = ["Home network address", ""]
    if not address:
        lines.append("This computer's home-network address could not be detected.")
        lines.append("On another device on the same Wi-Fi, you need the address from: ip -4 addr")
        lines.append("It usually starts with 192.168. Add :8096 to watch, :5055 to search,")
        lines.append(":7878 for movies, :8989 for TV, :9696 for indexers, and :8080 for downloads.")
        return "\n".join(lines)
    lines.extend(lan_page_lines(address, settings))
    lines.append("Open any of these from another computer on the same Wi-Fi.")
    lines.append("A server with no desktop can be set up from a laptop using these addresses.")
    lines.append("Use the same username and password. A phone on mobile data cannot open them.")
    lines.append("")
    lines.append("The address can change when the router restarts. Reserve it so it stays.")
    if mac:
        lines.append(f"This computer's MAC address: {mac}")
    if gateway:
        lines.append(f"Router address: http://{gateway}")
    lines.append("")
    lines.extend(provider_static_steps(provider, address, gateway or "the router", mac))
    lines.append("")
    lines.extend(computer_static_steps(tool, interface, address, prefix, gateway))
    lines.append("")
    lines.append(lan_firewall_block(settings))
    return "\n".join(lines)


def build_lan_access_guide(settings: Settings) -> str:
    address, gateway, interface, prefix, mac = read_lan_facts()
    provider = "generic"
    if gateway:
        provider = match_network_provider(router_banner(gateway))
    return lan_access_guide(
        settings,
        address=address,
        gateway=gateway,
        interface=interface,
        prefix=prefix,
        mac=mac,
        provider=provider,
        tool=host_network_tool(),
    )


def is_public_ip(ip: str) -> bool:
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return False
    if any(number < 0 or number > 255 for number in numbers):
        return False
    first, second = numbers[0], numbers[1]
    if first in {0, 10, 127} or first >= 224:
        return False
    if first == 192 and second == 168:
        return False
    if first == 172 and 16 <= second <= 31:
        return False
    if first == 100 and 64 <= second <= 127:
        return False
    return True


def public_ip_from_trace() -> str:
    try:
        status, body = http_exchange("https://1.1.1.1/cdn-cgi/trace", timeout=5)
    except SetupError:
        return ""
    if status != 200:
        return ""
    for line in body.splitlines():
        if line.startswith("ip="):
            return line.split("=", 1)[1].strip()
    return ""


def port_forward_steps(local_ip: str, jellyfin_port: str, seerr_port: str, public_ip: str = "") -> str:
    host = local_ip or "this computer's LAN address (run: ip -4 addr)"
    if public_ip:
        phone = f"http://{public_ip}:{jellyfin_port}"
        where = f"The public address to try is {phone}."
    else:
        phone = f"http://YOUR.PUBLIC.IP:{jellyfin_port}"
        where = (
            f"On a phone that is not on this Wi-Fi, open {phone}. "
            "YOUR.PUBLIC.IP is the ip= line from https://1.1.1.1/cdn-cgi/trace opened on this computer."
        )
    return (
        "The router did not open the ports from this computer. UPnP is often switched off. Forward them by hand:\n\n"
        "1. Open the router admin page. It is often http://192.168.1.1, or the gateway from: ip route\n"
        "2. Find Port Forwarding, Virtual Server, or NAT.\n"
        f"3. Add two TCP forwards, both aimed at {host}:\n"
        f"     external {jellyfin_port}  ->  {host}:{jellyfin_port}   Jellyfin\n"
        f"     external {seerr_port}  ->  {host}:{seerr_port}   Requests\n"
        "4. Save.\n"
        f"5. {where}\n\n"
        "Sonarr, Radarr, Prowlarr, and qBittorrent stay on this computer. Leave their ports closed.\n\n"
        "If the phone cannot connect, the forward is aimed at a different address, or a firewall on this\n"
        f"computer is blocking the port. On Ubuntu, run:\n"
        f"  sudo ufw allow {jellyfin_port}/tcp && sudo ufw allow {seerr_port}/tcp\n"
        "Then test from the phone again.\n\n"
        "If the router cannot be changed, and you have no domain, use Tailscale. "
        "It needs neither:\n\n"
        "  ./install.sh --remote tailscale"
    )


def try_upnp_forward(
    local_ip: str,
    ports: list[tuple[str, str]],
    *,
    discover: Callable[[], str | None],
    exchange: Callable[..., tuple[int, str]],
) -> tuple[str, str]:
    """Return (external_ip, error). error is empty when the router accepted the mappings."""
    try:
        location = discover()
    except OSError as error:
        return "", f"Searching the local network for the router failed ({error})."
    if not location:
        return "", "No UPnP router answered."
    try:
        status, description = exchange(location)
    except SetupError as error:
        return "", f"The router description page did not load ({error})."
    if status >= 400:
        return "", f"The router description page returned {status}."
    parsed = parse_upnp_service(description, location)
    if parsed is None:
        return "", "The router answered, and it has no WAN port-forwarding service."
    control_url, service_type = parsed
    for port, label in ports:
        fields = {
            "NewRemoteHost": "",
            "NewExternalPort": port,
            "NewProtocol": "TCP",
            "NewInternalPort": port,
            "NewInternalClient": local_ip,
            "NewEnabled": "1",
            "NewPortMappingDescription": label,
            "NewLeaseDuration": "0",
        }
        action = "AddPortMapping"
        body = upnp_soap_body(service_type, action, fields)
        headers = {
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{service_type}#{action}"',
        }
        try:
            map_status, map_body = exchange(control_url, data=body, headers=headers)
        except SetupError as error:
            return "", f"The router did not accept the forward for port {port} ({error})."
        if map_status >= 400:
            fault = parse_upnp_value(map_body, "errorDescription") or f"HTTP {map_status}"
            return "", f"The router refused port {port}: {fault}."
    try:
        ip_body = upnp_soap_body(service_type, "GetExternalIPAddress", {})
        ip_headers = {
            "Content-Type": 'text/xml; charset="utf-8"',
            "SOAPAction": f'"{service_type}#GetExternalIPAddress"',
        }
        _status, ip_xml = exchange(control_url, data=ip_body, headers=ip_headers)
    except SetupError:
        return "", ""
    return parse_upnp_value(ip_xml, "NewExternalIPAddress"), ""


def setup_lan(settings: Settings, address: str | None = None) -> str:
    """Publish every web page to other devices on this Wi-Fi."""
    host = lan_address() if address is None else address
    if not host:
        return (
            "This computer is set for the home network, and its address could not be detected.\n\n"
            "On another computer on the same Wi-Fi, use the address from: ip -4 addr\n"
            "It usually starts with 192.168. Add :8096 to watch, :5055 to search,\n"
            ":7878 for movies, :8989 for TV, :9696 for indexers, and :8080 for downloads.\n\n"
            "A phone on mobile data cannot open those addresses. "
            "To watch away from home, rerun the installer and choose away from home."
        )
    settings.public_jellyfin_url = f"http://{host}:{settings.jellyfin_port}"
    settings.public_seerr_url = f"http://{host}:{settings.seerr_port}"
    pages = "\n".join(lan_page_lines(host, settings))
    return (
        "On the same Wi-Fi, every page is open. Nothing was opened to the internet.\n"
        f"{pages}\n"
        "Use the same username and password. A server with no desktop can be set up from another computer.\n"
        "A phone on mobile data cannot open these addresses.\n"
        f"{lan_firewall_block(settings)}\n"
        "To watch away from home, rerun the installer and choose away from home."
    )


def forward_ports(
    settings: Settings,
    *,
    discover: Callable[[], str | None] | None = None,
    exchange: Callable[..., tuple[int, str]] | None = None,
    local_ip: str | None = None,
    lookup_public_ip: Callable[[], str] | None = None,
) -> str:
    address = lan_address() if local_ip is None else local_ip
    ports = [
        (str(settings.jellyfin_port), "jellyfin"),
        (str(settings.seerr_port), "seerr"),
    ]
    finder = discover or discover_gateway_location
    transport = exchange or http_exchange
    if not address:
        return (
            "This computer's LAN address could not be detected, so the ports were not forwarded.\n\n"
            + port_forward_steps("", settings.jellyfin_port, settings.seerr_port)
        )
    external_ip, error = try_upnp_forward(address, ports, discover=finder, exchange=transport)
    if error:
        looked_up = ""
        if lookup_public_ip is not None:
            looked_up = lookup_public_ip()
        elif exchange is None:
            looked_up = public_ip_from_trace()
        return error + "\n\n" + port_forward_steps(address, settings.jellyfin_port, settings.seerr_port, looked_up)
    if not external_ip:
        if lookup_public_ip is not None:
            external_ip = lookup_public_ip()
        elif exchange is None:
            external_ip = public_ip_from_trace()
    if not is_public_ip(external_ip):
        shown = external_ip or "a private address"
        return (
            f"The router accepted the forward and reported its outside address as {shown}. "
            "That address is private or assigned by the carrier, so the open port still does not reach the internet.\n\n"
            "Use Tailscale instead. It needs no domain and no open port:\n\n"
            f"  {install_command(settings, 'tailscale')}\n\n"
            "Install Tailscale on the phone or computer you watch from, and sign in with the same account."
        )
    settings.public_jellyfin_url = f"http://{external_ip}:{settings.jellyfin_port}"
    settings.public_seerr_url = f"http://{external_ip}:{settings.seerr_port}"
    return (
        f"The router accepted a forward to {address}.\n"
        "Open the Jellyfin address from a phone that is not on this Wi-Fi.\n"
        "If it does not load, log in to the router and check that the forward still points at "
        f"{address}. Some routers turn UPnP off after a restart.\n"
        "If a firewall on this computer blocks the ports, run:\n"
        f"  sudo ufw allow {settings.jellyfin_port}/tcp && sudo ufw allow {settings.seerr_port}/tcp"
    )


def tailscale_auth_url(text: str) -> str:
    match = re.search(r"https://login\.tailscale\.com/\S+", text)
    return match.group(0).rstrip(").,") if match else ""


def tailscale_address(payload: Mapping[str, Any]) -> tuple[str, str]:
    self_info = payload.get("Self") if isinstance(payload.get("Self"), dict) else {}
    ips = self_info.get("TailscaleIPs") or payload.get("TailscaleIPs") or []
    ipv4 = ""
    if isinstance(ips, list):
        ipv4 = next((str(ip) for ip in ips if "." in str(ip)), "")
    dns = str(self_info.get("DNSName") or "").rstrip(".")
    return ipv4, dns


def tailscale_install_note(settings: Settings) -> str:
    rerun = install_command(settings, "tailscale")
    if sys.platform.startswith("linux"):
        install = "curl -fsSL https://tailscale.com/install.sh | sh"
    elif sys.platform == "darwin":
        install = "Install the macOS app from https://tailscale.com/download/mac"
    else:
        install = "Install Tailscale from https://tailscale.com/download"
    return (
        "Tailscale reaches Jellyfin with no domain and no open router port.\n"
        "It is not installed on this computer yet.\n\n"
        f"1. {install}\n"
        "2. Run: sudo tailscale up\n"
        "3. Open the link it prints. Sign in, or create a free account.\n"
        f"4. Rerun {rerun}\n\n"
        "On the phone or computer you watch from, install Tailscale from https://tailscale.com/download\n"
        "and sign in with that same account. Rerun the command above and it will print the address to open."
    )


def tailscale_login_note(settings: Settings, auth_url: str) -> str:
    rerun = install_command(settings, "tailscale")
    if auth_url:
        steps = (
            f"1. Open {auth_url}\n"
            "2. Sign in, or create a free Tailscale account. No domain is required.\n"
            f"3. Rerun {rerun}"
        )
    else:
        steps = (
            "1. Run: sudo tailscale up\n"
            "2. Open the link it prints. Sign in, or create a free account.\n"
            f"3. Rerun {rerun}\n\n"
            "If sudo asks for a password, run that command in a terminal on this computer."
        )
    return (
        "Tailscale reaches Jellyfin with no domain and no open router port.\n"
        "This computer is not signed in yet.\n\n"
        f"{steps}\n\n"
        "On the phone or computer you watch from, install Tailscale from https://tailscale.com/download\n"
        "and sign in with that same account.\n"
        "If the link expired, run sudo tailscale up again and open the new link."
    )


def describe_tailscale(settings: Settings, payload: Mapping[str, Any] | None, auth_url: str = "", installed: bool = True) -> str:
    if not installed:
        return tailscale_install_note(settings)
    if not isinstance(payload, Mapping) or payload.get("BackendState") != "Running":
        found = auth_url or (str(payload.get("AuthURL") or "") if isinstance(payload, Mapping) else "")
        return tailscale_login_note(settings, tailscale_auth_url(found) or found.strip())
    ipv4, dns = tailscale_address(payload)
    host = ipv4 or dns
    if not host:
        return (
            "Tailscale is signed in and did not report an address.\n\n"
            "Run: tailscale ip -4\n"
            f"Then rerun {install_command(settings, 'tailscale')}"
        )
    settings.public_jellyfin_url = f"http://{host}:{settings.jellyfin_port}"
    settings.public_seerr_url = f"http://{host}:{settings.seerr_port}"
    lines = [
        "Tailscale is signed in. Install Tailscale on the phone or computer you watch from and sign in with the same account:",
        "  https://tailscale.com/download",
        f"Then open {settings.public_jellyfin_url}",
    ]
    if dns and dns != host:
        lines.append(f"With MagicDNS on, this name also works: http://{dns}:{settings.jellyfin_port}")
    lines.append(
        f"Requests use port {settings.seerr_port} on that same address. "
        "No domain and no router port are required."
    )
    return "\n".join(lines)


def read_tailscale_status() -> dict[str, Any] | None:
    try:
        result = subprocess.run(
            ["tailscale", "status", "--json"],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        payload = json.loads(result.stdout or "")
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def begin_tailscale_login() -> str:
    command = ["tailscale", "up"]
    if hasattr(os, "geteuid") and os.geteuid() != 0 and shutil.which("sudo"):
        command = ["sudo", "-n", "tailscale", "up"]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        )
    except OSError:
        return ""
    collected: list[str] = []
    deadline = time.time() + 12
    stream = process.stdout
    while time.time() < deadline and stream is not None:
        ready, _, _ = select.select([stream], [], [], 0.5)
        if not ready:
            if process.poll() is not None:
                break
            continue
        line = stream.readline()
        if not line:
            break
        collected.append(line)
        url = tailscale_auth_url(line)
        if url:
            return url
    return tailscale_auth_url("".join(collected))


def try_install_tailscale() -> bool:
    if shutil.which("tailscale"):
        return True
    if not sys.platform.startswith("linux") or shutil.which("curl") is None or shutil.which("sudo") is None:
        return False
    print("Installing Tailscale...")
    result = subprocess.run(
        "curl -fsSL https://tailscale.com/install.sh | sudo sh",
        shell=True,
        check=False,
    )
    return result.returncode == 0 and shutil.which("tailscale") is not None


def setup_tailscale(settings: Settings) -> str:
    if shutil.which("tailscale"):
        print("Tailscale is already installed.")
        installed = True
    else:
        installed = try_install_tailscale()
    if not installed:
        return describe_tailscale(settings, None, installed=False)
    payload = read_tailscale_status()
    auth_url = ""
    if not payload or payload.get("BackendState") != "Running":
        auth_url = begin_tailscale_login()
        payload = read_tailscale_status() or payload
    return describe_tailscale(settings, payload, auth_url)


def home_or_away_choice(typed: str) -> str | None:
    """Return lan, away, or a finished mode such as tailscale."""
    key = typed.strip().lower()
    if key in {"1", "lan", "home", "wifi", "wi-fi"}:
        return "lan"
    if key in {"2", "away", "remote", "outside"}:
        return "away"
    return normalize_remote_mode(key)


def remote_method_choice(typed: str) -> str | None:
    key = typed.strip().lower()
    numbered = {"1": "cloudflare", "2": "forward", "3": "tailscale"}
    if key in numbered:
        return numbered[key]
    mode = normalize_remote_mode(key)
    if mode in {"cloudflare", "forward", "tailscale"}:
        return mode
    return None


def ask_where_to_watch(current: str) -> str:
    print()
    print("Where do you want to watch?")
    print()
    print("  1  At home, on this Wi-Fi")
    print("     Phones, computers, and TVs on the same network open the player.")
    print("     The address looks like http://192.168.1.20:8096")
    print("     Nothing is opened to the internet.")
    print()
    print("  2  Away from home as well")
    print("     A phone on mobile data, or a computer somewhere else, can open it.")
    print("     The next question is how. The shelves and the downloader stay here.")
    print()
    default = "2" if current in {"cloudflare", "forward", "tailscale"} else "1"
    picked = home_or_away_choice(prompt("Choice", default))
    if picked is None:
        raise SetupError("Type 1 for at home, or 2 for away from home. Then rerun ./install.sh.")
    if picked != "away":
        return picked
    print()
    print("How should it be reached from outside?")
    print()
    print("  1  Cloudflare Tunnel")
    print("     You already have a domain on Cloudflare. No change on the router.")
    print("     You get an address like https://watch.example.com")
    print("     Long movies can fail on a free Cloudflare plan.")
    print()
    print("  2  Open a port on the router")
    print("     The installer asks the router to let the internet through.")
    print("     You get an address like http://203.0.113.8:8096")
    print("     If the router refuses, the command prints the two ports to add by hand.")
    print()
    print("  3  Tailscale")
    print("     No domain and no open port. A free account is enough.")
    print("     Install the Tailscale app here and on the phone, with the same login.")
    print("     You get an address like http://100.x.x.x:8096")
    print()
    method_default = {"cloudflare": "1", "forward": "2"}.get(current, "3")
    method = remote_method_choice(prompt("Choice", method_default))
    if method is None:
        raise SetupError("Type 1 for Cloudflare, 2 for the router, or 3 for Tailscale. Then rerun ./install.sh.")
    return method


def choose_remote_access(settings: Settings, existing: Mapping[str, str], assume_yes: bool, remote: str | None) -> None:
    if remote:
        mode = normalize_remote_mode(remote)
        if mode is None:
            raise SetupError(
                f"Unknown remote access {remote!r}. Use lan, cloudflare, forward, tailscale, or local.\n\n"
                "  ./install.sh --remote lan\n"
                "  ./install.sh --remote cloudflare\n"
                "  ./install.sh --remote forward\n"
                "  ./install.sh --remote tailscale\n"
                "  ./install.sh --remote local"
            )
        settings.remote_access = mode
    elif not assume_yes and can_prompt():
        settings.remote_access = ask_where_to_watch(settings.remote_access or "lan")
    elif "REMOTE_ACCESS" not in existing:
        settings.remote_access = "local"
    else:
        mode = normalize_remote_mode(settings.remote_access)
        if mode is None:
            raise SetupError(
                f"REMOTE_ACCESS={settings.remote_access!r} is not lan, local, cloudflare, forward, or tailscale.\n\n"
                "Edit .env or rerun with --remote lan, --remote cloudflare, --remote forward, --remote tailscale, or --remote local."
            )
        settings.remote_access = mode

    settings.cloudflare_api_token = settings.cloudflare_api_token.strip()
    settings.cloudflare_tunnel_token = settings.cloudflare_tunnel_token.strip()
    if settings.remote_access != "cloudflare":
        return
    interactive = not assume_yes and can_prompt()
    if interactive and not settings.cloudflare_hostname:
        settings.cloudflare_hostname = prompt("Jellyfin hostname (watch.example.com)", "")
    if interactive and not settings.cloudflare_api_token and not settings.cloudflare_tunnel_token:
        settings.cloudflare_api_token = prompt("Cloudflare API token", "", secret=True)
    settings.cloudflare_api_token = settings.cloudflare_api_token.strip()
    settings.cloudflare_tunnel_token = settings.cloudflare_tunnel_token.strip()
    if settings.cloudflare_hostname.strip():
        settings.cloudflare_hostname = normalize_hostname(settings.cloudflare_hostname)
    seerr_name = settings.cloudflare_seerr_hostname.strip()
    if seerr_name and seerr_name.lower() not in {"off", "none", "-"}:
        settings.cloudflare_seerr_hostname = normalize_hostname(seerr_name)
    elif seerr_name:
        settings.cloudflare_seerr_hostname = seerr_name.lower()


def require_cloudflare_credentials(settings: Settings) -> None:
    """Fail before Docker starts when the tunnel was requested and the login is still missing."""
    if settings.remote_access != "cloudflare":
        return
    if not settings.cloudflare_api_token and not settings.cloudflare_tunnel_token:
        if cloudflared_cert() is None:
            raise SetupError(cloudflare_setup_help(settings))
        return
    if settings.cloudflare_api_token and not settings.cloudflare_hostname and not settings.cloudflare_tunnel_token:
        raise SetupError(
            "Cloudflare needs the hostname people will open, such as watch.example.com.\n\n"
            "Rerun with CLOUDFLARE_HOSTNAME='watch.example.com' and the same --remote cloudflare command."
        )


def collect_settings(
    assume_yes: bool,
    no_vpn: bool,
    remote: str | None = None,
    max_quality: str | None = None,
    subtitles: str | None = None,
) -> tuple[Settings, dict[str, str]]:
    existing = merged_env()
    settings = Settings.from_mapping(existing)
    if not settings.puid or settings.puid == "1000" and "PUID" not in existing:
        settings.puid = str(os.getuid())
    if not settings.pgid or settings.pgid == "1000" and "PGID" not in existing:
        settings.pgid = str(os.getgid())
    if "TZ" not in existing:
        settings.tz = host_timezone()
    settings.admin_user = prompt("Admin username", settings.admin_user or "admin", assume_yes=assume_yes)
    settings.admin_password = prompt_admin_password(settings.admin_password, assume_yes)
    settings.media_dir = prompt("Media directory", settings.media_dir, assume_yes=assume_yes)
    settings.download_dir = prompt("Download directory", settings.download_dir, assume_yes=assume_yes)
    settings.tz = prompt("Timezone", settings.tz, assume_yes=assume_yes)
    if max_quality:
        settings.max_quality = max_quality
    elif "MAX_QUALITY" not in existing:
        allow_4k = confirm(
            "Allow 4K (2160p) in Sonarr and Radarr? Files are 3 to 8 times bigger, and many TVs and phones need transcoding",
            default=False,
            assume_yes=assume_yes,
        )
        settings.max_quality = "2160" if allow_4k else "1080"
    if settings.max_quality.strip() not in {"1080", "2160"}:
        settings.max_quality = "1080"
    if subtitles:
        settings.subtitle_languages = subtitles
    elif "SUBTITLE_LANGUAGES" not in existing:
        settings.subtitle_languages = prompt(
            "Subtitle languages for Bazarr, as two-letter codes in order of preference (for example ro,en)",
            settings.subtitle_languages or "en",
            assume_yes=assume_yes,
        )
    settings.subtitle_languages = ",".join(parse_subtitle_languages(settings.subtitle_languages))

    if no_vpn:
        settings.use_vpn = "0"
    elif "USE_VPN" not in existing:
        use_vpn = confirm(
            "Route qBittorrent and Prowlarr through a VPN (Gluetun)",
            default=True,
            assume_yes=assume_yes and bool(settings.openvpn_user or settings.wireguard_private_key),
        )
        # Non-interactive --yes without credentials should not silently skip the VPN.
        if assume_yes and not sys.stdin.isatty() and not (settings.openvpn_user or settings.wireguard_private_key):
            settings.use_vpn = existing.get("USE_VPN", "1")
        else:
            settings.use_vpn = "1" if use_vpn else "0"

    if settings.vpn_enabled:
        settings.vpn_service_provider = prompt(
            "VPN provider (Gluetun name, the guide uses ivpn)",
            settings.vpn_service_provider or "ivpn",
            assume_yes=assume_yes,
        )
        settings.vpn_type = prompt("VPN type (openvpn or wireguard)", settings.vpn_type or "openvpn", assume_yes=assume_yes)
        if settings.vpn_type.lower() == "wireguard":
            settings.wireguard_private_key = prompt(
                "WireGuard private key",
                settings.wireguard_private_key,
                secret=True,
                assume_yes=assume_yes,
            )
            settings.wireguard_addresses = prompt(
                "WireGuard addresses",
                settings.wireguard_addresses,
                assume_yes=assume_yes,
            )
            if not settings.wireguard_private_key or not settings.wireguard_addresses:
                raise SetupError(
                    "WireGuard needs WIREGUARD_PRIVATE_KEY and WIREGUARD_ADDRESSES. "
                    "Set them and rerun, or pass --no-vpn."
                )
        else:
            settings.openvpn_user = prompt("OpenVPN username", settings.openvpn_user, assume_yes=assume_yes)
            settings.openvpn_password = prompt(
                "OpenVPN password",
                settings.openvpn_password,
                secret=True,
                assume_yes=assume_yes,
            )
            if not settings.openvpn_user or not settings.openvpn_password:
                raise SetupError(
                    "The VPN account is the one login this command cannot create for you.\n"
                    "Pass the OpenVPN user from your provider (the guide uses IVPN):\n\n"
                    "  OPENVPN_USER='...' OPENVPN_PASSWORD='...' ./install.sh --yes\n\n"
                    "To run with downloads on the normal network instead:\n\n"
                    "  ./install.sh --yes --no-vpn"
                )
    choose_remote_access(settings, existing, assume_yes, remote)
    return settings, {key: value for key, value in existing.items() if key.startswith("GLUETUN_")}


def docker_command() -> list[str]:
    if shutil.which("docker") is None:
        raise SetupError("Docker is not installed. Re-run ./install.sh so it can install Docker.")
    probe = subprocess.run(["docker", "info"], check=False, capture_output=True, text=True)
    if probe.returncode == 0:
        return ["docker"]
    if shutil.which("sudo"):
        return ["sudo", "docker"]
    raise SetupError(probe.stderr.strip() or "docker info failed")


def compose_up(use_vpn: bool, services: list[str] | None = None) -> None:
    compose_file = ROOT / ("docker-compose.yml" if use_vpn else "docker-compose.novpn.yml")
    if not compose_file.exists():
        compose_file.write_text(render_compose(use_vpn), encoding="utf-8")
    command = docker_command() + ["compose", "-f", str(compose_file), "up", "-d"]
    if not services:
        command.append("--remove-orphans")
    if services:
        command.extend(services)
    run_compose_with_retries(command, "Starting the containers")


def compose_pull(use_vpn: bool) -> None:
    """Download every image the compose file names, so a moved tag or latest gets the new build."""
    compose_file = ROOT / ("docker-compose.yml" if use_vpn else "docker-compose.novpn.yml")
    run_compose_with_retries(docker_command() + ["compose", "-f", str(compose_file), "pull"], "Downloading the images")


# Seconds to wait before each retry. Image registries sometimes refuse a burst of
# downloads ("error from registry: retry-after"), and home networks drop out; a
# short wait is usually enough. Compose keeps what it already downloaded.
COMPOSE_RETRY_WAITS = (10, 30)


def run_compose_with_retries(
    command: list[str],
    what: str,
    waits: Iterable[int] = COMPOSE_RETRY_WAITS,
    run: Callable[..., Any] = subprocess.run,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    waits = list(waits)
    for attempt in range(len(waits) + 1):
        try:
            run(command, check=True, cwd=ROOT)
            return
        except subprocess.CalledProcessError:
            if attempt == len(waits):
                raise
            wait = waits[attempt]
            print(
                f"{what} failed. This is often a busy image registry or a network drop-out.\n"
                f"Trying again in {wait} seconds (attempt {attempt + 2} of {len(waits) + 1})...",
                file=sys.stderr,
            )
            sleep(wait)


def parse_running_image_tags(text: str) -> dict[str, str]:
    """Tags of this stack's containers from `docker ps --format '{{.Names}}\t{{.Image}}'`."""
    tags = {}
    for line in text.splitlines():
        name, _, image = line.strip().partition("\t")
        key = name.strip().upper()
        if key not in IMAGE_REPOS or not image:
            continue
        last = image.rsplit("/", 1)[-1]
        tags[key] = last.rsplit(":", 1)[1] if ":" in last else "latest"
    return tags


def running_image_tags() -> dict[str, str]:
    """The version each program runs at right now. The installer refresh rewrites the
    compose files before this runs, so they cannot say what was running before."""
    try:
        result = subprocess.run(
            docker_command()
            + ["ps", "--filter", f"label=com.docker.compose.project={STACK_PROJECT}", "--format", "{{.Names}}\t{{.Image}}"],
            check=False,
            capture_output=True,
            text=True,
        )
    except (OSError, SetupError):
        return {}
    return parse_running_image_tags(result.stdout) if result.returncode == 0 else {}


def compose_image_tags(text: str) -> dict[str, str]:
    """IMAGE_TAG_<NAME> defaults written in a compose file, such as {'SONARR': '4.0.20'}."""
    return dict(re.findall(r"\$\{IMAGE_TAG_([A-Z]+):-([^}]+)\}", text))


def in_use_image_tags(use_vpn: bool) -> dict[str, str]:
    """The installer's versions for the programs this install runs. Gluetun only runs with the VPN."""
    return {name: tag for name, tag in IMAGE_TAGS.items() if use_vpn or name != "GLUETUN"}


def effective_image_tags(defaults: Mapping[str, str], env: Mapping[str, str]) -> dict[str, str]:
    """The tag each program runs at: the .env choice when there is one, else the installer's version."""
    return {name: env.get(f"{IMAGE_TAG_PREFIX}{name}") or tag for name, tag in defaults.items()}


def describe_version_changes(before: Mapping[str, str], after: Mapping[str, str]) -> list[str]:
    lines = []
    for name, tag in after.items():
        old = before.get(name)
        label = name.title().replace("Qbittorrent", "qBittorrent").replace("Flaresolverr", "FlareSolverr")
        if old is None:
            lines.append(f"  {label}: now {tag}")
        elif old != tag:
            lines.append(f"  {label}: {old} -> {tag}")
    return lines


def restart_service(service: str, use_vpn: bool) -> None:
    compose_file = ROOT / ("docker-compose.yml" if use_vpn else "docker-compose.novpn.yml")
    command = docker_command() + ["compose", "-f", str(compose_file), "restart", service]
    subprocess.run(command, check=True, cwd=ROOT)


def credentials_text(settings: Settings, api_keys: Mapping[str, str], remote_note: str = "") -> str:
    lines = [
        "Automated Jellyfin stack",
        "",
        "The same admin account is signed in on every web UI below.",
        f"Username: {settings.admin_user}",
        f"Password: {settings.admin_password}",
        "",
        f"Jellyfin     http://127.0.0.1:{settings.jellyfin_port}",
        f"Requests     http://127.0.0.1:{settings.seerr_port}",
        f"Sonarr       http://127.0.0.1:{settings.sonarr_port}",
        f"Radarr       http://127.0.0.1:{settings.radarr_port}",
        f"Bazarr       http://127.0.0.1:{settings.bazarr_port}",
        f"Prowlarr     http://127.0.0.1:{settings.prowlarr_port}",
        f"qBittorrent  http://127.0.0.1:{settings.qbit_port}",
        "",
        f"Sonarr API key:   {api_keys.get('sonarr', '')}",
        f"Radarr API key:   {api_keys.get('radarr', '')}",
        f"Prowlarr API key: {api_keys.get('prowlarr', '')}",
        f"Bazarr API key:   {api_keys.get('bazarr', '')}",
        f"Subtitles:  {', '.join(parse_subtitle_languages(settings.subtitle_languages))}",
        "",
        f"Libraries:  {settings.media_dir.rstrip('/')}/movies and {settings.media_dir.rstrip('/')}/tv",
        f"Downloads:  {settings.download_dir.rstrip('/')}/completed and {settings.download_dir.rstrip('/')}/incomplete",
        "",
    ]
    if settings.vpn_enabled:
        lines.extend(
            [
                f"VPN provider: {settings.vpn_service_provider} ({settings.vpn_type})",
                f"VPN user:     {settings.openvpn_user or '(wireguard key)'}",
                "qBittorrent, Prowlarr, and FlareSolverr use that VPN.",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "VPN is off. qBittorrent uses your normal network.",
                "",
            ]
        )
    lines.append("Add indexers you subscribe to in Prowlarr. They sync to Sonarr and Radarr.")
    lines.append("")
    if settings.public_jellyfin_url or settings.public_seerr_url or remote_note.strip():
        if settings.remote_access == "lan":
            lines.append("On your home Wi-Fi")
        else:
            lines.append("Away from this computer")
        if settings.public_jellyfin_url:
            lines.append(f"Jellyfin     {settings.public_jellyfin_url}")
        if settings.public_seerr_url:
            lines.append(f"Requests     {settings.public_seerr_url}")
        if settings.remote_access == "lan":
            lines.append("Movies, TV, indexers, and downloads use the same home address, on their own ports.")
        else:
            lines.append("Sonarr, Radarr, Prowlarr, and qBittorrent stay on this computer.")
        if remote_note.strip():
            lines.append(remote_note.strip())
        lines.append("")
    return "\n".join(lines)


def write_credentials(settings: Settings, api_keys: Mapping[str, str], remote_note: str = "") -> None:
    write_private_file(CREDENTIALS_PATH, credentials_text(settings, api_keys, remote_note))


def show_credentials(
    settings: Settings,
    api_keys: Mapping[str, str],
    remote_note: str = "",
    save: bool = True,
) -> None:
    """Print the login. It goes into credentials.txt only when save is true."""
    if save:
        write_credentials(settings, api_keys, remote_note)
        print(CREDENTIALS_PATH.read_text(encoding="utf-8"))
        print(f"Saved to {CREDENTIALS_PATH}")
        return
    print(credentials_text(settings, api_keys, remote_note))
    print()
    print(f"This login was not saved to {CREDENTIALS_PATH.name}. Copy it into a password manager now.")
    print("The password is also in .env, which only you can read. Rerunning the installer needs it there.")
    if CREDENTIALS_PATH.exists():
        print(f"An older {CREDENTIALS_PATH.name} is still at {CREDENTIALS_PATH}. Delete it if you do not want that copy.")


APP_PARTS = (
    ("jellyfin", "Jellyfin"),
    ("seerr", "Seerr"),
    ("radarr", "Radarr"),
    ("sonarr", "Sonarr"),
    ("bazarr", "Bazarr"),
    ("prowlarr", "Prowlarr"),
    ("qbittorrent", "qBittorrent"),
    ("flaresolverr", "FlareSolverr"),
    ("gluetun", "Gluetun"),
)


STACK_PROJECT = "jellyfin"
TORRENT_PORT = "6881"


def required_container_names(use_vpn: bool, cloudflare: bool = False) -> list[str]:
    names = ["jellyfin", "qbittorrent", "prowlarr", "flaresolverr", "sonarr", "radarr", "seerr", "bazarr"]
    if use_vpn:
        names.append("gluetun")
    if cloudflare:
        names.append("cloudflared")
    return names


def required_host_ports(settings: Settings) -> list[tuple[str, str, str]]:
    """Host ports the compose file publishes: (port, app, env var or empty when the port is fixed)."""
    return [
        (str(settings.jellyfin_port), "Jellyfin", "JELLYFIN_PORT"),
        (str(settings.seerr_port), "Seerr", "SEERR_PORT"),
        (str(settings.radarr_port), "Radarr", "RADARR_PORT"),
        (str(settings.sonarr_port), "Sonarr", "SONARR_PORT"),
        (str(settings.bazarr_port), "Bazarr", "BAZARR_PORT"),
        (str(settings.prowlarr_port), "Prowlarr", "PROWLARR_PORT"),
        (str(settings.flaresolverr_port), "FlareSolverr", "FLARESOLVERR_PORT"),
        (str(settings.qbit_port), "qBittorrent", "QBIT_PORT"),
        (TORRENT_PORT, "qBittorrent downloads", ""),
    ]


def parse_docker_ps(text: str) -> list[tuple[str, str, str]]:
    """Lines of name, compose project, published ports."""
    records: list[tuple[str, str, str]] = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3 or not parts[0].strip():
            continue
        records.append((parts[0].strip(), parts[1].strip(), parts[2].strip()))
    return records


def parse_published_ports(ports: str) -> list[str]:
    found: list[str] = []
    for match in re.finditer(r":(\d+)(?:-(\d+))?->", ports):
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if end < start or end - start > 50:
            continue
        found.extend(str(port) for port in range(start, end + 1))
    return found


def _ss_local_address(parts: list[str]) -> str:
    """Local address field from `ss`. TCP-only output has no Netid column; TCP+UDP does."""
    for index, part in enumerate(parts[:-1]):
        if ":" not in part:
            continue
        port = part.rsplit(":", 1)[-1]
        if not port.isdigit():
            continue
        if ":" in parts[index + 1]:
            return part
    return ""


def parse_ss_listeners(text: str) -> dict[str, str]:
    """Map a listening port to a short description from `ss -H -lntup`."""
    owners: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split()
        local = _ss_local_address(parts)
        if not local:
            continue
        port = local.rsplit(":", 1)[-1]
        process = re.search(r'\("([^"]+)"', line)
        description = f"process {process.group(1)}" if process else "another program"
        if port not in owners or owners[port] == "another program":
            owners[port] = description
    return owners


PORT_ATTRS = {
    "JELLYFIN_PORT": "jellyfin_port",
    "SEERR_PORT": "seerr_port",
    "RADARR_PORT": "radarr_port",
    "SONARR_PORT": "sonarr_port",
    "BAZARR_PORT": "bazarr_port",
    "PROWLARR_PORT": "prowlarr_port",
    "FLARESOLVERR_PORT": "flaresolverr_port",
    "QBIT_PORT": "qbit_port",
}


def busy_host_ports(
    settings: Settings,
    *,
    use_vpn: bool,
    cloudflare: bool,
    containers: Iterable[tuple[str, str, str]],
    listeners: Mapping[str, str],
) -> list[tuple[str, str, str, str]]:
    """Ports this stack needs that something else is holding: (port, app, env var, holder)."""
    wanted = set(required_container_names(use_vpn, cloudflare))
    foreign_names: set[str] = set()
    own_ports: set[str] = set()
    for name, project, ports in containers:
        if project == STACK_PROJECT:
            own_ports.update(parse_published_ports(ports))
        if name in wanted and project != STACK_PROJECT:
            foreign_names.add(name.lower())
    busy: list[tuple[str, str, str, str]] = []
    for port, label, env in required_host_ports(settings):
        if port in own_ports:
            continue
        holder = listeners.get(port, "")
        if not holder:
            continue
        # A host-network container does not list its ports in `docker ps`.
        # The process name still contains the container name. Stopping that
        # container frees the port, so it is not a second problem.
        if any(name in holder.lower() for name in foreign_names):
            continue
        busy.append((port, label, env, holder))
    return busy


def resolve_busy_ports(
    settings: Settings,
    busy: list[tuple[str, str, str, str]],
    listeners: Mapping[str, str],
    *,
    assume_yes: bool,
) -> bool:
    """Offer a free port, or abort. True when a port was changed."""
    movable = [item for item in busy if item[2]]
    fixed = [item for item in busy if not item[2]]
    if not movable or fixed or assume_yes or not can_prompt():
        return False
    changed = False
    for port, label, env, holder in movable:
        print()
        print(f"Port {port} is already used ({holder}).")
        print(f"{label} needs a different port.")
        print()
        while True:
            taken = set(listeners) | {item for item, _name, _env in required_host_ports(settings)}
            suggestion = _example_free_port(taken, avoid=port)
            print(f"  1  Use {suggestion}")
            print("  2  Abort")
            print()
            answer = prompt("Choice", "1").strip()
            if answer.lower() in {"2", "abort", "n", "no", "q", "quit"}:
                raise SetupError("Left the ports unchanged.")
            if answer.lower() in {"1", "y", "yes", ""}:
                chosen = suggestion
            elif answer.isdigit():
                chosen = answer
            else:
                print("Type 1 to use the free port, 2 to abort, or type a port number.")
                continue
            if not chosen.isdigit() or not 1 <= int(chosen) <= 65535:
                print("Type a port from 1 to 65535, 1 to accept the suggestion, or 2 to abort.")
                continue
            if chosen in taken:
                print(f"Port {chosen} is not free. Type another port, or 2 to abort.")
                continue
            setattr(settings, PORT_ATTRS[env], chosen)
            print(f"{label} will use port {chosen}.")
            changed = True
            break
    return changed


def describe_start_blockers(
    settings: Settings,
    *,
    use_vpn: bool,
    cloudflare: bool,
    containers: Iterable[tuple[str, str, str]],
    listeners: Mapping[str, str],
) -> str:
    """Explain name and port conflicts before Docker starts half the stack."""
    wanted = set(required_container_names(use_vpn, cloudflare))
    foreign: list[tuple[str, str]] = []
    for name, project, _ports in containers:
        if name in wanted and project != STACK_PROJECT:
            where = f"project {project}" if project else "not started by this installer"
            foreign.append((name, where))

    paragraphs: list[str] = []
    if foreign:
        lines = ["These container names are already in use:"]
        for name, where in foreign:
            lines.append(f"  {name}  ({where})")
        joined = " ".join(name for name, _where in foreign)
        lines.extend(
            [
                "",
                "This installer starts its own containers with those names.",
                "Stop the ones above and remove the containers. That also frees the ports they are holding.",
                "Folders you mounted are left in place.",
                "",
                f"  docker stop {joined}",
                f"  docker rm {joined}",
            ]
        )
        paragraphs.append("\n".join(lines))

    needed = required_host_ports(settings)
    claimed: dict[str, list[tuple[str, str]]] = {}
    for port, label, env in needed:
        claimed.setdefault(port, []).append((label, env))
    duplicate_lines: list[str] = []
    for port, items in claimed.items():
        if len(items) < 2:
            continue
        labels = " and ".join(label for label, _env in items)
        variables = " and ".join(env for _label, env in items if env)
        duplicate_lines.append(
            f"Port {port} is set for both {labels}. Give them different ports ({variables}) and rerun ./install.sh."
        )
    if duplicate_lines:
        paragraphs.append("\n".join(duplicate_lines))

    busy = busy_host_ports(
        settings,
        use_vpn=use_vpn,
        cloudflare=cloudflare,
        containers=containers,
        listeners=listeners,
    )
    if busy:
        lines = ["These ports are already taken:"]
        seen_env: set[str] = set()
        hints: list[tuple[str, str]] = []
        fixed: list[str] = []
        for port, label, env, holder in busy:
            lines.append(f"  {port}  {label}  ({holder})")
            if env and env not in seen_env:
                seen_env.add(env)
                hints.append((env, port))
            elif not env and port not in fixed:
                fixed.append(port)
        lines.append("")
        if hints:
            lines.append("Pick a free port and rerun. Set it in .env, or put it in front of the command:")
            lines.append("")
            taken = set(listeners) | {port for port, _label, _env in needed}
            for env, port in hints:
                example = _example_free_port(taken, avoid=port)
                lines.append(f"  {env}={example} ./install.sh")
                taken.add(example)
            if any(port == "8080" for _env, port in hints):
                lines.append("")
                lines.append("qBittorrent uses 8080 unless QBIT_PORT says otherwise. A lot of other programs use 8080 too.")
        if fixed:
            shown = " and ".join(fixed)
            lines.append(
                f"Port {shown} is the download port. It cannot be moved. "
                "Stop the program using it, then rerun ./install.sh."
            )
        paragraphs.append("\n".join(lines).rstrip())

    if not paragraphs:
        return ""
    return "The apps cannot start yet.\n\n" + "\n\n".join(paragraphs)


def _example_free_port(taken: set[str], avoid: str) -> str:
    for candidate in ("8090", "8081", "18080", "8888"):
        if candidate != avoid and candidate not in taken:
            return candidate
    return "18080"


def collect_start_blockers(
    settings: Settings, use_vpn: bool, cloudflare: bool
) -> tuple[str, list[tuple[str, str, str, str]], dict[str, str]]:
    try:
        command = docker_command()
    except SetupError:
        return "", [], {}
    result = subprocess.run(
        command
        + [
            "ps",
            "-a",
            "--format",
            '{{.Names}}\t{{.Label "com.docker.compose.project"}}\t{{.Ports}}',
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return "", [], {}
    listeners: dict[str, str] = {}
    if shutil.which("ss"):
        probed = subprocess.run(["ss", "-H", "-lntup"], check=False, capture_output=True, text=True)
        listeners.update(parse_ss_listeners(probed.stdout))
    for name, project, ports in parse_docker_ps(result.stdout):
        if project == STACK_PROJECT:
            continue
        for port in parse_published_ports(ports):
            listeners[port] = f"container {name}"
    records = parse_docker_ps(result.stdout)
    return (
        describe_start_blockers(
            settings,
            use_vpn=use_vpn,
            cloudflare=cloudflare,
            containers=records,
            listeners=listeners,
        ),
        busy_host_ports(
            settings,
            use_vpn=use_vpn,
            cloudflare=cloudflare,
            containers=records,
            listeners=listeners,
        ),
        listeners,
    )


def classify_install(
    config_dir: Path,
    containers: Iterable[str],
    *,
    use_vpn: bool,
    env_exists: bool,
) -> tuple[list[str], list[str]]:
    """Split the stack into what is already on disk and what still needs installing."""
    names = {item.strip().lower() for item in containers}
    present: list[str] = []
    missing: list[str] = []
    if env_exists:
        present.append("Saved settings (.env)")
    for folder, label in APP_PARTS:
        if folder == "gluetun" and not use_vpn:
            continue
        if (config_dir / folder).exists() or folder in names:
            present.append(label)
        else:
            missing.append(label)
    return present, missing


def list_container_names() -> list[str]:
    try:
        command = docker_command()
    except SetupError:
        return []
    result = subprocess.run(
        command
        + [
            "ps",
            "-a",
            "--filter",
            f"label=com.docker.compose.project={STACK_PROJECT}",
            "--format",
            "{{.Names}}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def review_existing(settings: Settings, assume_yes: bool) -> bool:
    """Ask before changing config that is already here. Missing apps are still installed."""
    config_dir = Path(settings.config_dir)
    if not config_dir.is_absolute():
        config_dir = ROOT / config_dir
    present, missing = classify_install(
        config_dir,
        list_container_names(),
        use_vpn=settings.vpn_enabled,
        env_exists=ENV_PATH.exists(),
    )
    if not present:
        print("Installing Jellyfin, Seerr, Radarr, Sonarr, Bazarr, Prowlarr, qBittorrent, and FlareSolverr.")
        return True
    print("Already on this computer:")
    for item in present:
        print(f"  {item}")
    if missing:
        print("Still to install:")
        for item in missing:
            print(f"  {item}")
    return confirm(
        "Check the existing config and repair anything that is disconnected",
        default=True,
        assume_yes=assume_yes,
    )


def install(
    assume_yes: bool,
    no_vpn: bool,
    configure_only: bool,
    remote: str | None = None,
    save_credentials: bool | None = None,
    max_quality: str | None = None,
    subtitles: str | None = None,
    update: bool = False,
) -> None:
    settings, extras = collect_settings(
        assume_yes=assume_yes, no_vpn=no_vpn, remote=remote, max_quality=max_quality, subtitles=subtitles
    )
    repair = review_existing(settings, assume_yes=assume_yes)
    write_env_file(ENV_PATH, settings, extras)
    require_cloudflare_credentials(settings)
    remote_note = ""
    cloudflare_error = ""
    local_tunnel = False
    try:
        if settings.remote_access == "cloudflare" and settings.cloudflare_api_token:
            print("Setting up the Cloudflare tunnel...")
            remote_note = provision_cloudflare(settings)
        elif settings.remote_access == "cloudflare" and settings.cloudflare_tunnel_token:
            remote_note = tunnel_token_note(settings)
        elif settings.remote_access == "cloudflare" and cloudflared_cert() is not None:
            print("Using the Cloudflare login already on this computer...")
            remote_note = provision_local_cloudflare(settings)
            local_tunnel = True
    except SetupError as error:
        cloudflare_error = str(error)
        remote_note = cloudflare_error
        local_tunnel = False
    finally:
        write_env_file(ENV_PATH, settings, extras)
    gluetun_names = [key.removeprefix("GLUETUN_") for key in extras]
    use_tunnel = settings.remote_access == "cloudflare" and bool(settings.cloudflare_tunnel_token)
    if not configure_only:
        while True:
            blocked, busy, listeners = collect_start_blockers(
                settings, settings.vpn_enabled, use_tunnel or local_tunnel
            )
            if not blocked:
                break
            if resolve_busy_ports(settings, busy, listeners, assume_yes=assume_yes):
                write_env_file(ENV_PATH, settings, extras)
                continue
            raise SetupError(blocked)
    prepare_directories(settings)
    before_tags = running_image_tags() if update and not configure_only else {}
    (ROOT / "docker-compose.yml").write_text(
        render_compose(True, gluetun_names, cloudflare=use_tunnel, cloudflare_local=local_tunnel),
        encoding="utf-8",
    )
    (ROOT / "docker-compose.novpn.yml").write_text(
        render_compose(False, cloudflare=use_tunnel, cloudflare_local=local_tunnel),
        encoding="utf-8",
    )
    if update and not configure_only:
        after_tags = effective_image_tags(in_use_image_tags(settings.vpn_enabled), merged_env())
        changes = describe_version_changes(before_tags, after_tags)
        print("Version changes:" if changes else "No pinned version changed. Checking for newer builds of the same tags...")
        for line in changes:
            print(line)
        print("Downloading images...")
        compose_pull(settings.vpn_enabled)
    if not configure_only:
        print("Starting containers..." if repair else "Starting anything that is not running yet...")
        compose_up(settings.vpn_enabled)
    elif use_tunnel or local_tunnel:
        print("Starting the Cloudflare tunnel...")
        compose_up(settings.vpn_enabled, services=["cloudflared"])
    configurator = StackConfigurator(
        settings,
        restarter=lambda service: restart_service(service, settings.vpn_enabled),
    )
    if repair:
        while True:
            try:
                configurator.configure()
                break
            except SetupError as error:
                print(f"error: {error}", file=sys.stderr)
                if assume_yes or not can_prompt():
                    raise
                print()
                print("The accounts were not finished.")
                if not confirm("Set a new admin password and try the account setup again", default=True):
                    raise
                settings.admin_password = prompt_admin_password("", assume_yes=False)
                write_env_file(ENV_PATH, settings, extras)
                conf_path = configurator.config_dir / "qbittorrent" / "qBittorrent" / "qBittorrent.conf"
                if conf_path.exists():
                    refresh_qbittorrent_account(conf_path, settings.admin_user, settings.admin_password)
    else:
        print("Left the existing app settings in place.")
        print("Answer yes to the check next time when you want those accounts linked.")
    if settings.remote_access == "forward":
        print("Opening Jellyfin and Requests on the router...")
        remote_note = forward_ports(settings)
        write_env_file(ENV_PATH, settings, extras)
    elif settings.remote_access == "tailscale":
        print("Connecting Tailscale...")
        remote_note = setup_tailscale(settings)
        write_env_file(ENV_PATH, settings, extras)
    elif settings.remote_access == "lan":
        print("Opening Jellyfin and Seerr on the home network...")
        remote_note = setup_lan(settings)
        write_env_file(ENV_PATH, settings, extras)
    if repair and (settings.public_jellyfin_url or settings.public_seerr_url):
        try:
            configurator.publish_remote_urls()
        except SetupError as error:
            remote_note += (
                f"\n\nSeerr did not save the public address ({error}). "
                "Jellyfin can still use the address above. Rerun ./install.sh once Seerr is up."
            )
    print()
    save_file = save_credentials is not False
    if repair:
        if save_credentials is None:
            save_file = confirm(
                "Save the login to credentials.txt? It holds the password in plain text",
                default=True,
                assume_yes=assume_yes,
            )
        show_credentials(settings, configurator.api_keys, remote_note, save=save_file)
    elif CREDENTIALS_PATH.exists():
        print(CREDENTIALS_PATH.read_text(encoding="utf-8"))
        print(f"Saved to {CREDENTIALS_PATH}")
        if remote_note.strip():
            print(remote_note.strip())
    else:
        print("Accounts were not created. Rerun the command and answer yes to the config check.")
        if remote_note.strip():
            print(remote_note.strip())
    guide = build_lan_access_guide(settings)
    print()
    print(guide)
    if save_file and CREDENTIALS_PATH.exists():
        current = CREDENTIALS_PATH.read_text(encoding="utf-8")
        if "Home network address" not in current:
            write_private_file(CREDENTIALS_PATH, current.rstrip() + "\n\n" + guide + "\n")
    if cloudflare_error:
        raise SetupError(cloudflare_error)
    if use_tunnel or local_tunnel:
        wait_for_cloudflared(settings)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="install.sh",
        description="Install and configure the automated Jellyfin stack.",
    )
    parser.add_argument("--yes", action="store_true", help="Accept defaults and environment variables without prompting.")
    parser.add_argument("--no-vpn", action="store_true", help="Do not route downloads through Gluetun.")
    parser.add_argument(
        "--remote",
        help="Where to watch: lan (this Wi-Fi), cloudflare, forward, tailscale, or local. Asked when omitted.",
    )
    parser.add_argument(
        "--no-credentials-file",
        action="store_true",
        help="Do not save the login to credentials.txt. It is printed once instead.",
    )
    parser.add_argument(
        "--max-quality",
        choices=["1080", "2160"],
        help="Highest quality Sonarr and Radarr may grab. Default 1080. 2160 allows 4K.",
    )
    parser.add_argument(
        "--update",
        action="store_true",
        help="Get the newest installer, download newer images, and restart what changed. Keeps settings and media.",
    )
    parser.add_argument(
        "--subtitles",
        metavar="CODES",
        help="Subtitle languages for Bazarr, two-letter codes in order of preference, such as ro,en. Default en.",
    )
    parser.add_argument("--configure-only", action="store_true", help="Skip docker compose and only configure running apps.")
    parser.add_argument("--render-only", action="store_true", help="Write compose files and exit.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the install plan. Do not install Docker, pull images, or download media.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.dry_run:
            script = ROOT / "script.sh"
            subprocess.run(["bash", str(script)], check=True)
            print("Dry run finished. No packages, images, or media were downloaded.")
            return 0
        if args.render_only:
            (ROOT / "docker-compose.yml").write_text(render_compose(True), encoding="utf-8")
            (ROOT / "docker-compose.novpn.yml").write_text(render_compose(False), encoding="utf-8")
            return 0
        install(
            assume_yes=args.yes,
            no_vpn=args.no_vpn,
            configure_only=args.configure_only,
            remote=args.remote,
            save_credentials=False if args.no_credentials_file else None,
            max_quality=args.max_quality,
            subtitles=args.subtitles,
            update=args.update,
        )
    except SetupError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        hint = ""
        if "compose" in error.cmd:
            hint = (
                "\n\nDocker did not start the containers. Read the Docker lines above.\n"
                "If they say the port is already in use, change that port in .env and rerun ./install.sh.\n"
                "If they say permission denied, rerun ./install.sh so it can use sudo for Docker."
            )
        print(f"error: command failed ({error.returncode}): {' '.join(error.cmd)}{hint}", file=sys.stderr)
        return error.returncode or 1
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
