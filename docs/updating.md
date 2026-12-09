# Updating

[← Back to the README](../README.md)

## Update everything

```bash
cd ~/jellyfin-kit
./install.sh --update
```

That one command:

1. Downloads the newest copy of this installer into `~/jellyfin-kit`. Your `.env`, `credentials.txt`, `config/`, `media/`, and `downloads/` are left as they are.
2. Prints which programs move to a new version, for example `Prowlarr: 2.6.5 -> 2.7.0`.
3. Downloads the new images, and also a newer build of any version you set to `latest`.
4. Restarts only the programs whose image changed.
5. Checks the accounts and links again, as a normal run does.

Your library, watch history, requests, and settings stay. Add `--yes` to skip the questions.

If `~/jellyfin-kit` is a `git clone` of this repository, the installer does not overwrite it. Run `git pull` first, then `./install.sh --update`.

## Why the versions are fixed

Each program runs at the version this installer was tested against, not "whatever is newest today". The installer talks to each program's API to link them, and a new major release can change that API. With fixed versions, an install made next month behaves like one made today. The weekly [install test](testing.md) checks the fixed versions keep working, and newer tested versions arrive through `--update`.

The versions are in `IMAGE_TAGS` in `stacklib.py`, and in `docker-compose.yml`.

## Update one program, or hold one back

Set a version for that one program in `.env`, then run the update:

```bash
echo 'IMAGE_TAG_PROWLARR=2.7.0' >> .env
./install.sh --update
```

The names are `IMAGE_TAG_JELLYFIN`, `IMAGE_TAG_QBITTORRENT`, `IMAGE_TAG_PROWLARR`, `IMAGE_TAG_SONARR`, `IMAGE_TAG_RADARR`, `IMAGE_TAG_SEERR`, `IMAGE_TAG_BAZARR`, `IMAGE_TAG_FLARESOLVERR`, and `IMAGE_TAG_GLUETUN`. The available versions are on each image's page; for the linuxserver images, that is `https://github.com/linuxserver/docker-<name>/pkgs/container/<name>`.

`latest` follows the newest build. It has not been tested with this installer. `--update` pulls it again each time. Remove the line to go back to the version the installer ships.

The programs' own "update now" buttons do nothing in these images. That is on purpose: the image is the update.

## Back up first

A newer version migrates its database, and an older version usually cannot open it afterwards. Before a big jump, keep a copy of the settings:

```bash
cd ~/jellyfin-kit
docker compose down          # with the VPN off: docker compose -f docker-compose.novpn.yml down
tar czf ~/jellyfin-kit-backup-$(date +%F).tgz config .env
./install.sh --update
```

To go back, stop the stack, put the `config` folder from the backup in place, set the old `IMAGE_TAG_…` line in `.env`, and run `./install.sh`.

## Using Portainer or Dockge

The stack is plain Docker Compose with the project name `jellyfin`, so Portainer, Dockge, and `docker compose ls` all see it, and you can start, stop, and read logs there.

The installer rewrites `docker-compose.yml` on every run. A change made by editing that file, by hand or in one of those tools, is lost on the next update. Put ports, folders, and versions in `.env` instead; the installer keeps that file.
