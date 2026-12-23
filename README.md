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
  <a href="#mediaforge">MediaForge</a> ·
  <a href="#safe-updates">Safe updates</a>
  <br><br>
  <a href="https://github.com/drunkgummyboy/AirGrabber/actions/workflows/tests.yml"><img src="https://github.com/drunkgummyboy/AirGrabber/actions/workflows/tests.yml/badge.svg?branch=main" alt="Tests"></a>
</p>

<p align="center"><img src="screenshots/tour.gif" alt="A short tour of AirGrabber: the calendar, Series, Movies, a show's page, your downloads and who may do what"></p>

## What it does

**Follow your series and films.** The calendar shows what comes out this week: new episodes, Netflix,
Disney+ and other streaming shows, and the films on your ★ Watchlist. **Calendar**, **Series**,
**Movies** and your **Library** are each one click away at the top.

<p align="center"><img src="screenshots/calendar.png" width="800" alt="The calendar with this week's episodes and films"></p>

**Discover something new.** Series and Movies show what's trending and new this season; filter them by
genre or streaming service. Open a show or film for its cast, seasons and what's missing, and follow,
play or download it right there.

<p align="center"><img src="screenshots/series.png" width="800" alt="Series: trending shows and new this season, with a filter for each streaming service"></p>

<p align="center"><img src="screenshots/title.png" width="800" alt="A show's page with its cast, seasons and episodes"></p>

**Search and send.** **Search shows & movies…** finds what's in your library, films, series and people
at once. AirGrabber searches several torrent websites for you and sends a result to qBittorrent,
Transmission or Synology Download Station with one click.

**See where each download is.** The ⬇ **Downloads** page shows every download's steps: **Found →
Downloading → Sorted → Ready**. When one needs you, it says why and offers a button to sort it out. The
bell 🔔 keeps what needs you and what happened in the last week.

<p align="center"><img src="screenshots/downloads.png" width="800" alt="The Downloads page: each download's steps from found to ready"></p>

**Watch straight away.** AirGrabber's own player, Beam, plays what's in Plex or your folders: it
carries on where you stopped, offers to skip the intro and starts the next episode. Or choose
**▶ Play on a TV…** to send it to a Chromecast or another Cast TV.

**Rename everything properly: MediaForge.** A free, built-in renamer in the style of FileBot. Your own
naming format, posters, trailers and subtitles. See every new name before anything changes, undo any
run later, and let rules file new downloads by themselves.

<p align="center"><img src="screenshots/mediaforge.png" width="800" alt="MediaForge's queue with the new names of the files"></p>

**On your phone too.** The free Companion app for Android brings your library to your phone: browse and
watch, search for something new, and copy films onto the phone for later. Switch it on in Settings ›
**Phone connection**; your PC then gives the phone its app and keeps it up to date. It only works on
your home network.

## Everyone at home

Everyone at home can have their own list. Click your name at the top right and choose **What they can
do…** to decide, per person, who may download, follow new series, change Tonight's picks, use
MediaForge or change the settings. Download and Follow can also be **Ask first**: that person's request
shows up in your bell 🔔, and you choose **Allow** or **No**.

<p align="center"><img src="screenshots/people.png" width="800" alt="What they can do: each person's rights, with Yes, Ask first or No"></p>

<p align="center"><img src="screenshots/requests.png" width="800" alt="Requests in the bell, each with Allow and No"></p>

