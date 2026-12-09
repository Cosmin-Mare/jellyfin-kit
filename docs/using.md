# Request, watch, and day to day

[← Back to the README](../README.md)

## Request a film and play it

You need at least one indexer first. See [Tell it where to search](indexers.md).

1. Open Seerr at http://127.0.0.1:5055 and sign in with the admin login.
2. Search for the film, open the match, and click **Request**.
3. Radarr (http://127.0.0.1:7878) searches your indexers, and qBittorrent (http://127.0.0.1:8080) downloads the best match.
4. When it finishes, Radarr renames the film and files it in `media/movies`. Bazarr adds subtitles.
5. Open Jellyfin at http://127.0.0.1:8096. The film is in **Movies**.

A series works the same way. Seerr hands it to Sonarr (http://127.0.0.1:8989), and episodes land in `media/tv`. New episodes are fetched as they air, for as long as the series is monitored.

A good first test is a public-domain film, such as *A Trip to the Moon* (1902).

## Let family and friends request

In Jellyfin, **Dashboard → Users → +** creates a login for each person. In Seerr, **Users → Import Jellyfin Users** brings them over, and each can then request on their own. In Seerr's settings you can make some users' requests wait for your approval.

## Films you already have

Copy films into `media/movies` and series into `media/tv`. In Jellyfin, open that library's menu and choose **Scan library**.

To let Radarr manage films that were already there (rename them, upgrade them, not download a second copy), open Radarr and choose **Movies → Import Existing Movies**. Sonarr has the same import for `media/tv`.

## Where things are

| Folder in `~/jellyfin-kit` | What is in it |
| --- | --- |
| `media/movies`, `media/tv` | Your library. Jellyfin plays from here. |
| `downloads/incomplete` | Downloads in progress |
| `downloads/completed` | Finished downloads. Radarr and Sonarr copy from here into `media/`. Remove a torrent in qBittorrent when you no longer want to share it, to free the space. |
| `config/<program>` | Each program's settings and database. Back this up. |
| `.env` | The installer's settings, including the admin password |
| `credentials.txt` | The login and API keys, if you chose to save it |

An older qBittorrent sometimes saved into `downloads/complete` (no `d`). Those files stay put. Move them into `completed` to have them imported.

## Repair, stop, start

Run the install again to repair the links between the programs. It keeps the password in `.env` and asks before changing settings that are already there:

```bash
cd ~/jellyfin-kit && ./install.sh
```

`./install.sh --configure-only` leaves the containers alone and only redoes the accounts and links.

Stop everything, keeping all files:

```bash
cd ~/jellyfin-kit && docker compose down
```

With the VPN off, the file is `docker-compose.novpn.yml`: `docker compose -f docker-compose.novpn.yml down`. Start again with `./install.sh`, or with `docker compose up -d` (adding the same `-f` without the VPN). The programs also start on their own when the computer restarts.

## Remove it

```bash
bash ~/jellyfin-kit/uninstall.sh
```

It stops the programs and deletes their settings and unfinished downloads. It asks before deleting the films and series in `media/`, and before uninstalling Docker or Tailscale, which other programs on the computer may use.

```bash
bash ~/jellyfin-kit/uninstall.sh --yes --media
```

That also deletes `media/`. Add `--docker` or `--tailscale` only to remove those from the whole computer.
