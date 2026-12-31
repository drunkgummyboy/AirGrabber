<p align="center"><img src="app/assets/logo.png" width="96" alt=""></p>

<h1 align="center">AirGrabber</h1>

<p align="center">
  <b>Never miss an episode. Keep your library tidy.</b><br>
  A free Windows app that shows when your series and films come out, finds them, and names and files them for you.
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> ·
  <a href="#what-it-does">What it does</a> ·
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

## What it does

**Follow your series and films.** The calendar shows what comes out this week: new episodes, streaming
shows and the films on your ★ Watchlist. A band at the top brings news about what you follow.

<p align="center"><img src="screenshots/calendar.png" width="800" alt="The calendar with this week's episodes and films"></p>

**Discover something new.** Series and Movies show what's trending and new, by genre or streaming
service. Open a show or film for its cast, trailer, seasons and what's missing.

<p align="center"><img src="screenshots/series.png" width="800" alt="Series: trending shows and new this season"></p>

<p align="center"><img src="screenshots/title.png" width="800" alt="A show's page with its cast, seasons and episodes"></p>

**Find it and download it.** AirGrabber searches several torrent websites for you and sends your choice
to qBittorrent, Transmission or Synology Download Station. You can also paste a magnet link. The
**Downloads** page shows each step (**Found → Downloading → Sorted → Ready**), and says so when it needs
you.

<p align="center"><img src="screenshots/downloads.png" width="800" alt="The Downloads page: each download's steps from found to ready"></p>

**Have it named and filed: MediaForge.** The built-in renamer gives your files their official names, adds
posters and subtitles, and puts them in the right folder. You see every new name first, and you can undo
any run later. [More about MediaForge](#mediaforge)

<p align="center"><img src="screenshots/mediaforge.png" width="800" alt="MediaForge's queue with the new names of the files"></p>

**Keep your library in order.** See what you have, from Plex or from your own folders. Filter by quality,
year, length, rating or what you haven't watched. Right-click to move something to another folder or to
delete it; you can put deleted files back for 30 days.

<p align="center"><img src="screenshots/library.png" width="800" alt="The Library page with its filters open"></p>

**Watch it.** AirGrabber's own player, Beam, carries on where you stopped, can skip the intro and starts
the next episode. Or send it to a Chromecast or another Cast TV.

**On your phone and tablet too.** With the free Android app you can browse, watch, search, and copy films
onto the phone for later. Switch it on in Settings › **Phone connection**; your PC then gives the phone
its app and keeps it up to date. It works on your home network, and away from home with a free
[Tailscale](https://tailscale.com) account.

<p align="center"><img src="screenshots/phone.png" width="800" alt="The Android app: home, a title's page and the downloads"></p>

## Everyone at home

Everyone gets their own list. You decide, per person, who may download, follow series or change the
settings. Choose **Ask first**, and their request shows up in your bell 🔔 with **Allow** and **No**.

<p align="center"><img src="screenshots/people.png" width="800" alt="People & devices: a card for each person, with their devices"></p>

<p align="center"><img src="screenshots/requests.png" width="800" alt="Requests in the bell, each with Allow and No"></p>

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

## MediaForge

MediaForge gives episodes and films their official names from TMDB, for example
`Gold Rush (2010) - S17E05 - The Big Pour.mkv`, and moves them into your Series and Movies folders.

<details>
<summary><b>How to use it</b></summary>
<br>

- **Open it** with the **MediaForge** button at the top of AirGrabber, or from the Start menu. Drag files
  or folders onto the window to add them. **History** shows every run, and each one can be undone.
- **From Explorer:** right-click files or folders and choose **MediaForge → Forge: …** (on Windows 11 first
  **Show more options**). A small window shows the new names; nothing changes until you click **Rename**.
- **By itself:** under Settings › **Sorting**, choose your Series and Movies folders and set up **Rules**
  for the folders to watch. The first rule that fits a file takes it, and a file that fits none is left
  alone. An **Automatic** rule does the work by itself; a **Manual** one waits for your click.

</details>

<details>
<summary><b>Coming from the old MediaForge</b></summary>
<br>

1. Install AirGrabber as above and close the old MediaForge.
2. Open MediaForge from AirGrabber. It asks **Bring over your MediaForge settings, presets and
   history?**: choose **Bring over**. (Not now? It asks again next time.)
3. Choose **Remove the old MediaForge**. Until it is removed, AirGrabber's MediaForge doesn't rename
   anything on its own, so the two never move the same files. The old MediaForge's data is never deleted.

</details>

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
itself. `docker/` is unfinished work on a version for a NAS. `airgrabber.py` and `logo.png` belong to the
old 1.x version, kept so old copies can still update.

</details>
