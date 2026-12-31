"""What's new in each release: the short notes shown once after an update (MainWindow, with
app/ui/whats_new_dialog.py). How a release adds its notes, each text in N_() with its Dutch in
app/i18n_nl.py (the dialog shows them through t()):

- a big feature: a Feature in FEATURES (at most 3): a title, one sentence and a drawn picture
  without words, a 1464 x 488 PNG from tools/whats_new_art.py in app/assets/whats_new. Only the
  newest release's pictures stay there: the older Features go with them.
- something smaller: a short line in plain words in NOTES (3–6 of them where there is no Feature).

Stdlib only."""

from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple

from app import APP_NAME
from app.bootstrap import version_tuple
from app.i18n import N_, t

# Version -> its notes, one line each.
NOTES: dict[str, tuple[str, ...]] = {
    "4.4.0": (
        N_("Settings is simpler: seven everyday pages, and everything else under Advanced."),
        N_("Choosing a download? The list shows which one you have, and warns about another language or subtitles in the picture."),
        N_("After Choose another…, your pick takes the old one's place without asking you a second time."),
        N_("Beam plays in English when the file has it. A film made in another language keeps its own sound."),
        N_("Beam: subtitles not good? Look for others and keep both. Forced subtitles are now called Foreign speech only."),
        N_("Settings › This PC has a new choice: Release, or Beta to get new things first."),
    ),
    "4.3.1": (
        N_("Fixed: a hidden setting could stop AirGrabber's own Prowlarr from starting. AirGrabber now switches it off itself."),
        N_("More sites and Use it away from home work again on a PC that had that setting."),
        N_("The check after an update now runs on such a PC too."),
    ),
    "4.3.0": (
        N_("Move a film, show, season or episode to your library with a right-click, and undo it if you change your mind."),
        N_("Delete video files from the Library page: they can be put back for 30 days. Only library managers can."),
        N_("Paste a magnet link on the Downloads page to add it to your downloads."),
        N_("After an update AirGrabber checks itself, repairs what is missing, and asks first when that is VLC."),
        N_("Finished downloads leave qBittorrent once their video is in your library; the video stays."),
        N_("Check now on the Library page looks in your folders and Plex, and films can leave your list once they are ready."),
    ),
    "4.2.4": (
        N_("Fixed: AirGrabber no longer downloads another show whose name only starts the same."),
        N_("Searching works again when an old Prowlarr on this PC has stopped: after a day AirGrabber uses its own."),
        N_("Don't want to wait? After an hour you can choose Install Prowlarr in Settings, under Quality & sources."),
    ),
    "4.2.3": (
        N_("Fixed: Play now works when you use your own folders without Plex."),
        N_("Beam remembers your place in those videos and goes on to the next episode."),
        N_("Find subtitles in Beam works for them too."),
    ),
    "4.2.2": (
        N_("Fixed: AirGrabber stays clickable while a card shows in the corner."),
        N_("The empty space around and between the cards no longer catches your clicks."),
        N_("Cards still stay on top, and you can click them, drag them away or right-click them."),
    ),
    "4.2.1": (
        N_("Cards in the corner show your downloads, MediaForge's work and what's ready to watch."),
        N_("Library: one Filters button for quality, watched, years, length and rating, which you can combine."),
        N_("A better version you pick yourself replaces the old one, which moves to the Duplicates folder."),
        N_("Episodes and films you already have can be downloaded again, and download cards show the file's name."),
        N_("People & devices shows a card per person, with their devices and which ones are on now."),
        N_("Beam: the mini player keeps the film's shape as you resize it, and a right-click opens a menu."),
    ),
    "4.2.0": (
        N_("Downloads are cards that show each step, and Choose another… swaps a download that stands still."),
        N_("Tonight's picks and four For you rows on the Library page, and the calendar shows films too."),
        N_("Film and show pages are new, with a trailer, More like this, and Upgrade… for films below 1080p."),
        N_("▶ Play can open in VLC (Settings › Play in) and always says why when something goes wrong."),
        N_("Settings › Updates & backup › Install AirGrabber again… repairs AirGrabber in one click, VLC included."),
        N_("AirGrabber starts faster, uses less memory, and its databases repair themselves from a daily backup."),
    ),
    "4.1.0": (
        N_("One bell shows what needs you and what happened in the last week."),
        N_("Search finds your library, films, series and people in one go."),
        N_("Adding a .torrent to Download Station on an older NAS (DSM 6) works again."),
    ),
    "4.0.0": (
        N_("The new Windows app is quicker, helps you set up, and a short tour shows you around."),
        N_("Your shows, films, library and MediaForge are all in it, and you can cast to your TV."),
        N_("Prefer the old window? Settings › Updates & backup takes you back, and back again."),
    ),
    "3.35.0": (
        N_("On battery AirGrabber saves power: big jobs wait for the charger, and checks run less often."),
        N_("Send to the developer… also says how well AirGrabber has been running (memory and timings), never what you watch."),
        N_("Posters you haven't seen for six months are cleared from the cache and come back when needed."),
    ),
    "3.34.0": (
        N_("Send to the developer… now has a box where you can say what went wrong."),
        N_("Continue watching shows what you watched last first."),
        N_("Beam: the pause sign stays a moment longer and fades away, and the controls have no outline."),
        N_("Beam: the ✕ in the corner is round, and a click on it always closes."),
    ),
    "3.33.0": (
        N_("Settings › Updates & backup › Send to the developer… sends a report straight to the developer, locked."),
        N_("Continue watching: a click opens the title, ▶ plays it, and ⋯ marks it watched or takes it off the row."),
        N_("Films Plex got wrong show their real title and poster, and Fix match puts them right in Plex."),
        N_("qBittorrent: AirGrabber now says why it can't connect, and Reinstall qBittorrent… keeps your choice."),
    ),
    "3.32.0": (
        N_("Settings › Folders › Set up my library… makes Downloads, Series and Movies in one place and sets everything up."),
        N_("The player has its own name and look: Beam."),
        N_("Beam's controls and pop-ups are see-through glass with a warm orange touch."),
    ),
    "3.31.0": (
        N_("Find subtitles… now also works for a video you opened from Windows Explorer."),
        N_("Settings › Torrent program can use qBittorrent instead of another program, such as Deluge, so Downloads follows them."),
        N_("Video tools are now a fixed ffmpeg release; if Windows' Smart App Control still blocks them, AirGrabber says so once."),
    ),
    "3.30.0": (
        N_("Settings › Pages › Spotlight can hide the spotlight: only the top row with search and the buttons stays."),
        N_("The mini player stops growing at a sensible size and sits flush against the edge of the screen."),
        N_("Pausing with the space bar shows the pause sign, also while the controls are hidden."),
        N_("The mini player button has a new icon."),
    ),
    "3.29.0": (
        N_("Your shows on a tablet: this week's episodes, the shows you follow and what's still missing."),
        N_("From the tablet you follow or stop following a show, switch its automatic downloads and fetch what's missing."),
        N_("To see it, update the app on your tablet once it offers its new version."),
    ),
    "3.28.1": (
        N_("Magnet downloads are now watched while they run, also on your NAS's torrent program."),
        N_("One that turns out to hold a program is removed with its files, and that release is never used again."),
        N_("AirGrabber then tells you, and fetches the episode or film again from another release."),
    ),
    "3.28.0": (
        N_("Player: Clearer voices (D), a brighter picture (L) and a sleep timer (T)."),
        N_("Player: media keys work, the taskbar preview has ⏮ ⏯ ⏭, and ? shows all the keys."),
        N_("Player: it pauses when the PC locks or your headset is unplugged."),
        N_("Player: chapters on the timeline (Page Up / Page Down), the time it ends, and the subtitle size."),
        N_("Player: hold the mouse on the picture for 2× speed, volume up to 150%, and Skip credits for films."),
        N_("Torrents that Download Station called invalid are now sent as a magnet link."),
    ),
    "3.27.0": (
        N_("▶ Play and casting to a TV find Plex's films and episodes on your NAS by themselves, even without a folder set."),
        N_("A show's window has a ▶ on each episode, and its ▶ Play starts the next unwatched episode straight away."),
        N_("Player: a double click in the mini player goes full screen, and leaving full screen goes back to the mini player."),
        N_("Episodes that are only in your folders now show their names."),
    ),
    "3.25.0": (
        N_("MediaForge's video tools now come with AirGrabber: trailers work without switching anything on first."),
        N_("▶ Play also finds films in your library folders, and when Plex runs on this PC."),
        N_("Plex works on more home networks, and with servers shared with you or your Plex Home."),
        N_("The main window fits smaller screens and higher zoom levels."),
        N_("New setups use your own Downloads folder, also when you moved it."),
        N_("A sleeping NAS now says it didn't answer in time, instead of that the file isn't there."),
    ),
    "3.23.0": (
        N_("Player: point at the timeline and a small picture shows what happens at that moment."),
        N_("Player: pausing or playing, with a click, Space or the button, shows a sign in the middle for a moment."),
        N_("Player: a jump back or ahead shows the time in the middle, and the volume keys or mouse wheel show the level."),
        N_("Settings and MediaForge's rule window open wider, and you can drag their edges to make them bigger."),
        N_("MediaForge's rules list shows the name you gave each rule; point at it to see what it takes and from where."),
        N_("A MediaForge rule may now watch a folder inside the folder it moves files to."),
    ),
    "3.19.0": (
        N_("Library: a calmer top, and cards are just the poster: ✓ for shows you follow, + to follow, ⬆ for low-quality films."),
        N_("Films stay on your watchlist after they're downloaded, with the day it happened; they're never downloaded twice."),
        N_("Settings → Automatic: films you add to your watchlist only download by themselves when you tick it (off at first)."),
        N_("MediaForge asks in plain words: “You already have this film” → Keep the one I have, or Use this one instead."),
        N_("Movies: See more under each section loads the next films."),
        N_("The ⋯ menus on cards stay open again instead of closing at once."),
    ),
    "3.18.0": (
        N_("MediaForge's progress bar now shows on every page while it renames, so you can keep browsing."),
        N_("Calendar suggestions take one line each now, so many more fit on a day."),
        N_("Library: ↻ Check now reads Plex and your folders again straight away."),
        N_("Something not working? Settings → Updates puts AirGrabber's logs in one file to send to whoever helps you."),
    ),
    "3.17.0": (
        N_("Film dates say what they are: a clapperboard for the cinema, an arrow for the download, ~ for a guess."),
        N_("Movies and Discover show only whole rows of posters, never half a row cut off."),
        N_("A release downloaded again shows on the Downloads page again, instead of hiding under its old date."),
    ),
    "3.16.0": (
        N_("Automatic downloads try the next release when one fails, fetch a finished season as one pack, and survive a restart."),
        N_("Downloads page: speed and time left per download, and what couldn't be found automatically, with Try again."),
        N_("Library: a Continue watching row at the top, and ▶ Play when you point at a card."),
        N_("Player keys: G/H and J/K to sync subtitles and sound, [ and ] for speed, N/P for the next or previous episode."),
        N_("MediaForge can replace what's in your library (the old copy is moved aside) and says when a download is ready."),
        N_("AirGrabber opens full size, and when Plex or the NAS stops answering, it tells you within seconds."),
    ),
    "3.15.0": (
        N_("Plex keeps up: carry on where you stopped, find it in Continue watching, and it counts as watched at the end."),
        N_("Skip intro shows when Plex knows where the intro is, and the next episode starts after a short countdown."),
        N_("Find subtitles right from the player, and Always pick gives you your audio and subtitle language every time."),
        N_("Rather keep VLC? Choose it at \"Play in\" in Settings → Plex."),
        N_("The player gets a mini player that stays on top (Ctrl+H, as in VLC), and plays any video from Explorer's Open with."),
        N_("The episode list shows a thin line under an episode you stopped partway through."),
    ),
    "3.14.2": (
        N_("Calendar: a download no longer redraws the whole calendar; only that episode's card changes."),
        N_("Calendar: the page stays where you scrolled to while downloads finish."),
        N_("Calendar: a show's card with every episode downloaded has its ⋯ button neatly in the corner."),
    ),
    "3.14.1": (
        N_("A film's window gets a Play button when the film is in Plex: it opens straight away in VLC."),
        N_("A show's window gets one too: pick an episode first, the next one you haven't watched already chosen."),
        N_("If the file can't be reached from this PC, the bar at the bottom says why."),
    ),
    "3.14.0": (
        N_("Cards look alike everywhere now: one row of buttons, coloured labels on the poster, and Follow instead of Track."),
        N_("Films and shows that are in your Plex library show a small books icon on their cards, also in the search results."),
        N_("Library: a film below 1080p gets an Upgrade button that lists only its 1080p and 4K releases."),
        N_("Library: tabs and filter buttons at the top, and the time of the last Plex check at the bottom of the window."),
        N_("MediaForge: a change in the preset bar now goes for every show or film in the queue; a card's chip changes just one."),
        N_("MediaForge: while forging, the progress shows in a panel at the bottom of the page."),
    ),
    "3.13.4": (
        N_("A download caught hiding a program is never fetched again, not even through its magnet link."),
        N_("Magnet links now reach Download Station on a Synology NAS."),
        N_("Library: a long title no longer makes its card taller than the others."),
    ),
    "3.13.1": (
        N_("Opening AirGrabber while it's still closing now opens it once it has closed, instead of nothing."),
        N_("Quit always quits: if closing gets stuck, AirGrabber ends itself within a minute."),
        N_("A window that fails to close properly no longer stays open, empty."),
    ),
    "3.13.0": (
        N_("Fixed AirGrabber sometimes freezing: searches and downloads no longer hang until a restart."),
        N_("One-click downloads are quicker: once a good release turns up, slow sources get only a few more seconds."),
        N_("Each season's trailer now has its own name, ending in \"-trailer\" so Plex shows it as a trailer."),
    ),
    "3.12.0": (
        N_("MediaForge's queue puts a thin divider between seasons, since each season goes to its own folder."),
        N_("A season's trailer is searched with its season, so Season 4's folder doesn't get the show's first trailer."),
        N_("A folder holding several seasons gets the show's own trailer."),
        N_("Settings, Plex: a table of what AirGrabber does with and without Plex."),
        N_("Settings: reinstall qBittorrent, as a repair that keeps everything or as a clean start."),
    ),
    "3.11.0": (
        N_("A Library page shows your shows and films from Plex as posters: follow a show there, or see its gaps."),
        N_("MediaForge: a file it isn't sure about joins the other files of the same show."),
        N_("An episode's new name always says which episode it is, whatever preset names it."),
    ),
    "3.10.0": (
        N_("MediaForge checks each renamed video and warns when its audio is a dub or its picture smaller than its name says."),
        N_("Downloads: block a fake release's group, swap a download that stops moving, and wait a while after an episode airs."),
        N_("Plex: find the gaps in your seasons, and after MediaForge moves files Plex scans just that folder."),
        N_("MediaForge's + Folder menu fixes your library and finds duplicates; it gets the trailer tools by itself."),
        N_("Tray: today's episodes, download progress and a pause. Settings: a search box and larger text."),
        N_("Season progress on a show's page, picks like your shows in Discover, undo after removing a show, Sonarr import."),
    ),
    "3.9.0": (
        N_("The rolling week shows what's coming up: under the days, the next episode of each of your shows."),
        N_("The number on MediaForge now counts every file waiting in the queue, not only those that need you."),
        N_("Settings, Naming: remembered matches moved to a small window of their own."),
        N_("LostFilm's Russian releases are always skipped."),
    ),
    "3.7.0": (
        N_("A torrent is read before it downloads: one holding a program, like a fake episode.exe, is refused."),
        N_("Calendar cards show ✓ In Plex and ✓ Downloaded, and keep them after a restart or an update."),
        N_("A small loader in the footer shows while AirGrabber reads your Plex."),
        N_("MediaForge has a ↻ to look for new downloads now, and looks by itself when you open it."),
        N_("A season pack no longer counts for episodes that came out after you downloaded it."),
    ),
    "3.6.0": (
        N_("MediaForge has an Auto and Manual switch: in Auto the preset bar stays out of the way."),
        N_("A rolling week for the calendar, with today in the middle: Settings, Looks, Calendar view."),
        N_("Season packs are judged by your episode size times the season's episodes."),
        N_("The movie watchlist is sorted by release date."),
        N_("A click on the main window closes info panels and search results."),
        N_("The pages take a tint of your accent colour, and the top fades out more softly."),
    ),
    "3.5.0": (
        N_("The main menu moved to the top, with each page's own buttons on one row under it."),
        N_("The calendar's date sits between two new arrows; click the date to go back to today."),
        N_("A series' trailer button follows the season you view; Discover shows and filters by streaming service."),
        N_("MediaForge's History keeps 500 runs and has a search; a warning about a folder now opens the setting."),
        N_("MediaForge: Choose… on every show and film; new options for quality in the name, NFO files and backgrounds."),
        N_("From now on, if an update won't start AirGrabber goes back by itself; Settings offers the way back too."),
    ),
    "3.4.0": (
        N_("The calendar now also suggests shows from streaming services like Netflix and Disney+."),
        N_("Calendar cards say where a show airs, like \"S03E05 · Netflix\"."),
        N_("Streaming suggestions come from worldwide and US services, not YouTube or Twitch."),
    ),
    "3.3.1": (
        N_("Auto-rename's Trial is now called Manual."),
        N_("On Manual, downloads MediaForge finds wait in the queue until you forge them."),
        N_("Downloads that finished while AirGrabber was closed now show up about a minute after opening."),
    ),
    "3.3.0": (
        N_("New preset extra: Move to library folder sends forged files to your Series or Movies folder."),
        N_("Series (Folder) and Movie (Folder) have it on; turn it off to rename files where they are."),
        N_("The queue now says for each show or film whether its files will move or stay."),
        N_("The format box shows every code with what it gives, and examples you can click to use."),
        N_("New format codes: y for the year, and sxe for the 1x02 style."),
    ),
    "3.2.0": (
        N_("History is behind the 🕘 next to Settings."),
        N_("MediaForge now has AirGrabber's colours."),
        N_("Auto-rename moved to Settings, and there is now one Settings window for everything."),
        N_("Subtitles are part of MediaForge now, and prefer the release of your file's original name."),
        N_("New setting: remove files from the queue after they're forged."),
        N_("Ignored files and folders that are gone drop off the Ignored list by themselves."),
    ),
    "3.1.2": (
        N_("The show window always has a season's download buttons, also when it's already in Plex."),
        N_("MediaForge's format codes are now buttons: click one to add it to the format."),
        N_("MediaForge's Ignored list shows just the names; hover over one for its whole path."),
    ),
    "3.1.1": (
        N_("New here? \"Let's get started\" lets you pick a few current series to follow in one go."),
        N_("It opens from the empty calendar or from My shows (+ Pick shows…)."),
        N_("MediaForge's \"Which show is this?\" has a search box for when none of its suggestions is right."),
    ),
    "3.1.0": (
        N_("Connect Plex in Settings → Plex: what's in your Plex libraries counts as something you already have."),
        N_("Episodes in Plex are no longer missing, and automatic downloads skip episodes and films you have in Plex."),
        N_("A quiet ✓ \"In Plex\" shows on those episodes and films."),
        N_("Without Plex, AirGrabber no longer marks what you have or what you're missing."),
    ),
    "3.0.2": (
        N_("The Downloads page now shows everything in your torrent program, also what you added there yourself."),
        N_("Pause, resume or remove a download from its ⋯ menu; AirGrabber never deletes your files."),
        N_("A damaged or wrong .torrent file is no longer sent to your torrent program."),
        N_("Search again right in the search results window, and click the logo to go back to the calendar."),
        N_("A calmer calendar: no suggestions in past weeks, and \"+ Track\" no longer reloads the page."),
        N_("MediaForge's Ignore menu stays open when you click it."),
    ),
    "3.0.1": (
        N_("Everyone at home can have their own series, watchlist and calendar: click your name at the top right."),
        N_("Downloads now wait in a queue: click a whole season and close the window; the Downloads page shows what's waiting."),
        N_("Each season has a \"Whole season\" button that looks for a season pack first."),
        N_("MediaForge has its own Settings (⚙), and every item in its queue can have its own preset."),
        N_("Ignore keeps a file or folder out of MediaForge's Auto-rename, which now only renames videos whose name matches."),
        N_("AirGrabber opens on the calendar, and a series opened from search comes to the front."),
    ),
    "3.0.0": (
        N_("MediaForge is now part of AirGrabber: open it with the 🔨 button, from the tray or from the Start menu."),
        N_("Your old MediaForge's presets, folders and history come along the first time you open it."),
        N_("Right-click files in Explorer to rename them, and let MediaForge rename AirGrabber's downloads by itself."),
        N_("The Downloads page shows where a download ended up, and its subtitles move along with it."),
        N_("Trailers now play in their own window for more videos, with a Fill button against black bars."),
    ),
    "2.0.11": (
        N_("The Series / Movies switch is bigger and moved down, next to Calendar, Discover and Tracked."),
        N_("The top bar keeps just the logo and the search, so it looks calmer."),
        N_("The switch stays in the same place on every page, so nothing jumps when you switch."),
    ),
    "2.0.10": (
        N_("Save a backup of your shows, watchlist and settings, and load it on a new PC (Settings → Backup)."),
        N_("Films can go to their own folder: fill in Films folder in Settings → Where downloads go."),
        N_("The releases list marks the one ⬇ Auto would pick with ★ and shows how fast each will download."),
        N_("Trailers now play in their own AirGrabber window instead of the browser."),
        N_("A clearer top bar and info screen: bigger poster, calmer episode marks, softer fades."),
        N_("Saturdays in the calendar get suggestions too."),
    ),
    "2.0.9": (
        N_(
            "A new top bar with a spotlight on tonight's episodes or new films; click it to open "
            "the title."
        ),
        N_("The info screen and the releases are now one window: pick a release right beside the info."),
        N_("Choose how the info screen looks in Settings → Looks: side by side or with tabs."),
        N_("Pick one of ten accent colours in Settings → Looks or during setup."),
        N_("Pop-up windows lost their title bar: drag them anywhere and close them with the round ✕."),
        N_("The calendar fills each week with suggestions up to the height of its busiest day."),
    ),
    "2.0.8": (
        N_(
            "After installing qBittorrent, AirGrabber now sets Windows to open downloads with it, "
            "so you don't have to."
        ),
        N_("AirGrabber never does this when you already use another torrent program."),
        N_("\"Clear finished\" also clears downloads your torrent program no longer has."),
    ),
    "2.0.7": (
        N_("An episode now counts as missing one day after it airs; until then it's marked New."),
        N_(
            "Quieter download buttons: ⬇ Auto picks the best release, ☰ Choose… lets you pick, "
            "↻ Again downloads it again."
        ),
        N_("Get subtitles yourself with CC ▾, and choose when and which kind in Settings → Subtitles."),
        N_("The Downloads page can filter, clear finished downloads and open a download's folder."),
        N_(
            "Installing qBittorrent and Prowlarr works when the Microsoft Store can't be reached, "
            "or says why it didn't."
        ),
        N_(
            "The airdates.tv import finds more shows and names any it couldn't add; right-click "
            "a text box to paste."
        ),
    ),
    "2.0.6": (
        N_(
            "New installs come with qBittorrent: downloads start without a pop-up, and the "
            "Downloads page shows their progress."
        ),
        N_(
            "Already use qBittorrent? Set it up for AirGrabber in Settings → Where downloads go."
        ),
        N_(
            "qBittorrent gets AirGrabber's look (light or dark like Windows) when set up; switch "
            "it in Settings → Where downloads go."
        ),
        N_(
            "Click a series or film for its new info screen: a big picture, the trailer, the "
            "cast and the full story."
        ),
        N_("Settings → Looks shows a real card at the size you pick."),
        N_(
            "Quick setup chooses the look, download quality, card size and language in one go "
            "(Settings → Looks)."
        ),
    ),
    "2.0.5": (
        N_(
            "My shows can be sorted (A–Z, next episode, latest download) and filtered (missing "
            "episodes, Auto on, ended)."
        ),
        N_("A new Downloads page shows how far along your downloads are on your NAS."),
        N_(
            "The calendar marks the episodes you still need, and shows several episodes of one "
            "show on the same day as one card."
        ),
        N_("Filter Movies and Discover by genre."),
        N_("AirGrabber now speaks Dutch too, and there's a light theme."),
        N_("Shortcuts: Ctrl+F to search, F5 to refresh the page, Esc to close a window."),
    ),
}


