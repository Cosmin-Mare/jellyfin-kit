# Watching away from home

[← Back to the README](../README.md)

The player starts on the computer that ran the command. The install asks where else you want to watch. Press Enter for the suggestion. It does not ask when you pass `--remote`, or with `--yes`, which stays on this computer until you choose.

To change your mind later, run the install again and answer the question, or pass one flag: `--remote lan`, `--remote cloudflare`, `--remote forward`, or `--remote tailscale`.

The shelves (Sonarr, Radarr), the indexers (Prowlarr), the subtitles (Bazarr), and the downloader (qBittorrent) are never opened to the internet in any of these choices. Only the player (Jellyfin) and the search page (Seerr) are.

## At home, on this Wi-Fi

```bash
./install.sh --remote lan
```

Phones, laptops, and TVs on the same network can open every page. That matters on an Ubuntu server, which has no desktop browser of its own. The install prints each address, usually starting with `192.168`, and the steps to keep that address from changing. The steps follow the router it recognises, such as Digi, Orange, Vodafone, TP-Link, or Asus. Nothing is opened to the internet, and a phone on mobile data cannot use these addresses.

## Away from home as well

A phone on mobile data, or a computer somewhere else, can open the player and the search page. Pick one way:

| Choice | Pick it when | What you get | If it cannot finish |
| --- | --- | --- | --- |
| Cloudflare Tunnel | You already have a domain on Cloudflare | `https://watch.example.com` | It names the missing token, domain, or DNS record, and the page to open |
| Open a port on the router | You can change the router, or it allows it automatically | `http://your-public-address:8096` | It prints the two ports to add by hand. If the router only has a carrier address, it sends you to Tailscale |
| Tailscale | You have no domain and cannot open a port | `http://100.x.x.x:8096` after the same login on both devices | It prints the sign-in link, or the install command, and you rerun |

Long films can fail on a free Cloudflare plan. If playback stops, pick the router or Tailscale.

### You have a domain on Cloudflare

The domain must already be Active in the [Cloudflare dashboard](https://dash.cloudflare.com). Nothing changes on the router.

1. Open https://dash.cloudflare.com/profile/api-tokens and choose **Create Token**, then **Create Custom Token**.
2. Add these permissions, and include your account and that domain:
   - Account / Cloudflare Tunnel / Edit
   - Zone / DNS / Edit
   - Zone / Zone / Read
3. Run:

```bash
CLOUDFLARE_API_TOKEN='paste-token' CLOUDFLARE_HOSTNAME='watch.example.com' ./install.sh --yes --remote cloudflare
```

The command creates a tunnel named `jellyfin`, points `watch.example.com` at Jellyfin, and points `requests.example.com` at Seerr. Open `https://watch.example.com`.

If this computer already logged in to Cloudflare with `cloudflared` (`~/.cloudflared/cert.pem`), skip the token and run `./install.sh --yes --remote cloudflare`. The command reads the domain from the tunnel config already on the computer. A hostname such as `ha.example.com` means the player becomes `watch.example.com` and requests become `requests.example.com`. Set `CLOUDFLARE_HOSTNAME` for a different name. Tunnels you already run for other programs are left alone.

`CLOUDFLARE_SEERR_HOSTNAME=off` keeps Seerr on this computer. To attach the names in the dashboard yourself, pass `CLOUDFLARE_TUNNEL_TOKEN` from the tunnel page instead. The service addresses to enter there are `http://jellyfin:8096` and `http://seerr:5055`.

| What happened | What you do |
| --- | --- |
| No token, and cloudflared has not logged in | It stops before Docker and prints the token page and the command to rerun. A password you already entered stays in `.env`. |
| Cloudflare rejected the token | Add the missing permission on the token page. The local server keeps running. Rerun the same command. |
| The domain is not on this account | Add the domain, wait until it says Active, and use the nameservers Cloudflare shows. Then rerun. |
| That hostname is already a DNS record of another type | Delete or rename it on the DNS page, then rerun. |
| The tunnel container did not connect | The local server is up at http://127.0.0.1:8096. Check that outbound TCP port 7844 is open, read `docker logs cloudflared`, then rerun. |

### You can open a port on the router

```bash
./install.sh --yes --remote forward
```

The command asks the router, over UPnP, to forward Jellyfin (`8096`) and Seerr (`5055`) to this computer. From a phone that is not on the Wi-Fi, open the address it prints.

If the router does not answer, the command prints the two TCP forwards to add by hand, the LAN address to aim them at, and this line in case a firewall on the computer blocks the ports:

```bash
sudo ufw allow 8096/tcp && sudo ufw allow 5055/tcp
```

If the phone still cannot connect, the forward points at a different address. In the router, aim both ports at the LAN address the command printed. If the router reports a private or carrier address (CGNAT, common on mobile and some fibre plans), an open port does not reach the internet. Use Tailscale.

### No domain, and the router cannot forward a port

```bash
./install.sh --yes --remote tailscale
```

[Tailscale](https://tailscale.com/download) joins this computer and your phone into one private network. Nothing is opened on the router, and you do not buy a domain.

1. On Linux, the command installs Tailscale when it is missing. On a Mac, install the app from https://tailscale.com/download/mac if the command says so.
2. Open the sign-in link it prints. Create a free account, or sign in.
3. Install Tailscale on the phone or computer you watch from, and sign in with the same account.
4. Rerun `./install.sh --yes --remote tailscale`. It prints an address such as `http://100.x.x.x:8096`. Open it from the other device.

If the link expired, run `sudo tailscale up`, open the new link, and rerun the install command.

## TV and phone apps

Jellyfin has apps for Android, iOS, Android TV, Fire TV, Roku, webOS, Tizen, and more, listed at https://jellyfin.org/downloads. In the app, enter the same address you would open in a browser, such as `http://192.168.1.20:8096` at home or `https://watch.example.com` from outside, and sign in with the admin login, or with a user you create in Jellyfin for each person.
