# Install

[← Back to the README](../README.md)

## What you need

A computer that can stay on, such as a home PC, a mini PC, a NAS that runs Docker, or a small Linux server. It needs room for the films you keep. A 1080p film is usually 2 to 15 GB.

| System | What the command does | Checked by the install tests |
| --- | --- | --- |
| Ubuntu 22.04, 24.04 | Installs Python and Docker when missing, then everything else | Full install, update, and uninstall on x86 and ARM. Full install from a bare container. |
| Debian 12, 13 | Same | Full install from a bare container (12). Bootstrap (both). |
| Fedora 42 | Same | Full install from a bare container. Bootstrap. |
| Rocky Linux 9, AlmaLinux 9 | Same | Bootstrap |
| Arch Linux | Same, with Arch's own `docker` package | Bootstrap |
| openSUSE Tumbleweed | Same, with openSUSE's own `docker` package | Bootstrap |
| Alpine | Same, with Alpine's `docker` package. Run `apk add bash curl` first. | Bootstrap |
| macOS | Install [Docker Desktop](https://docs.docker.com/desktop/) and start it first | Unit tests, dry run, and the "Docker is missing" message |
| Windows | Use WSL 2 with Ubuntu, and Docker Desktop with WSL integration turned on. Run the command in the Ubuntu terminal. | Unit tests and dry run inside WSL |

**Bootstrap** means: a fresh container, as root, with no Python and no sudo. The test runs `curl … | bash`, the installer downloads itself, installs Python with that system's package manager, and passes its own tests there. **Full install** runs the real install and then checks that every program signs in and is linked to the others. See [Testing](testing.md).

The command runs as your normal user and uses `sudo` when it has to change the system. Running it as root also works, with or without `sudo` installed.

## Run it

```bash
curl -fsSL https://raw.githubusercontent.com/Cosmin-Mare/jellyfin-kit/main/install.sh | bash
```

The files land in `~/jellyfin-kit`. Your movies, settings, and password stay there when you run the command again.

You can read every step first. `--dry-run` prints the plan and installs nothing:

```bash
curl -fsSL https://raw.githubusercontent.com/Cosmin-Mare/jellyfin-kit/main/install.sh | bash -s -- --dry-run
```

## The questions

Press Enter to keep the suggested answer. It first asks for the admin username, the media and download folders, and the timezone. The suggestions are fine for most people. Then:

1. **Admin password.** One login for every program. At least 6 characters, because qBittorrent refuses anything shorter. Press Enter to keep the one it made up.
2. **4K.** No by default. 4K files are 3 to 8 times bigger, and many TVs and phones have to convert them while playing.
3. **Subtitle languages.** Two-letter codes in order of preference, such as `ro,en`. Bazarr looks for the first, then the next. See [Subtitles and languages](subtitles-and-languages.md).
4. **A VPN.** Only if you already have a VPN account and want downloads to leave through it. Answer **n** to use your normal connection.
5. **Where you watch.** At home on this Wi-Fi, or away from home as well. See [Watching away from home](remote-access.md).
6. **Save the login to `credentials.txt`?** Yes by default. That file holds the password in plain text, readable only by your user. Answer no and copy the login into a password manager when it is printed.

When it finishes, it prints the login and the address of each program.

## Skip the questions

```bash
curl -fsSL https://raw.githubusercontent.com/Cosmin-Mare/jellyfin-kit/main/install.sh | bash -s -- --yes --no-vpn
```

`--yes` takes every default and anything set in the environment or in `.env`. Flags go after `bash -s --`. From `~/jellyfin-kit`, the same flags go after `./install.sh`.

| Flag | What it does |
| --- | --- |
| `--yes` | No questions. Defaults, plus what is in `.env` and the environment. |
| `--no-vpn` | Downloads use your normal connection. |
| `--remote lan\|local\|cloudflare\|forward\|tailscale` | Where you watch. See [Watching away from home](remote-access.md). |
| `--subtitles ro,en` | Subtitle languages for Bazarr, in order of preference. |
| `--max-quality 1080\|2160` | Highest quality Sonarr and Radarr download. `2160` allows 4K. |
| `--no-credentials-file` | Print the login once and do not write `credentials.txt`. |
| `--update` | Get the newest installer and newer program versions. See [Updating](updating.md). |
| `--configure-only` | Leave the containers alone and only redo the accounts and links. |
| `--render-only` | Write `docker-compose.yml` and `docker-compose.novpn.yml`, then stop. |
| `--dry-run` | Print the plan. Install nothing. |

## A VPN

With a VPN, qBittorrent, Prowlarr, and FlareSolverr reach the internet through [Gluetun](https://github.com/qdm12/gluetun). Jellyfin, Seerr, Sonarr, Radarr, and Bazarr stay on your normal network.

With an OpenVPN login:

```bash
curl -fsSL https://raw.githubusercontent.com/Cosmin-Mare/jellyfin-kit/main/install.sh | \
  OPENVPN_USER='your-vpn-user' OPENVPN_PASSWORD='your-vpn-password' bash -s -- --yes
```

With WireGuard:

```bash
curl -fsSL https://raw.githubusercontent.com/Cosmin-Mare/jellyfin-kit/main/install.sh | \
  VPN_TYPE=wireguard WIREGUARD_PRIVATE_KEY='...' WIREGUARD_ADDRESSES='10.x.x.x/32' bash -s -- --yes
```

Pick the provider with `VPN_SERVICE_PROVIDER`, for example `VPN_SERVICE_PROVIDER=mullvad`. The names and extra settings are in the [Gluetun wiki](https://github.com/qdm12/gluetun-wiki/tree/main/setup/providers). An extra setting takes a `GLUETUN_` prefix: `GLUETUN_SERVER_COUNTRIES=Netherlands` becomes `SERVER_COUNTRIES` inside the container.

The command cannot open a VPN account for you. Prices are what those companies listed in autumn 2026. A low monthly figure usually means paying for a year or two up front.

| Account | Gluetun name | Torrent traffic | Data | Price |
| --- | --- | --- | --- | --- |
| Privado, free | `privado` | Allowed | 10 GB a month | Free |
| Proton VPN, free | `protonvpn` | Blocked on the free servers | No cap | Free |
| Windscribe, free | `windscribe` | Stalls on the free servers in recent tests | 2 GB, or 10 GB after you confirm the email | Free |
| Mullvad | `mullvad` | Allowed | No cap. Five devices at once. | €5 a month, no yearly lock-in |
| IVPN Standard | `ivpn` | Allowed | No monthly cap on the plan | $6 a month |
| Proton VPN Plus | `protonvpn` | Allowed | No monthly cap on the plan | $9.99 a month, or $3.49 a month if you pay two years at once |
| Privado, paid | `privado` | Allowed | The 10 GB cap is lifted | About $11 a month |

Privado's free plan allows torrent traffic without a bill. 10 GB is about one film. Proton's free plan is selected with `GLUETUN_FREE_ONLY=on`. Mullvad dropped OpenVPN in January 2026, so use the WireGuard command. Privado uses OpenVPN.

## Settings in `.env`

The installer writes `.env` in `~/jellyfin-kit` and reads it again on every run. You can also create it before the first run. `.env.example` lists every setting with a comment. The ones people change most:

| Setting | Default | Meaning |
| --- | --- | --- |
| `ADMIN_USER`, `ADMIN_PASSWORD` | `admin`, generated | The one login for every program |
| `MEDIA_DIR` | `./media` | Where films (`movies/`) and series (`tv/`) are kept |
| `DOWNLOAD_DIR` | `./downloads` | Where qBittorrent downloads |
| `CONFIG_DIR` | `./config` | Every program's settings and database |
| `TZ` | this computer's timezone | Times in logs and schedules |
| `SUBTITLE_LANGUAGES` | `en` | Bazarr's languages, in order |
| `MAX_QUALITY` | `1080` | `2160` allows 4K |
| `JELLYFIN_PORT`, `SEERR_PORT`, `QBIT_PORT`, … | 8096, 5055, 8080, … | The port each page opens on |
| `IMAGE_TAG_<PROGRAM>` | the tested version | Run another version of one program. See [Updating](updating.md). |

`.env` holds the admin password and any VPN login. It is readable only by your user, and git ignores it.

Media on another disk works the same way, for example `MEDIA_DIR=/mnt/storage/media` and `DOWNLOAD_DIR=/mnt/storage/downloads`. A finished download is copied into the library, not moved, while qBittorrent keeps sharing the original. Until you remove the torrent, that title takes twice the space.

## When the command stops early

It prints what went wrong and the command to run next. The common ones are in [Troubleshooting](troubleshooting.md).
