# Tell it where to search (Prowlarr)

[← Back to the README](../README.md)

Everything is installed and linked, but the search has nowhere to look yet. An **indexer** is a site that lists which releases exist for a title. You add one or more in **Prowlarr**, once. Prowlarr then hands them to Sonarr (TV) and Radarr (films) on its own. You never add an indexer in Sonarr or Radarr yourself.

Only download what you have the right to store. This page explains the buttons, not which sites to use.

## Add an indexer

1. Open Prowlarr at http://127.0.0.1:9696 and sign in with the admin login.
2. Go to **Indexers → Add Indexer**.
3. Find the site in the list. Prowlarr knows hundreds of them. Use the search box, or filter by **Privacy** (public, private, semi-private), **Language**, and **Protocol** (torrent, usenet).
4. Fill in what that site asks for, then click **Test**, then **Save**.

What the form asks for depends on the site:

| Kind of site | What you fill in |
| --- | --- |
| **Public** | Usually nothing. Test and save. |
| **Private** (you need an account, often an invite) | Whatever that site uses to let programs in: your username and password, an **API key**, a **passkey**, or a **cookie**. The form names the field. A private site often shows its API key or passkey on your profile page. |
| **Not in the list** | Choose **Generic Torznab** (or **Generic Newznab** for usenet) and enter the site's Torznab URL, API path (usually `/api`), and API key. Use this for a feed from Jackett or another aggregator, too. |

A private Romanian or regional tracker is usually in the list. Filter **Language** to find it, then fill in what its form asks for.

After saving, wait a minute, or click **Sync App Indexers** at the top of the Indexers page. Open Sonarr or Radarr, **Settings → Indexers**: the same indexer is listed there, marked as coming from Prowlarr.

## A site that shows a browser check

Some sites sit behind Cloudflare's "checking your browser" page. Prowlarr cannot pass that page alone. The install runs **FlareSolverr**, which can, and links it to Prowlarr with the tag `flaresolverr`.

Prowlarr only sends a site through FlareSolverr when the site has that same tag:

1. Edit the indexer.
2. In **Tags**, add `flaresolverr`.
3. Test and save.

If the test says the site is blocked by Cloudflare protection, this is the fix. Leave the tag off for every other site; going through FlareSolverr is slower.

## Search for a title by hand

Prowlarr has its own **Search** page. It searches every indexer at once and lists what they return. That is useful to check that an indexer works. For a film or series you want to keep, request it in Seerr instead. Sonarr and Radarr then pick a release that matches your quality and language settings, and rename and file it.

## How a request finds a release

```
Seerr (you click Request)
  → Radarr (film) or Sonarr (series)
      → asks every indexer Prowlarr gave it
      → picks the best release under your quality and language rules
  → qBittorrent downloads it into downloads/
  → Radarr or Sonarr files it into media/movies or media/tv
  → Bazarr fetches subtitles
  → Jellyfin shows it
```

If a request stays at "Requested" and nothing downloads, open the title in Radarr or Sonarr and click **Search** (the magnifying glass). The list it shows, or the reason it rejected each release, tells you whether no indexer had it, or whether your quality or language rules ruled it out.

## Usenet

The install has a torrent client only. Newznab indexers can be added to Prowlarr, but nothing downloads from them until a usenet client such as SABnzbd is added. That is on the [ideas list](../README.md#ideas-not-promised).
