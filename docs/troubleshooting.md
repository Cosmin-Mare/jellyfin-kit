# Troubleshooting

[← Back to the README](../README.md)

When the install stops, it prints what went wrong and the command to run next. Rerunning is always safe: it keeps your password, settings, and library.

## Check the whole install

```bash
cd ~/jellyfin-kit && python3 tests/install/smoke.py
```

It signs in to every program and checks that each is linked to the others. It changes nothing. Each line says `ok` or `FAIL` and what was expected. It is the same check the [install tests](testing.md) run.

## Common messages

| Message | What to do |
| --- | --- |
| The VPN login is missing | Pass `OPENVPN_USER` and `OPENVPN_PASSWORD` (or the WireGuard values), or rerun with `--no-vpn`. |
| Docker is not installed (Mac, Windows) | Install [Docker Desktop](https://docs.docker.com/desktop/), start it, and rerun. On Windows, run the command in WSL's Ubuntu terminal, with WSL integration on in Docker Desktop. |
| Docker is installed, but the daemon did not start | Linux: `sudo systemctl start docker`, then rerun. Mac or Windows: open Docker Desktop and rerun. |
| This step needs root | The command needs `sudo` to install packages. Install sudo, or rerun as root. |
| A port is already taken | It names the program using the port and offers a free one. Press Enter to use it, or type 2 to stop. With `--yes` it prints a free port, such as `QBIT_PORT=8090`, and stops: put that line in `.env` and rerun. Port 6881 is for downloads and cannot be moved: stop the other program. |
| A container named `jellyfin` (or another program) is already running from another setup | Stop and remove that container, then rerun. Its folders stay where they are. This installer starts its own copies. Reusing an existing Jellyfin or qBittorrent is not supported yet. |
| The Python this system installs is older than 3.9 | Install a newer Python (for example `python3.11` from your distribution), and rerun. |
| Bazarr does not know the subtitle language code | Use two-letter codes, such as `ro,en`, in `SUBTITLE_LANGUAGES` in `.env`, and rerun. |
| qBittorrent refused the admin password | It is shorter than 6 characters. Rerun; the install asks for a new one. |

## Read a program's log

```bash
docker logs --tail 100 sonarr
```

The names are `jellyfin`, `seerr`, `radarr`, `sonarr`, `bazarr`, `prowlarr`, `qbittorrent`, `flaresolverr`, `gluetun` (with the VPN), and `cloudflared` (with a Cloudflare tunnel). `docker ps` shows which are running.

## A request does not download

1. In Radarr or Sonarr, open the title and click **Search** (magnifying glass), then **Interactive Search** to see every release and why it was rejected.
2. "No results" means no indexer has it, or the indexers are not reaching Radarr and Sonarr. Check **Settings → Indexers** in Radarr: the Prowlarr indexers should be listed. If not, click **Sync App Indexers** on Prowlarr's Indexers page.
3. Results that are all rejected point at the quality profile (1080p cap, or 4K) or a language custom format.
4. A download that never starts in qBittorrent, with the VPN on, usually means the VPN is not connected: `docker logs --tail 50 gluetun`.

## An indexer test fails with "blocked by CloudFlare"

Add the tag `flaresolverr` to that indexer in Prowlarr. See [A site that shows a browser check](indexers.md#a-site-that-shows-a-browser-check).

## Subtitles do not appear

In Bazarr, **Wanted** lists what is still missing. **Search All** starts a search now. If nothing is found, the free providers do not have that title in your language: add an OpenSubtitles.com account. See [Subtitles and languages](subtitles-and-languages.md).

## Still stuck

Open an issue at https://github.com/Cosmin-Mare/jellyfin-kit/issues with the last 30 lines the install printed, the output of `python3 tests/install/smoke.py`, and your system (for example "Ubuntu 24.04 on a mini PC"). Leave out passwords and API keys.