class Feature(NamedTuple):
    """A big feature of a release: its card in the dialog."""

    title: str
    text: str
    picture: str  # a file name in app/assets/whats_new


# Version -> its big features, at most 3.
FEATURES: dict[str, tuple[Feature, ...]] = {
    "4.2.0": (
        Feature(
            N_("News for what you follow"),
            N_("Headlines about the shows and films you follow, read and matched on your own PC."),
            "news.png",
        ),
        Feature(
            N_("Use it away from home"),
            N_("Reach AirGrabber from anywhere, over a private connection that only your own devices can use."),
            "away.png",
        ),
        Feature(
            N_("People & devices"),
            N_("See who has which device and what each person may do, all in one place."),
            "people.png",
        ),
    ),
}


class WhatsNew(NamedTuple):
    version: str
    lines: tuple[str, ...]
    features: tuple[Feature, ...] = ()


def whats_new(
    last_run: str,
    running: str,
    notes: Mapping[str, tuple[str, ...]] = NOTES,
    features: Mapping[str, tuple[Feature, ...]] = FEATURES,
) -> WhatsNew | None:
    """The notes to show when AirGrabber starts on `running` after `last_run` ran: the newest
    entry (with lines or features) above `last_run` and at most `running`. None on a first start
    (`last_run` empty: the welcome shows instead), when the version didn't go up, or without
    such an entry."""
    old, new = version_tuple(last_run), version_tuple(running)
    if not last_run.strip() or old is None or new is None or new <= old:
        return None
    best: tuple[tuple[int, ...], str] | None = None
    for version in (*notes, *features):
        key = version_tuple(version)
        if key is None or not (notes.get(version) or features.get(version)):
            continue
        if not old < key <= new:
            continue
        if best is None or key > best[0]:
            best = key, version
    if best is None:
        return None
    version = best[1]
    return WhatsNew(version, tuple(notes.get(version, ())), tuple(features.get(version, ())))


def dialog_title(version: str) -> str:
    """ "What's new in AirGrabber 2.0.5"."""
    return t("What's new in {app} {version}", app=APP_NAME, version=version)
