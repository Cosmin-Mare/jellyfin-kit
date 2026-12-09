# Testing

[← Back to the README](../README.md)

The install tests run on every push and pull request, and every Monday on their own. The weekly run catches a distribution changing its packages, or a program's image changing under a fixed version, before a new user runs into it. The badge at the top of the README is the result of the last run. The workflow is [`.github/workflows/install-tests.yml`](../.github/workflows/install-tests.yml).

| Job | Where | What it proves |
| --- | --- | --- |
| Shell lint | Ubuntu | `shellcheck` finds no warnings in the scripts |
| Unit tests | Ubuntu and macOS, Python 3.9 and 3.13 | The configuration logic against fake versions of every program's API, `--dry-run`, and that the committed compose files match what the installer writes |
| No Docker | macOS | Without Docker, the install stops and says to install Docker Desktop |
| Bootstrap | Debian 12 and 13, Ubuntu 22.04 and 24.04, Fedora 42, Rocky 9, Alma 9, Arch, openSUSE Tumbleweed, Alpine | From a bare container, as root, with no Python and no sudo: `curl … \| bash` fetches the installer, installs Python with that system's package manager, and passes the unit tests on that Python |
| Bootstrap (WSL) | Windows, WSL 2 Ubuntu 24.04 | Unit tests, dry run, and compose files inside WSL |
| Full install from scratch | Debian 12, Ubuntu 24.04, Fedora 42 containers | The installer installs Docker itself, starts it without systemd, brings up every program, and links them. It starts from an older Bazarr; `--update` must report and apply the newer one, and a second run must change nothing. Then uninstall: the programs are gone, `media/` is kept. |
| Full install, update, uninstall | GitHub's Ubuntu 22.04, 24.04, and 24.04 ARM machines | Install, rerun, `--update`, then uninstall: the programs are gone, `media/` is kept |

After each full install, [`tests/install/smoke.py`](../tests/install/smoke.py) signs in to Jellyfin and qBittorrent, checks Sonarr's and Radarr's library folders and download client, Prowlarr's links to both and its tagged FlareSolverr proxy, that Seerr finished its setup, and that Bazarr is linked to Sonarr and Radarr with the chosen languages.

## What the tests cannot check

- **A VPN, a Cloudflare tunnel, router port forwarding, and Tailscale.** These need your own account or router. They are covered by unit tests against fake APIs, and by the instructions, not by a live run.
- **An indexer and a real download.** Adding an indexer is your choice and your account. The tests stop at "every program is linked and ready to search".
- **Docker Desktop on macOS and Windows.** GitHub's machines cannot run it, so the full install is checked on Linux only.

## Run them yourself

The unit tests need only Python 3.9 or newer:

```bash
python3 -m unittest discover -s tests
```

A bootstrap or full run needs Docker. From the repository folder:

```bash
docker run --rm -v "$PWD":/src:ro debian:12 sh /src/tests/install/in-container.sh bootstrap
docker run --rm --privileged -v /var/lib/docker -v "$PWD":/src:ro debian:12 sh /src/tests/install/in-container.sh full
```

Replace `debian:12` with any image from the table. The full run downloads every program's image inside the container, about 3 GB, and takes 5 to 15 minutes. On an Apple silicon Mac, `archlinux:latest` needs `--platform linux/amd64`, and pacman's sandbox does not work under that emulation, so Arch is best checked on an x86 machine or in CI.
