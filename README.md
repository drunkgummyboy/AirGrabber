<p align="center"><img src="app/assets/logo.png" width="96" alt=""></p>

<h1 align="center">AirGrabber</h1>

<p align="center">
  <b>Never miss an episode. Keep your library tidy.</b><br>
  A free Windows app that shows when your series and films come out, finds them, and names and files them for you.
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> ·
  <a href="#follow-find-and-download">Follow and download</a> ·
  <a href="#mediaforge">MediaForge</a> ·
  <a href="#your-library">Library</a> ·
  <a href="#watch-it-anywhere">Watch</a> ·
  <a href="#everyone-at-home">Everyone at home</a> ·
  <a href="#good-to-know">Good to know</a> ·
  <a href="#something-wrong">Something wrong?</a>
  <br><br>
  <a href="https://github.com/drunkgummyboy/AirGrabber/actions/workflows/tests.yml"><img src="https://github.com/drunkgummyboy/AirGrabber/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
</p>

<p align="center"><img src="screenshots/tour.gif" alt="A short tour of AirGrabber: the calendar, Series, a show's page, the library, your downloads and the people at home"></p>

## Install

On Windows 10 or 11:

1. Click **Start**, type **powershell** and open **Windows PowerShell**.
2. Copy this line, paste it into the window (Ctrl+V or right-click) and press **Enter**:

   ```
   irm is.gd/airgrabber | iex
   ```

3. Follow the questions. AirGrabber then opens by itself, and a short tour shows you around.

AirGrabber brings what it needs, and leaves a torrent program you already have alone.

<details>
<summary><b>What does it install, and is that line safe?</b></summary>
<br>