| | |
|---|---|
| **Price** | Free, no account, no ads |
| **Licence** | Open source, [MIT](LICENSE) |
| **Runs on** | Windows 10 and 11 |
| **Your data** | Stays on your PC |
| **Fits** | Plex or your own folders, light and dark look, English and Dutch |
| **Optional** | A free [TMDB key](https://www.themoviedb.org/settings/api) unlocks Discover, pictures and MediaForge's names; the app walks you through it |

> AirGrabber doesn't host, store or share any video. What you download is up to you: only download what
> you're allowed to where you live.

Series and film information and pictures come from [TVmaze](https://www.tvmaze.com) and
[TMDB](https://www.themoviedb.org). This product uses the TMDB API but is not endorsed or certified by
TMDB. The pictures above show real shows and films; their posters belong to their owners. The people
in them are made up.

## Install

On Windows 10 or 11:

1. Click **Start**, type **powershell** and open **Windows PowerShell**.
2. Copy this line, paste it into the blue window (Ctrl+V or right-click) and press **Enter**:

   ```
   irm is.gd/airgrabber | iex
   ```

3. Follow the questions.

AirGrabber then appears in the Start menu and on your desktop, and opens by itself; a short tour shows
you around. MediaForge gets
its own Start-menu entry and an entry in the right-click menu of files and folders. If you don't have
Python yet (the program AirGrabber runs on), the installer adds it for you. If you have no torrent
program yet, it also installs qBittorrent (the free program AirGrabber downloads with) and sets it up
so downloads start with one click, without a pop-up for each one; a torrent program you already have
is left alone. It installs VLC too (the free video program AirGrabber's own player runs on) when no
64-bit VLC is there. AirGrabber also brings its own copy of a free helper program (Prowlarr) that
searches more websites, and runs it quietly in the background.

To install without qBittorrent, use this line instead (`-NoProwlarr` leaves out Prowlarr the same way,
`-NoVLC` leaves out VLC):

```
& ([scriptblock]::Create((irm is.gd/airgrabber))) -NoQBittorrent
```

Only paste commands like this from sources you trust. This one downloads AirGrabber's installer,
[`install.ps1`](install.ps1), from this page; you can read it first. `is.gd/airgrabber` is a short
link to it; the same command with the full address is:

```
irm https://raw.githubusercontent.com/drunkgummyboy/AirGrabber/main/install.ps1 | iex
```

## Safe updates

AirGrabber updates itself: new versions download in the background and install when you close it.
You can also check under Settings › **Updates & backup** › **Check for updates**. Your library and
settings are kept.

- **Tested first.** Every version has to pass thousands of automatic tests before anyone gets it.
- **A way back.** If a new version won't start, AirGrabber returns to the one before by itself. If it
  starts but you don't like it, choose **Go back to version …** under Settings › Updates & backup. It
  then waits for a newer version.
- **The old window is still there.** Prefer AirGrabber's old window? Settings › Updates & backup ›
  **Go back to the old window**. **Use the new app again** in the old window's Settings brings the new
  one back.

## Uninstall

Open Windows **Settings → Apps → Installed apps**, find **AirGrabber** and choose **Uninstall**.

Windows then asks whether to **also delete your library and settings** (your followed shows,
download history and settings):

- Answer **No** to keep them. If you install AirGrabber again later, everything is still there.
- Answer **Yes** only if you want them gone for good.

MediaForge's Start-menu entry and right-click menu go with it. Python and helper programs (like
qBittorrent and VLC) stay installed; remove them the same way if you no longer need them. AirGrabber's own
copy of Prowlarr goes with it.

## MediaForge

MediaForge renames downloaded episodes and films with their official names from TMDB (for example
`Gold Rush (2010) - S17E05 - The Big Pour.mkv`) and moves them into your Series and Movies folders, with
posters and, if you want, trailers. Every rename can be undone.

**Opening it**: the **MediaForge** button at the top of AirGrabber (its number says how many files
need you), or **MediaForge** in the Start menu. Drag files or folders from Explorer onto AirGrabber
to add them. **🕘 History** at the top shows what was renamed, where every run can be undone. In **Auto** every show and film gets its preset by itself and you can change it on its card;
**Manual** shows the preset bar with the naming code and the extras.

**The right-click menu**: select files or folders in Explorer, right-click and choose
**MediaForge → Forge: <preset>** (on Windows 11 first **Show more options**). A small window shows
the new names; nothing is renamed until you click **Rename**. It works while AirGrabber is closed
too. You can turn it off in Settings.

**Renaming on its own**: under Settings › **Sorting**, choose your Series and Movies folders and set
up **Rules** for the folders to watch (AirGrabber's own download folder has
a ready-made rule). Each rule says which files it takes (shows, films, 4K or not), how to name them
and where they go (a library folder, another folder, or sorted inside the folder it watches); the
first rule from the top that fits a file takes it, and a file no rule fits is left alone. A
**Manual** rule puts the downloads it finds in the queue and moves nothing until you forge them; an
**Automatic** one renames finished downloads by itself. Subtitles next to a download move along with it, and the
Downloads page shows the download as finished with where it went ("Renamed → Series › …").

### Coming from the old MediaForge

1. Install AirGrabber as above and close the old MediaForge.
2. Open MediaForge from AirGrabber. It asks **Bring over your MediaForge settings, presets and
   history?**: choose **Bring over**. (Not now? It asks again next time.) Your TMDB key comes along
   when AirGrabber doesn't have one yet.
3. Choose **Remove the old MediaForge** (offered after the import). Until it is removed, AirGrabber's MediaForge doesn't rename
   anything on its own, so the two never move the same files. The old MediaForge's data is never
   deleted.

**Licences**: AirGrabber itself is under the [MIT licence](LICENSE). MediaForge reads file names with [guessit](https://github.com/guessit-io/guessit) and
rebulk (LGPL), installed by Python's package installer, not copied into AirGrabber. For trailers it
downloads [yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense) and
[ffmpeg](https://github.com/yt-dlp/FFmpeg-Builds) (GPL) from their GitHub releases the first time
you ask for one, checks them against their published checksums, and keeps them in AirGrabber's data
folder. Prowlarr (GPL-3) is fetched the same way: the unmodified portable release from its
[GitHub releases](https://github.com/Prowlarr/Prowlarr/releases), checked against a checksum
AirGrabber carries, kept in AirGrabber's data folder and run as its own program, not part of AirGrabber.

## AirGrabber 1.x

`airgrabber.py` is the old single-file version. It stays here so 1.x copies can still update
themselves.

## Development

```powershell
python main.py                                  # run from a checkout
python -m unittest discover -s tests -t .       # tests
python -m mypy                                  # strict type check
```

A checkout (anything with a `tests` folder) never updates itself; see `CLAUDE.md` for the project rules.
