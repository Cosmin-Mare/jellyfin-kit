# Subtitles and languages

[← Back to the README](../README.md)

Three different programs decide three different things:

| Question | Program | Where to set it |
| --- | --- | --- |
| Which subtitle files to download | Bazarr | `--subtitles ro,en`, or `SUBTITLE_LANGUAGES` in `.env` |
| Which audio language a download should have (for example a Romanian dub) | Radarr and Sonarr | A custom format, below |
| Which audio and subtitle track plays first | Jellyfin | Each user's playback settings, below |

## Subtitles: Bazarr

Bazarr is installed and linked to Sonarr and Radarr. It signs in with the same admin login at http://127.0.0.1:6767. For every film and episode Sonarr or Radarr files, Bazarr looks for subtitles in your languages and saves them next to the video. Jellyfin picks them up on its own.

Choose the languages when the install asks, or pass them:

```bash
./install.sh --subtitles ro,en
```

Use two-letter codes, in order of preference: `ro,en` means Romanian first, then English. The choice is saved as `SUBTITLE_LANGUAGES` in `.env`. To change it later, edit that line, or pass `--subtitles` again, and rerun `./install.sh`.

The install creates a language profile named `jellyfin-kit` and makes it the default for new films and series. Rerunning updates that profile. Profiles you made yourself are left alone.

### Where subtitles come from

Bazarr searches subtitle sites called **providers**. The install turns on the ones that need no account:

- **Embedded subtitles**: tracks already inside the video file.
- **YIFY Subtitles** (films), **TVsubtitles** and **Gestdown** (series), **Subtitle Cat**.
- For Romanian: **Titrari.ro**, **Subtitrari Noi**, and **RegieLive**.

For much better coverage, add an [OpenSubtitles.com](https://www.opensubtitles.com) account (a free account works, with a daily limit): in Bazarr, **Settings → Providers → +**, choose OpenSubtitles.com, and enter the login. Rerunning the installer keeps providers you added.

Films and episodes that were already in the library before Bazarr arrived get subtitles on Bazarr's next scheduled search. To start now, open **Wanted** in Bazarr and click **Search All**.

## Audio language: a dub, or the original

Sonarr and Radarr choose between releases. To prefer, or require, a release with a certain audio language, give that language a score:

1. In Radarr, open **Settings → Custom Formats → +**. Name it, for example, `Romanian audio`.
2. Add a condition: **Language**, and choose **Romanian**. Save.
3. Open **Settings → Profiles**, edit the profile your films use, and give `Romanian audio` a score, for example `100`.
   - Leave **Minimum Custom Format Score** at `0` to *prefer* Romanian: a Romanian release wins when there is one, and any release is still taken when there is not.
   - Set it to `100` to *require* Romanian: nothing is downloaded until a Romanian release exists.
4. Do the same in Sonarr for series.

Release names do not always say which audio they carry. A preference works better than a requirement unless your indexers label language reliably. Indexers that specialise in one language are easier to rely on.

Children's films are the common case: prefer a Romanian dub there and keep the original language for everything else by giving the custom format a score only in a separate profile, then choosing that profile when you request in Seerr.

## Which track plays: Jellyfin

Each Jellyfin user picks this for themselves. Open Jellyfin, click the user icon, then **Settings**:

- **Playback → Preferred audio language**, for example Romanian.
- **Subtitles → Preferred subtitle language**, and **Subtitle mode**: *Default*, *Smart* (only when the audio is in another language), *Always*, or *None*.

**Smart** suits most households: a film in English shows Romanian subtitles, and a Romanian dub plays without them.