| Program | What for | When |
|---|---|---|
| Python | AirGrabber runs on it | if you don't have it yet |
| [qBittorrent](https://www.qbittorrent.org) | downloading | if you have no torrent program yet |
| [VLC](https://www.videolan.org) | AirGrabber's own player runs on it | if there is no 64-bit VLC |
| [Prowlarr](https://github.com/Prowlarr/Prowlarr) | searching more websites | AirGrabber keeps its own copy, in the background |

Only paste commands like this from sources you trust. This one downloads AirGrabber's installer,
[`install.ps1`](install.ps1), from this page; you can read it first. `is.gd/airgrabber` is a short link
to it. The same command with the full address:

```
irm https://raw.githubusercontent.com/drunkgummyboy/AirGrabber/main/install.ps1 | iex
```

To leave something out, add `-NoQBittorrent`, `-NoProwlarr` or `-NoVLC`, like this:

```
& ([scriptblock]::Create((irm is.gd/airgrabber))) -NoQBittorrent
```

</details>

## Follow, find and download

Follow your series and films, and AirGrabber shows when they come out, finds them and downloads them. You can
also paste a magnet link. The **Downloads** page shows each step, and says so when it needs you.

<p align="center"><img src="screenshots/follow-overview.png" width="800" alt="A week in the calendar with new episodes and a film. Follow: new episodes and films in one calendar, news about what you follow, trending and new for each streaming service. Find: searches many torrent sites at once, prefers downloads in English, refuses downloads with a program hidden in them. Download: new episodes by themselves if you want, with qBittorrent, Transmission or Synology, and tries another one when it stands still. Each download goes from Found to Downloading, Sorted and Ready."></p>

## MediaForge

MediaForge turns a messy download into a tidy part of your library. It works for films, single episodes and
whole seasons, and you can see every new name before anything changes.

<p align="center"><img src="screenshots/mediaforge-overview.png" width="800" alt="What MediaForge does. The file Avatar.2009.1080p.BluRay.x264.mkv becomes Avatar (2009).mkv: it finds the official name, uses your own naming style, checks the language and the picture, asks when it isn't sure, clears away the rubbish, and adds posters, a trailer, subtitles and info for Kodi and Jellyfin. It can also work by itself with your rules, find duplicates, fix your whole library, swap in a better version you picked, and undo every run."></p>

<details>
<summary><b>How to use it</b></summary>
<br>

- **Open it** with the **MediaForge** button at the top of AirGrabber, or from the Start menu. Drag files
  or folders onto the window to add them.
- **From Explorer:** right-click files or folders and choose **MediaForge → Forge: …** (on Windows 11 first
  **Show more options**). A small window shows the new names; nothing changes until you click **Rename**.
- **By itself:** under Settings › **Sorting**, choose your Series and Movies folders and set up **Rules**
  for the folders to watch. The first rule that fits a file takes it, and a file that fits none is left
  alone. An **Automatic** rule does the work by itself; a **Manual** one waits for your click.
- **Extras** such as posters, trailers, subtitles and cleaning up are ticks in each naming style, so you decide
  what you get.
- **One thing can't be undone:** sample files and leftovers that MediaForge cleaned up are really gone.

</details>

## Your library

See what you have and what's missing, from Plex or from your own folders. You don't need Plex.

<p align="center"><img src="screenshots/library-overview.png" width="800" alt="A shelf of films with one missing. All in one place, from Plex, your own folders or a NAS; filters for quality, year, length, rating and what you haven't watched; what's missing per season; move a film or show by right-clicking it; delete safely, with 30 days to put it back."></p>

## Watch it anywhere

AirGrabber has its own player for Windows, Beam, and a free Android app. Switch the app on in Settings ›
**Phone connection**; your PC then gives the phone its app and keeps it up to date. Away from home it works
through a free [Tailscale](https://tailscale.com) account.

<p align="center"><img src="screenshots/watch-overview.png" width="800" alt="On your PC: carries on where you stopped, starts the next episode and skips the intro if Plex knows it, finds subtitles while you watch. On your TV: send it to a Chromecast or another Cast TV from your PC or phone, and it changes the sound if your TV can't play it. On your phone or tablet: browse, search and download from the couch, copy films and episodes to take with you, and use it away from home with free Tailscale."></p>

## Everyone at home

Everyone gets their own list, and you decide what each person may do. Choose **Ask first**, and what they
want waits for you under **Requests**.

<p align="center"><img src="screenshots/home-overview.png" width="800" alt="An example with three people: Sam may do everything, Alex asks first to download, Noor asks first to follow a series. Alex asks for a film and you choose Allow or No, on your PC or phone. Everyone has their own list, there is one shared list called Tonight's picks, and each phone or tablet belongs to a person."></p>

## What it looks like

<table>
<tr>
<td width="50%" align="center"><img src="screenshots/calendar.png" alt="The calendar with this week's episodes and films"><br>The calendar</td>
<td width="50%" align="center"><img src="screenshots/title.png" alt="A show's page with its cast, seasons and episodes"><br>A show's page</td>
</tr>
<tr>
<td width="50%" align="center"><img src="screenshots/downloads.png" alt="The Downloads page: each download's steps from found to ready"><br>Downloads</td>
<td width="50%" align="center"><img src="screenshots/mediaforge.png" alt="MediaForge's queue with the new names of the files"><br>MediaForge</td>
</tr>
<tr>
<td width="50%" align="center"><img src="screenshots/library.png" alt="The Library page with your shows"><br>The library</td>
<td width="50%" align="center"><img src="screenshots/phone.png" alt="The Android app: home, a title's page and the downloads"><br>The Android app</td>
</tr>
</table>

## Good to know

| | |
|---|---|
| **Price** | Free, no account, no ads |
| **Runs on** | Windows 10 and 11 |
| **Works with** | Plex or your own folders, also on a NAS |
| **Languages** | English and Dutch |
| **Your library and settings** | Stay on your PC |
| **Optional** | A free [TMDB key](https://www.themoviedb.org/settings/api) for Discover, pictures and MediaForge's names; the app walks you through it |
| **How it's made** | Most of the code is written with AI (Claude), and versions run through thousands of automatic tests |
| **Licence** | Open source, [MIT](LICENSE) |

> AirGrabber doesn't host, store or share any video. What you download is up to you: only download what
> you're allowed to where you live.

## Updates

AirGrabber updates itself when you close it, and keeps your library and settings. You can also look
yourself: Settings › **Updates & backup** › **Check for updates**.

If a new version won't start, AirGrabber goes back to the one before by itself. If it starts but you don't
like it, choose **Go back to version …** on the same page.

## Something wrong?

- **In AirGrabber:** Settings › **Updates & backup** › **Send to the developer…**. You can say what went
  wrong, and only the developer can read it.
- **Here on GitHub:** [report a problem or share an idea](https://github.com/drunkgummyboy/AirGrabber/issues/new/choose).
  Everyone can read what you write there.
- **Quick repair:** **Install AirGrabber again…** on that same Settings page. Your library and settings
  stay.

## Uninstall

Open Windows **Settings → Apps → Installed apps**, find **AirGrabber** and choose **Uninstall**. Windows
asks whether to **also delete your library and settings**. Answer **No** to keep them for a next time.

Python, qBittorrent and VLC stay installed; remove them the same way if you no longer need them.

## Credits and licences

Series and film information and pictures come from [TVmaze](https://www.tvmaze.com) and
[TMDB](https://www.themoviedb.org). This product uses the TMDB API but is not endorsed or certified by
TMDB. The pictures above show real shows and films; their posters belong to their owners. The people in
them are made up.

<details>
<summary><b>The other programs AirGrabber uses</b></summary>
<br>

AirGrabber itself is under the [MIT licence](LICENSE). It downloads these programs unchanged from their own
pages, checks them against known checksums, and keeps them apart in its data folder:

- [Prowlarr](https://github.com/Prowlarr/Prowlarr/releases) (GPL-3), for searching.
- [ffmpeg](https://github.com/yt-dlp/FFmpeg-Builds) (GPL) and [yt-dlp](https://github.com/yt-dlp/yt-dlp)
  (Unlicense), for video files and trailers.
- [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) (MIT), only if you switch on **More sites**.

MediaForge reads file names with [guessit](https://github.com/guessit-io/guessit) and rebulk (LGPL),
installed by Python's package installer, not copied into AirGrabber.

</details>

<details>
<summary><b>For developers</b></summary>
<br>

```powershell
python main.py                                  # run from a checkout
python -m unittest discover -s tests -t .       # tests
python -m mypy                                  # strict type check
```

The app is in `app/`, its tests in `tests/`. A checkout (anything with a `tests` folder) never updates
itself. `docker/` is unfinished work on a version for a NAS.

</details>
