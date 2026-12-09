# Your own movie and TV library, one command

[![Install tests](https://github.com/Cosmin-Mare/jellyfin-kit/actions/workflows/install-tests.yml/badge.svg)](https://github.com/Cosmin-Mare/jellyfin-kit/actions/workflows/install-tests.yml)

![Installing the library, then opening the search page](docs/demo.gif)

This sets up a private streaming library on a computer you control. You search for a film or a series, click **Request**, and the computer finds it, downloads it, files it, and adds subtitles. Then you press play in a browser, a phone, or a TV app. The files stay on your machine.

One command installs the programs that do each job, gives them one shared login, and links them to each other. Doing that by hand means a dozen browser tabs of API keys and settings; here nothing is left to connect except the one thing only you can choose: [where to search](docs/indexers.md).

```bash
curl -fsSL https://raw.githubusercontent.com/Cosmin-Mare/jellyfin-kit/main/install.sh | bash
```

Read it before you run it: the code is in this repository, and `--dry-run` prints every step without installing anything.

Only download what you have the right to store.

## What you get

| What you do | Program | Address |
| --- | --- | --- |
| Watch | [Jellyfin](https://jellyfin.org) | http://127.0.0.1:8096 |
| Search and request | [Seerr](https://github.com/seerr-team/seerr) | http://127.0.0.1:5055 |
| The film shelf | [Radarr](https://radarr.video) | http://127.0.0.1:7878 |
| The TV shelf | [Sonarr](https://sonarr.tv) | http://127.0.0.1:8989 |
| Subtitles | [Bazarr](https://www.bazarr.media) | http://127.0.0.1:6767 |
| Where to search | [Prowlarr](https://prowlarr.com) | http://127.0.0.1:9696 |
| Download | [qBittorrent](https://www.qbittorrent.org) | http://127.0.0.1:8080 |

`127.0.0.1` means "this computer". From another device, use the address the install prints, such as `http://192.168.1.20:8096`.

In the background: **FlareSolverr** gets Prowlarr past sites that show a browser check, and, if you want it, **Gluetun** sends downloads through a VPN account you already have.

Everything runs in Docker, at versions that were tested together. Sign in to every page with the same login. The install prints it at the end.

## Three steps

1. **Install.** Run the command above. On Linux it also installs Python and Docker if they are missing. On a Mac or Windows PC, install [Docker Desktop](https://docs.docker.com/desktop/) first. It asks a few questions; Enter keeps each suggestion. → [Install](docs/install.md)
2. **Add an indexer.** In Prowlarr, pick a site from its list and fill in what it asks for. Sonarr and Radarr get it on their own. → [Tell it where to search](docs/indexers.md)
3. **Request and watch.** Search in Seerr, click Request, and play it in Jellyfin a little later. → [Request, watch, and day to day](docs/using.md)

## Guides

- [Install](docs/install.md): systems, questions, flags, VPN, and every `.env` setting
- [Tell it where to search](docs/indexers.md): adding public and private indexers in Prowlarr, and sites behind a browser check
- [Request, watch, and day to day](docs/using.md): family accounts, films you already have, folders, stop, start, uninstall
- [Subtitles and languages](docs/subtitles-and-languages.md): subtitle languages, preferring a dub, and which track plays
- [Watching away from home](docs/remote-access.md): home Wi-Fi, Cloudflare Tunnel, router port, or Tailscale, and TV apps
- [Updating](docs/updating.md): `./install.sh --update`, one program at a time, backups, Portainer and Dockge
- [Troubleshooting](docs/troubleshooting.md): what each message means, logs, and a health check
- [Testing](docs/testing.md): what is checked, on which systems, and how to run it yourself

## Tested on

Every push, and every Monday, the [install tests](docs/testing.md) run the installer on: Ubuntu 22.04 and 24.04 (x86 and ARM), Debian 12 and 13, Fedora 42, Rocky Linux 9, AlmaLinux 9, Arch Linux, openSUSE Tumbleweed, Alpine, macOS, and Windows with WSL. On Ubuntu, Debian, and Fedora that is a full install from a bare system, followed by a check that every program signs in and is linked to the others. The others are checked up to the point where Docker starts. The badge at the top shows the last result.

A VPN, a Cloudflare tunnel, a router, and Tailscale need your own accounts, so those paths are tested against fake APIs, not live.

## How this compares

- **Doing it by hand, or with a stack manager such as Dockge or Portainer.** You write or paste the compose file, then open each program and connect it to the others. This installer does the connecting. Its result is still a plain compose project, so those tools can manage it afterwards. See [Updating](docs/updating.md#using-portainer-or-dockge).
- **[YAMS](https://yams.media).** A larger, more complete media stack, with a guide that walks you through connecting the programs after it installs. Here the connecting is done for you, and the stack is smaller.
- **Swizzin.** A modular installer: pick apps from a list. This project is one fixed stack, run in Docker, and its job is to connect the pieces.
- **A hosted service, such as Stremio with a debrid account.** Nothing runs at home and nothing needs upkeep. You pay a subscription and depend on those services. Here, the library stays on your disk, nothing is billed monthly, and you choose the quality, including very large files.
- **[Bryce Hoehn's automated Jellyfin guide](https://github.com/bryce-hoehn/automated-jellyfin-guide)** ([Codeberg original](https://codeberg.org/bhoehn/automated-jellyfin-guide)). This setup follows it. The guide has you create each account by hand; here the command does it.

## Limits

- The installer expects to own the stack. An existing container named `jellyfin` or `qbittorrent` from another setup has to be removed first. Reusing a Jellyfin or qBittorrent you already have is not supported yet.
- Sonarr and Radarr stop at 1080p unless you allow 4K.
- A finished download is copied into the library, not moved, while qBittorrent keeps sharing it. It takes twice the space until you remove the torrent.
- Prowlarr has no indexer until you add one.
- The shelves, the subtitles, the indexers, and the downloader are never opened to the internet. Remote watching covers the player and the search page.

## Ideas, not promised

These came up as suggestions. None of them exists yet, and the order is not a commitment.

- A usenet downloader, such as SABnzbd, next to qBittorrent. It needs a usenet provider and a Newznab indexer, which you bring.
- Using an existing Jellyfin or qBittorrent instead of installing new ones.
- Optional extras behind a flag, so the default install stays small: Lidarr for music, Audiobookshelf, and others.

Open an [issue](https://github.com/Cosmin-Mare/jellyfin-kit/issues) to say what you would use, or send a pull request.

## License

The installer, the compose files, and these guides are [MIT licensed](LICENSE). Copyright 2026 Cosmin Mare.

The setup follows [Bryce Hoehn's automated Jellyfin guide](https://github.com/bryce-hoehn/automated-jellyfin-guide). That guide is a separate work and is not included here.

Jellyfin, Seerr, Radarr, Sonarr, Bazarr, Prowlarr, qBittorrent, FlareSolverr, Gluetun, and the other programs keep their own licenses. The command only downloads their images. It does not relicense them.
