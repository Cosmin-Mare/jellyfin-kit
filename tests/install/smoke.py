#!/usr/bin/env python3
"""Check a finished install: every program answers, signs in, and is linked to the others.

    python3 tests/install/smoke.py [path-to-install]

It reads .env and the API keys from config/, the same way the installer does,
and talks to each program on 127.0.0.1. Nothing is changed. Exit 0 means every
check passed; each failure is printed with what was expected.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

KIT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parents[2]).resolve()
sys.path.insert(0, str(KIT))

import stacklib  # noqa: E402

env = stacklib.load_env_file(KIT / ".env")
settings = stacklib.Settings.from_mapping(env)
config = (KIT / settings.config_dir).resolve()
base = "http://127.0.0.1"
failures: list[str] = []


def check(name: str, test: Callable[[], Any]) -> None:
    try:
        result = test()
    except Exception as error:  # report every failure, then exit non-zero
        failures.append(f"{name}: {error}")
        print(f"FAIL  {name}: {error}")
        return
    if result is False:
        failures.append(name)
        print(f"FAIL  {name}")
    else:
        print(f"ok    {name}")


def servarr(name: str, port: str) -> stacklib.ApiClient:
    client = stacklib.ApiClient(f"{base}:{port}")
    client.headers["X-Api-Key"] = stacklib.read_api_key(config / name / "config.xml")
    return client


def jellyfin() -> None:
    client = stacklib.ApiClient(f"{base}:{settings.jellyfin_port}")
    auth = 'MediaBrowser Client="smoke", Device="ci", DeviceId="smoke", Version="1.0"'
    _, session = client.request(
        "POST",
        "/Users/AuthenticateByName",
        json_body={"Username": settings.admin_user, "Pw": settings.admin_password},
        headers={"Authorization": auth, "X-Emby-Authorization": auth},
    )
    token = session["AccessToken"]
    # Current Jellyfin wants the token inside the Authorization header, not X-Emby-Token alone.
    signed = f'{auth}, Token="{token}"'
    _, folders = client.request("GET", "/Library/VirtualFolders", headers={"Authorization": signed})
    names = sorted(item["Name"] for item in folders)
    assert names == ["Movies", "TV"], f"libraries are {names}"


def qbittorrent() -> None:
    url = f"{base}:{settings.qbit_port}"
    client = stacklib.ApiClient(url)
    client.headers["Referer"] = url + "/"
    status, body = client.request(
        "POST",
        "/api/v2/auth/login",
        form={"username": settings.admin_user, "password": settings.admin_password},
        expected=(200, 204),
    )
    assert status == 204 or str(body).startswith("Ok"), f"login answered {status} {body!r}"
    _, prefs = client.request("GET", "/api/v2/app/preferences")
    assert prefs["save_path"].rstrip("/") == "/downloads/completed", prefs["save_path"]


def linked(name: str, port: str, root: str) -> None:
    client = servarr(name, port)
    _, roots = client.request("GET", "/api/v3/rootfolder")
    assert root in [item["path"].rstrip("/") for item in roots], f"root folders {roots}"
    _, clients = client.request("GET", "/api/v3/downloadclient")
    assert any(item["implementation"] == "QBittorrent" for item in clients), "no qBittorrent download client"


def prowlarr() -> None:
    client = servarr("prowlarr", settings.prowlarr_port)
    _, apps = client.request("GET", "/api/v1/applications")
    names = sorted(item["name"] for item in apps)
    assert names == ["Radarr", "Sonarr"], f"applications are {names}"
    # Prowlarr only uses a proxy for indexers that share its tag.
    _, tags = client.request("GET", "/api/v1/tag")
    tag_ids = [tag["id"] for tag in tags if tag["label"] == stacklib.FLARESOLVERR_TAG]
    assert tag_ids, "no flaresolverr tag"
    _, proxies = client.request("GET", "/api/v1/indexerProxy")
    flaresolverr = [item for item in proxies if item["implementation"] == "FlareSolverr"]
    assert flaresolverr and tag_ids[0] in flaresolverr[0]["tags"], "FlareSolverr proxy is not tagged"


def seerr() -> None:
    _, public = stacklib.ApiClient(f"{base}:{settings.seerr_port}").request("GET", "/api/v1/settings/public")
    assert public.get("initialized") is True, "Seerr setup is not finished"


def bazarr() -> None:
    client = stacklib.ApiClient(f"{base}:{settings.bazarr_port}")
    client.headers["X-API-KEY"] = stacklib.read_bazarr_api_key(config / "bazarr" / "config" / "config.yaml")
    _, current = client.request("GET", "/api/system/settings")
    assert current["general"]["use_sonarr"] is True, "Sonarr is not on"
    assert current["general"]["use_radarr"] is True, "Radarr is not on"
    assert current["sonarr"]["apikey"] == stacklib.read_api_key(config / "sonarr" / "config.xml"), "wrong Sonarr key"
    assert current["auth"]["username"] == settings.admin_user, "admin login not set"
    login = stacklib.ApiClient(f"{base}:{settings.bazarr_port}")
    login.request(
        "POST",
        "/api/system/account",
        form={"action": "login", "username": settings.admin_user, "password": settings.admin_password},
        expected=(204,),
    )
    _, profiles = client.request("GET", "/api/system/languages/profiles")
    ours = [item for item in profiles if item["name"] == stacklib.BAZARR_PROFILE_NAME]
    assert ours, "language profile missing"
    wanted = stacklib.parse_subtitle_languages(settings.subtitle_languages)
    assert [item["language"] for item in ours[0]["items"]] == wanted, ours[0]["items"]


print(f"Checking the install in {KIT}")
check("Jellyfin signs in and has Movies and TV", jellyfin)
check("qBittorrent signs in and saves to /downloads/completed", qbittorrent)
check("Sonarr has /tv and qBittorrent", lambda: linked("sonarr", settings.sonarr_port, "/tv"))
check("Radarr has /movies and qBittorrent", lambda: linked("radarr", settings.radarr_port, "/movies"))
check("Prowlarr is linked to Sonarr and Radarr, with a tagged FlareSolverr", prowlarr)
check("Seerr is set up", seerr)
check("Bazarr is linked to Sonarr and Radarr with the language profile", bazarr)

if failures:
    print(f"\n{len(failures)} check(s) failed.")
    sys.exit(1)
print("\nAll checks passed.")
