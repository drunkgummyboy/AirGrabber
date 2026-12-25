# AirGrabber 2.0

Python 3.13 desktop app: customtkinter 6 + async-tkinter-loop, aiosqlite, httpx, Pydantic v2, Pillow.
`airgrabber.py` is the legacy 1.x monolith — reference only, never edit or import it.

## Commands
- Run: `python main.py` or `pythonw main.py` (data in `%LOCALAPPDATA%\AirGrabber`; override with env
  `AIRGRABBER_DATA_DIR`). Missing/outdated `requirements.txt` packages are pip-installed at launch.
- Server: `python main.py --server` runs AirGrabber without a window (`app/server_mode.py`; plan in `docs/docker/`):
  the phone connection is its only way in; it ends on Ctrl+C / SIGTERM. A plain start takes over as the window, a
  hand-over restarts it as the hidden window; a ready update is installed at 04:00.
- Tests: `python -m unittest discover -s tests -t .` (stdlib unittest; no pytest)
  On the owner's PC everything that can open a window (tests, builds) runs through `python -m tools.quiet_run -- COMMAND`
  (a desktop of its own), so nothing flashes on their screen.
- Types: `python -m mypy` (config in `mypy.ini`, strict) — must report no issues; `tests.yml` pins the mypy version (a newer one is
  tried here first)
- Import 1.x JSON data: `python -m tools.import_legacy [LEGACY_DIR] [--db PATH]`
- Release: bump `__version__` in `app/__init__.py`, run `python -m tools.sync_repo CLONE` into the git clone
  of github.com/drunkgummyboy/AirGrabber (kept outside Google Drive), review `git status`, commit, push to
  the `candidate` branch first. Installed copies only read `main`: push `main` only once `.github/workflows/tests.yml`
  is green on `candidate`. Users install with `install.ps1` (one-liner in README.md) and update from Settings.
  Its notes (`app/whats_new.py`): a big feature = a `Feature` + a picture drawn in `tools/whats_new_art.py`, no
  words; smaller = a line. Only the newest release's pictures stay in `app/assets/whats_new`, older Features go with them.
  Since 4.0.0 the Windows desktop app ships with the update: the Apps team builds it (release flavour, no
  `-Pnightwatch`, packageVersion = the release) into `%LOCALAPPDATA%\AirGrabberCompanion-dev\releases\<version>\desktop`;
  `python -m tools.desktop_release <that folder> <version> --out <dir>` packs `AirGrabber-desktop-<version>.zip` and
  `desktop_release.json`. The zip goes to the `desktop-app` GitHub release (`gh release upload … --clobber`), the json
  to `app/desktop_release.json` in the clone only: this folder keeps none, so test kits and the Nightwatch copy never
  fetch an app. A zip that `main` names is never replaced (installed copies check its checksum): a changed app is a new
  version. Uploads (the desktop zip, the phone APK + version.json on the `phone-app` release, the away helpers on
  `away-helper-1`, whose hashes and `ASSETS_PUBLISHED` go in only together with that upload) only with the owner's OK.
  Since 4.1 the phone app comes from its PC: the Apps team's release APK + version.json go through
  `python -m tools.phone_release <folder> <version> --out <dir>` (writes `AirGrabber-Companion-<version>.apk` and
  `phone_release.json`; refuses another or a Nightwatch version). With the owner's OK: the versioned APK to the
  `phone-app` release (never replaced once `main` names it: a changed app is a new version), plus the plain
  `AirGrabber-Companion.apk` + `version.json`, replaced (first installs and 4.0.0 phones). The json goes to
  `app/phone_release.json` in the clone only. Upload before pushing `main`. `tools.sync_repo` replaces the clone's
  `app/`: after it both json files (`desktop_release.json`, `phone_release.json`) go back in, changed or not.
- Docker image: `docker/` (Dockerfile; requirements-server.txt = requirements.txt minus the window's packages, checked by
  tests/test_docker_files.py; compose.yaml) and `.dockerignore`, built from the root (`docker build -f docker/Dockerfile .`).
  `tools/sync_repo` publishes them, `APP_ENTRIES` doesn't (installed copies never see them). In the image
  (`AIRGRABBER_IN_IMAGE=1`, `config.in_image()`) there is no package check at start. The image workflow
  (`.github/workflows/server.yml`) isn't in the repository yet: publishing to ghcr waits for the owner's OK. In the
  image the app never updates itself (`updates.installable` False; the phones hear "update the container"), and
  `app/image_guard.py` keeps each database's copy in `<data>/.previous` before a migration and puts the right one back
  when an older image starts.

## Rules
- `main.py`'s top-level imports, `app/__init__.py`, `app/config.py`, `app/bootstrap.py`, `app/update_guard.py`,
  `app/single_instance.py`, `app/identity.py`, `app/i18n.py`, `app/i18n_nl.py`, `app/i18n_nl_forge.py`,
  `app/db_guard.py`, `app/desktop_install.py` and `app/store_move.py` run before the package check, so they must stay stdlib-only. Import third-party packages
  from `main._run` onwards.
- The Windows desktop app (4.0.0; Kotlin, the AirGrabber Companion repo's `desktop/`) replaces the window on Windows: a
  client of the phone server on 127.0.0.1 (this-pc.json). `app/services/desktop_app.py` fetches the version
  `app/desktop_release.json` names (size capped, sha256 checked, from `background.py`'s list) and writes HKCU\Software\
  AirGrabber `DesktopApp` / `ServerStart`; `app/desktop_install.py` swaps it in only while the app's mutex is free,
  keeps one version back, and puts that back after two starts that never reached hello. The way back to the old
  window is `<install>\.use-window` (Settings › Updates & backup). Only on Windows, never in the image or a folder with
  `tests/`; logs give versions only, never a URL, path or exception text.
- All user-visible text goes through `t()` (`app/i18n.py`; `tn()` for one / more, `N_()` for a text kept in
  a constant, translated where it is shown; placeholders as `t("… {name} …", name=…)`, never an f-string
  inside `t()`): add the Dutch entry to `app/i18n_nl.py`, for `app/forge` to `app/i18n_nl_forge.py` (merged
  into one lookup; tests/test_i18n.py checks both ways, a text in one catalog only). Log
  messages, `install.ps1` and `app/bootstrap.py` stay English. The language is set once at startup.
- An installed copy is only `main.py`, `requirements.txt` and `app/` (`APP_ENTRIES` in `app/services/updates.py`
  and `install.ps1`): runtime files belong under `app/` (images in `app/assets`). Installed copies only see a
  release whose `__version__` is higher. A folder with `tests/` (this one) never updates itself.
- An update keeps what it replaced in `<install>/.previous` with a copy of the databases (`app/update_guard.py`):
  two starts that never got going, or Settings' "Go back to version …", put it back; that version is then
  skipped. So a migration must leave nothing an older version's start can't survive, beyond `user_version`
  (a newer `user_version` is what makes the database go back too, the newer file kept beside it).
- The databases' safety (`app/db_guard.py`, stdlib only; its words and notices in `app/services/db_safety.py`; owner's
  OK 2026-12-18): `main.py` calls `db_guard.at_start` right after `update_guard.before_start`, before anything opens a
  database: one set of files each, `quick_check`, a damaged file set aside as `<name>.damaged-<date>` and rebuilt
  (salvage, filled from the newest good backup, else that backup, else new), then told once (`database_repaired`,
  `database_damaged`: both in `KEPT_KINDS`). `<data>/backups` (daily, last 7, each copy `integrity_check`ed) holds keys
  and passwords: this PC only, never in an export or a server-move bundle. A copy of a live database goes through
  SQLite's backup API (`db_guard.copy_database`) and is never kept damaged; on the Microsoft Store's Python the
  databases use `journal_mode = DELETE`. Logs give names and counts, never a path or row. Who may do what is never put back
  from a backup (`ACCESS_TABLES`, `DEVICES_KEY`; owner 2026-12-23): after such a repair the devices pair again.
- `install.ps1` must run in Windows PowerShell 5.1 under `irm | iex`: no `&&`/ternaries/`??`, and no `exit`.
- The Microsoft Store's Python (`app.config.store_python`) writes AppData into a private copy other programs
  can't see: a data-folder file handed to another program goes as its `os.path.realpath`. install.ps1 skips that
  Python and brings its library over once (`Copy-StoreData`).
- Moving off the Store's Python (`app/store_move.py`, owner 2026-12-22 "Yes, move it itself"; wire and behaviour in
  docs/companion/2026-12-22-store-python-move.md): at the first start of a version on the Store's Python (never a folder with
  `tests/`, the test copy, the image, or a hand-over's start) after the instance lock and `update_guard.before_start` and
  before any database opens, `main.moved` finds a normal Python 3.13 (`py -0p`, `%LOCALAPPDATA%\Programs\Python`,
  `%ProgramFiles%`, the PATH; 64-bit, tkinter, not under windowsapps) or installs one (winget `Python.Python.3.13`, user scope,
  silent), pip-installs `requirements.txt` into it (the required ones in one go, the optional ones apart), and runs
  `main.py --moved-from-store <the Store's private folder>` on it: that process (a normal one, so it sees the real
  `%LOCALAPPDATA%`) copies the library over — only what is missing, never over existing data, databases last through
  `db_guard.copy_database`, the Store's folder never changed or deleted — and `app/services/store_move_links.py` points the
  Start-menu / desktop / Startup shortcuts that start this install at the new pythonw (target only; PowerShell). Then the new
  pythonw is started once with this start's arguments and the Store's process ends. Open with, the right-click menu and the
  desktop app's `ServerStart` are not rewritten by the move: each writes itself at the new Python's first start.
- Guard rails: the Store's Python is never uninstalled; one try per version; any failure leaves things as they were
  (failure words: python / packages / data / data_exists / start / other, kept in `<data>/store-move.json` with `tried`,
  `result`, `told`) and is said once (window status bar + tray, Settings › Updates & backup box, the phone's
  `GET /v1/windows` `store_python` box: `failed`, `can_move`) with a "Try moving again" button (the window's, and
  `POST /v1/windows/store-python/move`, `here_only`, 202 / 409 `failed`; hello `store_python_move`; the button writes
  `store-move.retry` and restarts); a start that still comes in through the Store's Python after a move is forwarded
  (`main.forwarded`); `update_guard`'s go-back still works (the start count is burnt, not hidden). Safe moment only: with
  `data_exists` (a library already in the real folder, not one this move made — `moved-from-store.json` is its marker, and a
  retry sets a library the marker lists aside as `<name>.replaced-<stamp>`, `-wal/-shm/-journal` with it) the move stops.
- Lookups never trust the working folder (security review, 2026-12-23): `py` and `winget` are found over the *absolute* PATH
  entries only (`NoDefaultCurrentDirectoryInExePath`, an absolute answer only), run with `cwd` = the system folder; the probe
  runs `python -I`, pip `-P`; `Installer(cwd=…)` in `app/bootstrap.py` carries it. A long step ends after 20 minutes
  (`bootstrap.run_commands(timeout_s=)`). Logs: steps and states only; pip's and winget's own words go to
  `<data>\logs\store-move.log` and are deleted after a success. Tests fake winget, pip, the registry, the shortcuts and the
  process (`tests/__init__.py` refuses `store_move.real_ports`): never a real install.
- Install AirGrabber again (`app/services/reinstall.py`, owner 2026-12-23):
  Settings › Updates & backup's "Install AirGrabber again…" (the old window; confirm first) and `POST /v1/windows/reinstall`
  (this PC only — a loopback peer, never a remote or away phone — and the manager right; 202 `{"started": true}` or 409 `failed`
  with one sentence; hello `reinstall`) open a *visible* Windows PowerShell 5.1 window (the system's own, started from the system
  folder, `-NoProfile -Command`, one argument of fixed text: no folder or user data in it) that waits up to 180 s until no process
  of this install's folder is left (server, window, desktop app, Beam's host), then runs the README's command against
  `updates.BRANCH` — `irm …/install.ps1` through `[scriptblock]::Create` — with the switches that keep the person's choices
  (`-NoQBittorrent` when downloads go to a program on a NAS / another PC, `-NoProwlarr` when `prowlarr_builtin` is off; never
  `-NoVLC`, a missing 64-bit VLC is the point); install.ps1 starts AirGrabber again and never touches the data folder. AirGrabber
  ends itself once the answer has left (`ServerControl.stop_soon`, or the window's `quit_app`). Python never downloads or runs
  the installer itself. Offered only on Windows, never in the image, a folder with `tests/`, the Nightwatch copy or a copy that
  can't update itself (`updates.installable`), and only for the installer's own folder `%LOCALAPPDATA%\Programs\AirGrabber`; not
  while a standalone player runs from that folder (409). Logs: states only, never an address, folder or command line; tests fake
  `reinstall.start_window` (`tests/__init__.py` refuses the real one): PowerShell and install.ps1 are never run for real.
- One asyncio loop drives Tk (async-tkinter-loop). No threads, executors or UI queues for I/O:
  await httpx/aiosqlite directly, then update widgets. CPU-heavy Pillow work goes through `asyncio.to_thread`.
- The one exception: the tray icon (`app/ui/tray.py`, pystray) runs its own Win32 message loop on a daemon
  thread. Its callbacks may only hand work to the loop with `loop.call_soon_threadsafe` and never touch Tk.
  And the quit watchdog (`app/ui/quit_watchdog.py`, 2026-11-09): armed once quitting starts, it logs every
  thread's stack and ends the process if closing takes over a minute; it touches neither Tk nor the loop.
- The player (`app/media_player.py`, `app/media_player_window.py`) is a separate process, so it may use threads and
  libVLC while the app's side (`app/ui/media_player.py`) keeps the one loop. The Plex token never reaches the player
  (command line, stdin or log); it gets a file path (often a share), or, from the standalone host (`app/player_host/`,
  stage 4; owner's OK 2026-11-29), a play link from the AirGrabber server (home network, its 6 h token), never any
  other URL, and makes no requests of its own; it logs no paths, links, file names or titles. python-vlc is optional (below `# optional`); without it ▶ Play falls back to
  VLC / Windows' player.
- A plain second start waits for the running copy's answer (`single_instance.show_running`); a copy that
  is quitting gives none, and the new start waits for it to close, then runs (before, nothing opened).
- GC guard (D6, adopted 2026-11-08 after F-28's soaks had said no): `app/ui/gc_guard.py`, started in `main._run`: automatic GC off,
  the Tk thread collects on a timer. A collection on aiosqlite's thread had freed a Tk font there and hung that thread
  for good in `Font.__del__` (every search and grab froze). Never turn automatic GC back on; keep Tk images made and dropped on the loop.
- Settings (`app/ui/settings_dialog.py`, pages in `app/ui/settings_pages_registry.py`, opens on Overview's cards,
  `app/ui/settings_overview.py`, which never start Forge): every change stores itself (`app/ui/settings_commit.py`).
- The background loops are listed once, in `app/services/background.py` (`TASK_NAMES`, `start_background`), used by
  both the window's `_start` and the server: add new loops there, not in `_start`. What a window would have said goes
  to `services.notices` too (`GET /v1/events`, long-poll, the last 200, in memory only). Nothing on the `--server`
  path imports tkinter, customtkinter, async_tkinter_loop or pystray (tests/test_server_mode.py checks it); there
  gc_guard runs as `start_on_loop`. The phone API's `api_version` stays 1 (the Companion refuses any other): new
  abilities are hello keys.
- Linux (the Docker image): Windows-only calls stay behind `sys.platform` checks; this machine's POSIX folders are
  understood by `pc_path`, `plex_folder`, playback's path pairs and `same_folder`; the single-instance lock is an flock
  on `<data>/airgrabber.lock`.
- Move to a server (docs/docker design 5), hidden for everyone until the Docker image is ready (`SERVER_MOVE_SHOWN =
  False` in `app/services/server_move.py`, owner 2026-11-22; Settings gets it through `server_move.shown()`, so neither
  "Move to a server…" nor "This PC's background work" shows while it is False): `server_move.py` makes
  `<data>/server-move-*.zip` (manifest, both databases without `plex_*` / `client_only`, the phone identity, optional
  posters). `app/server_import.py` takes `<data>/import/*.zip` in at a `--server` start, before anything opens the
  databases and never over an existing one, rewriting this PC's paths through `server_paths.to_server`; logs give
  counts only. `Settings.client_only` (this PC's, off by default): the window starts no background work.
- UI code starts coroutines only via `app.ui.tasks.spawn` / `async_command` (they log + report failures).
  Nothing may spawn before the loop runs (see `MainWindow.async_mainloop`).
- Layers: `app/ui` → `app/services` → repositories (`app/database.py`) and API clients.
  UI never imports `app.database` or httpx. All SQL lives in `app/database.py` and `app/forge/db/`
  (MediaForge's own `forge.db`).
- Forge (`app/forge`, MediaForge inside AirGrabber; plan and decisions in `docs/forge/`) is a page of the main
  window (`Mode.FORGE`, `app/forge/ui/page.py`, `docs/forge/PAGE.md`), built at its first visit by `ForgeHost`;
  there is no Forge window. It isn't a BaseView (`_visible_view` is None on it). What it binds on the main window
  (the queue's keys, Escape) acts only while it is on screen and never from a text field. `app/forge/ui` →
  `app/forge/services.py` → `app/forge/db` and `app/forge/clients`; `app/forge/ui` never imports
  `app.forge.db`, `app.database` or httpx; non-UI Forge code never imports tkinter / customtkinter.
  guessit is the one optional package Forge needs (below `# optional` in requirements.txt), imported only
  inside `app/forge/core/parser.py`'s functions; no tkinterdnd2, no aiohttp. Tests in `tests/forge/`
  (`tests/forge/base.py`). Its Dutch is the second catalog, `app/i18n_nl_forge.py`. yt-dlp / ffmpeg go
  to `AppPaths.forge / "tools"`, never under `app/`. They come with AirGrabber (`app/services/media_tools.py`, owner's
  decision 2026-11-21): install.ps1 runs `main.py --fetch-tools`, and a start that lacks them fetches them in the
  background (`MediaTools.run`, started from `app/services/background.py`, retried hourly), checksum-verified; the trailers' fetch
  is the same one (one lock per tools folder). Their names are `media_tools.FFMPEG` / `FFPROBE` / `YTDLP` only; away
  from Windows ffmpeg / ffprobe are the system's (`ffmpeg_bin`: the image's own) and only yt-dlp's Linux build
  (`yt-dlp_linux` / `_aarch64`) is fetched. Explorer drops (`app/forge/ui/file_drops.py`, attached to
  the main window at its start) are ctypes on the Tk thread behind a seam (tests: fakes). Its Series / Movies
  folders are marked in Settings → Folders' lists (carried once, `folders_carry.py`).
- The bridges between AirGrabber and Forge (phase 2): no SQL across `airgrabber.db` and `forge.db`.
  Forge's move records (`ForgeMoveService`, `app/forge/core/moves.py`) reach AirGrabber only through
  `app/services/download_status.py` (where a grab was moved, matched by a film's TMDB id or the
  release name; a moved grab shows as finished whatever its torrent program says). There is no
  index of Forge's library and no "have it" from it (removed by the owner's decision, 2026-11-02); the user's own
  folders count only through the folder library (below), which reads them itself. AirGrabber's start
  imports Forge's types only under `TYPE_CHECKING`; these log ids and counts, never a file's path.
  The other bridge: `app/services/plex_scans.py` hears the same move records and has Plex scan
  the folders they went to (`PlexService.scan_folders`).
- Another bridge, one way: MediaForge's matcher (`app/forge/core/matcher.py`, `GrabLookup`; wired in `app/forge/runtime.py`)
  asks `app/services/grabbed_titles.py` which show or film AirGrabber grabbed a finished download for, from the download
  history (AirGrabber's own repositories: still no SQL across `airgrabber.db` and `forge.db`; Forge imports AirGrabber's models
  only under `TYPE_CHECKING`). A file named like a grabbed release, or carrying a grabbed show's or film's name in the grabbed
  season / episode, is that title; less than that, or two titles that fit, is no answer and the file is looked up by its
  name as before. So a download of AirGrabber's own no longer waits for the owner to say what it is. Logs nothing: titles and
  file names stay private.
- Where a watched download goes: the first on rule from the top that holds and fits it (`app/forge/core/rules.py`,
  forge.db's `rules`, v5; `RuleService`), by its preset + changed extras to its destination (a library folder, another
  folder, or sorted inside its watched folder); a file no rule fits is left alone. A rule's destination is never
  watched; a Stays rule's past outputs (move records) never come back. Nothing moves unseen: what a new Automatic rule
  or folder, or an un-pause, finds already there waits as Manual once (`manual_once`, kept across restarts). Logs never
  name a folder or a rule. `ForgeSettings`' `watch_folders` / `series_preset` / `movies_preset` are read only by the
  one-time carry-over; `automatic` "off" is the pause switch. Files added by hand: a preset's `move_to_library` extra
  (`app/forge/core/library.py`'s `route_inputs`; one-time `carry_move_option` ticks Series (Folder) and Movie (Folder)):
  on, to the Series / Movies folder, whose absence leaves the file alone and says so; off, renamed where it is. The
  queue's band says which ("📦 Moves to" / "📁 Sorted in", "Rule: …").
- Subtitles are MediaForge's (`app/forge/core/subtitles.py`, `services.subtitles`): a preset's Subtitles
  extra (right after a rename, on every route, through the executor; a failure never touches the
  rename) and CC ▾ on the queue's done bands and History's rows, drawn on the list's canvas. One try,
  no background checks; the disk is the only memory (no table in `forge.db`); a fetched subtitle is
  journaled in its video's run, so Undo takes it along. The settings stay in AirGrabber's `Settings`
  (same fields, through `airgrabber_settings`); `subtitles_enabled` / `_mode` / `_for` are read only by
  the one-time `carry_subtitles`. `subtitles_folder` is the Folders page's "Finished downloads"
  (Forge's watching, free space, "Open the folder"). `subtitle_files` / `subtitle_grabs` stay in
  `airgrabber.db`, unread and unwritten.
- The old MediaForge's project folder (`…\scripts\MediaForge`) is read-only reference, like `airgrabber.py`.
  Its install and data (`%APPDATA%\MediaForge`) are only read by `app/forge/migration.py` (a snapshot)
  and its uninstaller only started by `app/forge/old_install.py` on the user's click; tests hide both.
- Explorer's "Open with" AirGrabber player (`main.py --play FILE`, handed over like `--forge`; a first start
  stays hidden and leaves when the player closes, D5's rule) is written only by `app/services/open_with.py`, under
  HKCU\Software\Classes only (ProgID `AirGrabber.Video` + each video extension's OpenWithProgids), never a default,
  UserChoice or another copy's; tests/__init__.py refuses the real writers. Such a file never reaches Plex; its
  place is kept by a hash of its path only (`app/services/local_files.py`). The server writes it too
  (`server_mode.run` spawns `open_with.apply`): with the desktop app no window starts.
- Right-click hand-over: `main.py --forge [--confirm] …` hands its request to a running AirGrabber
  (`app/single_instance.py`) before logging and the package check, so that path stays stdlib-only. A plain
  request shows the main window on MediaForge's page; a confirm request only its confirm window, and a start for
  it leaves when the last one closes unless it stays in the tray (D5, `quits_after_forge`).
- MediaForge's Explorer right-click menu is written only by `app/forge/context_menu.py`, under
  HKCU\Software\Classes (`*\shell\MediaForge`, `Directory\shell\MediaForge`) only, never over a menu
  that starts another copy or program (the old MediaForge's only by the import); tests use a fake
  registry (`tests/forge/base.py` patches the real writers). On for a new install (`--forge-menu on`).
- The UI consumes only frozen Pydantic models from `app.models`; API JSON is validated into models at the boundary.
- Widgets touched after an `await` may be gone: views cancel their tasks in `destroy()`; long-lived async
  widget code checks `winfo_exists()` first.
- CTk scales widget sizes by the DPI factor (150% on the dev machine); images handed to `CTkImage` should
  be rendered at physical size (`ctk.ScalingTracker.get_widget_scaling(widget)`) to stay sharp.
- Colours are (light, dark) token pairs in `app/ui/theme.py` (Settings → Looks → Theme: Follow
  Windows / Dark / Light, switched live); reuse them instead of new hex values. Buttons without a
  colour fill need `text_color=theme.BUTTON_TEXT`. What CTk doesn't repaint (plain Tk, canvas
  items, ttk, Pillow-baked images) takes `theme.pick(token)` and repaints on a switch
  (`theme.on_mode_change`, or the CTk widget's own `_set_appearance_mode`). Tabs: `widgets.Tabview`.
- Never call live APIs from tests: use `httpx.MockTransport` and `tests/fixtures/`.
- A .torrent holding a program (`.exe` and the like) never leaves `DownloadService._obtain`
  (`app/services/torrent_files.py`, `ProgramInTorrent`): malware dressed up as a video. Magnets can't be read first,
  so a release caught once is remembered by its info hash (`Settings.refused_hashes`) and never sent again.
  Magnets sent to the remote program (REMOTE's, FOLDER's fallback) are watched by `app/services/program_guard.py`
  (`DownloadService.subscribe_magnets`, started from `app/services/background.py`; 2 s for 2 min, 10 s to 30 min, 60 s to 24 h;
  the last 24 h's grabs picked up after a restart). When the task's file list (`RemoteTaskFiles.file_names`) holds a
  program (`torrent_files.program_suffix`), it removes the task with its files (`remove_with_files`; Download Station
  keeps a finished file and the notice says so), adds the hash to `refused_hashes`, takes the grab out of the history
  (`HistoryRepository.forget`) and tells the user; the main window then fetches it again without that release. Logs
  give the release title only, never a hash, link, task or file name.
- qBittorrent's settings file (`%APPDATA%\qBittorrent\qBittorrent.ini`) is changed only by
  `app/services/qbittorrent_setup.py`: just the "Add new torrent" dialog keys (and its look's and
  Web UI's keys, below, and, for Settings › Folders' "Set up my library…" (`app/services/library_setup.py`, owner's
  request 2026-12-01), the save folder: `[BitTorrent] Session\DefaultSavePath` / `[Preferences] Downloads\SavePath`;
  while AirGrabber's own qBittorrent runs it goes through the Web UI's setPreferences `save_path` instead), only while
  qBittorrent isn't running, the original backed up once; never
  accept its legal notice for the user. Settings' "Reinstall qBittorrent…" (winget `--force`) only
  while it isn't running; its Clean start renames that folder and `%LOCALAPPDATA%\qBittorrent`
  aside (`set_aside`), never deletes them. install.ps1 installs qBittorrent only when Windows has no
  torrent program (`-NoQBittorrent` skips it) and sets it up through `main.py --setup-qbittorrent`; it also fetches the
  video tools through `main.py --fetch-tools` (a failure is only a line). It installs VLC (owner 2026-12-20) when
  the player finds no 64-bit one (`Find-Vlc` mirrors `app/vlc_lookup.py`, a test compares them; a 32-bit-only VLC
  counts as missing and is never forced over: a failed install is one yellow line): winget `VideoLAN.VLC` x64,
  silent, after qBittorrent; `-NoVLC` skips it; success is what `Find-Vlc` sees after; uninstall.ps1 never removes VLC. New settings start at qBittorrent
  (`remote_kind`); stored settings without the key keep Synology (`stored_settings`). `app/windows_user.py` (stdlib only)
  is what Windows says about the user: the Downloads folder (known folder) and the Desktop folder (`desktop_folder`, for the shortcuts the Store-Python move points) for new settings and qBittorrent's default
  save folder; tests never read this PC's (tests/__init__.py fakes it).
  AirGrabber may register qBittorrent for magnet links / .torrent files (`QBittorrentLinker`,
  app/services/torrent_app.py) under HKCU\Software\Classes only (never UserChoice or HKLM), and
  only when no other torrent program is set; tests use a fake registry.
  The Web UI for AirGrabber (`app/services/qbittorrent_webui.py`, both key sets: `[Preferences]
  WebUI\…` for 4.2–5.2, `[WebUI]` for 5.3+): on, 127.0.0.1 only, a free port, user `airgrabber`, a
  PBKDF2 password, LocalHostAuth on; never over a Web UI of the user's own. AirGrabber is pointed at
  it (REMOTE, `app/services/qbittorrent_local.py`) only from APP mode, its own, or a new install —
  never over a NAS / folder the user chose — and starts qBittorrent when that one isn't running.
  The generated password is `remote_password`: never logged. Tests use temporary files, a fake
  process check, fake starters and ports; never start qBittorrent.
- AirGrabber's own Prowlarr (`app/services/builtin_prowlarr.py`, owner's OK 2026-12-09; a new person never installs
  Prowlarr): the portable release (GPL-3, unmodified, `PROWLARR_VERSION` + sha256 per `ASSETS`: Windows x64 / x86,
  Linux x64 / arm64) is fetched from GitHub into `<data>\prowlarr` (`bin`, `data`), never under `app/`, checksum-verified,
  one lock, retried hourly, started from `app/services/background.py` (`prowlarr` task, same shape as `media_tools.py`).
  `BuiltInProwlarr.run()` writes its config.xml first (127.0.0.1 only, a free port, a generated ApiKey, no sign-in for
  local addresses, its own updater and analytics off) and starts it as a child of the loop (no threads; hidden window,
  `-nobrowser`, `-data`), ends it on quit or server stop, and a Windows job object (`process_job.py`) ends it with a
  crashed AirGrabber (POSIX: a leftover is reaped by pid file). Not when `client_only`, `prowlarr_builtin` is False
  (`install.ps1 -NoProwlarr` stores it through `main.py --builtin-prowlarr off`; Settings' Install brings it back), or
  this PC already has a Prowlarr: an installed one (`%ProgramData%\Prowlarr\config.xml`) or a URL / key in Settings that
  isn't ours always wins (`foreign()`). Once Settings points at ours it stays ours. `ProwlarrSetupService` connects and
  seeds CURATED sites as for any Prowlarr (`attach_builtin`), through the built-in's `ready` hook. A search skips a
  still-starting built-in ("starting"), never waits. The API key is a secret: `X-Api-Key` header only, never logged, nor
  any URL, port, path or exception text. install.ps1 asks nothing and installs nothing (`-Prowlarr` is accepted, does
  nothing); uninstall.ps1 always removes `<data>\prowlarr`. In the image the pinned Linux build is fetched into
  `/data/prowlarr` at runtime (`libsqlite3-0` is in the image). Tests fake the fetch, the process and HTTP: never a real
  download or Prowlarr.
- AirGrabber's own FlareSolverr (`app/services/builtin_flaresolverr.py`, owner's OK 2026-12-18; behind a switch,
  `Settings.flaresolverr_on`, off by default, this PC's own, never in a backup): the Windows x64 / Linux x64 builds
  (MIT, `FLARESOLVERR_VERSION` + sha256 + exact size per `ASSETS`; no arm64: `not_available`) are fetched from
  GitHub into `<data>\flaresolverr` only after the switch is turned on (~380 MB; never under `app/`,
  checksum-verified, size-capped, one lock, retried hourly), run as a child of the loop (`background.py`'s
  `flaresolverr` task, `HOST=127.0.0.1` and a free `PORT`, hidden, job object / pid file, ended with its Chrome:
  `end_tree`), never when `client_only` or when the Prowlarr in use isn't AirGrabber's own. Once it runs,
  `prowlarr_setup.attach_flaresolverr` gives AirGrabber's own Prowlarr (never another) a proxy of ours and a tag
  of ours, and once the sites of `FLARE_CURATED` tagged with it; switching off ends it, `detach_flaresolverr`
  takes out the proxy and the sites that still look as added (our tag alone, our priority, no address of
  their own), and `<data>\flaresolverr` is deleted (`uninstall.ps1` too). `Settings.flaresolverr_seeded_set`
  says what is in that Prowlarr (above 0 until it is taken out). The apps: `GET|PUT /v1/search-sites/flaresolverr`,
  hello's `flaresolverr`, notice `flaresolverr_changed` (managers). Logs give states and counts, never a URL,
  port, path or exception text; tests fake the fetch, the process and HTTP: never a real download or FlareSolverr.
- FlareSolverr's browser runs with `LANG=en_US` (Cloudflare answered a Dutch one with a check FlareSolverr didn't recognise).
  `Settings.flaresolverr_added` / `flaresolverr_failed` (this PC's, in `backup.MACHINE_FIELDS`: left out of a backup)
  say which `FLARE_CURATED` sites Prowlarr has and which could not be added; the failed ones are asked again at each start of
  FlareSolverr and once a day (never within 10 minutes of the last try); `GET /v1/search-sites/flaresolverr` lists both. Both
  empty = nothing written down yet. Prowlarr's own test is waited for in full (200 s); a retry that isn't finished says so, and
  the bell treats a slow Prowlarr as no warning.
- The TMDB v3 key travels as a URL parameter and Prowlarr's `TorrentRelease.download_url` embeds its
  API key: never log request URLs or release objects, never put `str(httpx_exc)` in messages, and keep
  the `httpx`/`httpcore` loggers at WARNING (`app/config.py`). DSM passwords go in POST bodies only, and so does the sid, except
  a `.torrent` upload, whose address carries it too (DSM 6.2 reads it nowhere else; `_Session.call`); no request address is logged.
  The remote programs' status calls (Downloads page) keep their sign-in (DSM sid, qBittorrent
  SID cookie, Transmission session id) in memory only, never logged or shown; a task's link
  (magnet / `uri`, may hold a tracker passkey) is read for its hash or file name and dropped.
  OpenSubtitles: AirGrabber's one API key (`APP_API_KEY` in `app/forge/clients/opensubtitles.py`) ships
  with the app and is public, but is still never logged; it travels in the `Api-Key` header. A user's
  own key (`opensubtitles_own_key`, replaces the shipped one when filled in) is a secret: header only,
  never in a URL, message or log. Signing in with an account is optional: the password only in the
  /login POST body, the session token in the `Authorization` header and in memory only; /download's
  temporary links are never logged.
- Plex (`app/services/plex.py`): sign-in only through Plex's PIN flow (never a password). The token
  (`plex_token`) is a secret: the `X-Plex-Token` header only, never in a URL, log line, message or
  exception text; never in a backup, not even with keys and passwords (`MACHINE_SECRETS` in
  `app/services/backup.py`; all `plex_*` settings are this PC's). A Plex Home or shared server's own token (plex.tv's
  `accessToken`, `plex_server_token`; `server_token()`) is the same secret: plex.tv calls take the account's token, the
  server's calls its own when it has one; it is in `MACHINE_SECRETS` too. Connections are tried in `connection_order`,
  each local connection's plain `http://address:port` last (routers that block `*.plex.direct`); the
  `/identity` check that verifies a connection is asked without the token. Phones get hello's `plex.uri` (the PC's own
  address, https first) and `lan_uri` (plain http on the LAN, `app/services/phone/plex_address.py`): the token goes to an
  http address only after its `/identity` answered with this server's id. ▶ Play / the cast stream find a Plex
  file as Plex names it (a Windows path), then through the path pairs `playback.path_pairs` learns (a known folder,
  Settings → Folders' or MediaForge's of either kind, whose ending is a library Location's: the leading parts that
  differ, e.g. /volume1 ↔ \\nas\; worked out per lookup, never stored; logs give counts only), then in Settings →
  Folders' folders (read-only existence checks, whatever the
  switch), then in MediaForge's folder; each folder in its own thread within FIND_TIMEOUT_S; a folder that doesn't
  answer is TIMED_OUT, never "not in your folder". Plex requests never follow redirects,
  their URLs are never logged, nor `str(httpx_exc)`. Logs give ids and counts only. What counts as
  had is what is in Plex (`plex_episodes` / `plex_movies`, replaced per Plex check) or in the user's
  own folders (`folder_episodes` / `folder_movies`, replaced per folder check), or what left the
  folders less than `GONE_GRACE_DAYS` (3) ago (`folder_gone`: moved by hand, Plex hasn't scanned it
  yet); `_IN_LIBRARY` in `app/database.py`. Neither source's check, Plex's Disconnect nor "Count what's
  in them" off touches the other's rows. Without a library (`has_library`, `app/services/library_source.py`:
  no token and the folders off) the UI shows no have / missing cues at all, not even for AirGrabber's
  own grabs (owner's decision, 3.1.0): no ✓, "missing", counts or manual marks (`have_episodes` is
  kept, never read). The words say where (`app/ui/library_words.py`): what Plex has "✓ In Plex";
  beside Plex, what only the folders have "✓ Downloaded"; with the folders only, "In your library".
  The download history keeps things from being fetched twice; with a library the calendar also
  marks a grab of the last 14 days that isn't had "✓ Downloaded" (on its way; older means it was
  deleted there). Connecting or
  disconnecting reloads the pages (`on_change`). Tests use `tests/fixtures/plex/` and MockTransport
  (`tests/plex_link.py` for settings with a token); never plex.tv or a real server.
- The user's own folders (`app/services/folder_library/`, docs/folder-library/): off until "Count what's
  in them" (`folder_library_on`; `folders_on` = on with a folder set), then counted beside Plex or
  without it; their lists are Settings → Folders' one list per kind (`app/ui/folders_page.py`).
  Read-only (never a file moved, renamed or deleted); each folder read in a thread under its time
  limit (`scan.py`), so a NAS asleep never holds the window and keeps its last result; logs give
  counts and kinds only, never a path, file name, title or TMDB id. Its rows: `library_files` and the
  `folder_*` tables (`db.folders`, FolderRepository, v13), never `plex_*`. The Library page's
  two shelves, Plex and Downloaded (`Shelf`), are merged only in "One list" (`Settings.library_view`, owner's
  choice 2026-12-10; docs/folder-library/2026-12-10-one-list-contract.md), by TMDB id; a show's or film's window has both
  together, each video played from where it is (`is_folder_video`): the folder copy where both have
  one, Plex's copy when the folder's isn't there. Tests: temporary folders and fakes, never a real
  NAS, Plex or TMDB.
- Beam's file mode (the standalone player on a file from Explorer, no token) may ask `POST /v1/play/file/subtitles`
  (owner's OK 2026-12-01): a loopback TCP peer only, plus the per-run `file_secret` from this-pc.json in
  `X-AirGrabber-File-Secret` (hmac.compare_digest; this-pc.json lives in the user's own %LOCALAPPDATA%, so other Windows
  users' processes can't read it); Windows only, 10 a minute, an absolute existing video file, and the server only writes
  `<stem>.<lang>.srt` beside it (MediaForge's rule). The path, name, language and secret are never logged. Without
  this-pc.json (the image, the Store's Python) file mode has no Find subtitles.
- The standalone host (`app/player_host/`) never ends in one status line: with no VLC engine (no VLC, a 32-bit one, or no
  python-vlc in that Python) `app/player_host/plain.py`'s host stays up and a ▶ Play opens the video in VLC / Windows' own
  player (`fallback.open_elsewhere`, stdlib only: the same order as the window's) and says why; the same when Beam's window
  doesn't come up. It opens only a video file of this PC the server named — an absolute Windows path (a drive or a share) with a
  video suffix — never a link, never anything else: a server's answer must not be able to start a program. `problem` lines
  carry an optional `why` word (`no_engine_` + `no_vlc` / `not_64bit` / `no_binding`); an unexpected crash is logged as kind and
  place, never its message. Settings' Play in = VLC arrives as the `play` line's `play_in` ("vlc"; anything else = Beam): in VLC
  when the file is on this PC and VLC is there, else Beam, saying so (`play_in_vlc_link`, `play_in_vlc_missing`). The Windows
  app sends it (owner 2026-12-22). Logs: kinds only, never a path, link or title.
- Beam round 5 (owner 2026-12-22; docs/player/2026-12-22-beam-round-5.md): a subtitle file dropped on it loads as the subtitle
  track; it writes down what happened (`media_protocol.HAPPENED_KINDS`, kinds only, an unknown kind is "something else"); Sound
  output (⋯; `sound_output` kept in the player's own settings file, never logged; `OutputLost` falls back to Windows'); Picture
  shape, Repeat (R) and Screenshot (S, `<Pictures>\Beam\Beam <date time>.png`, Pictures as Windows has it
  (`windows_user.pictures_folder`), the title never in the file name); in the desktop app it wears the app's accent: the host
  asks the existing `GET /v1/looks` (2 s at most; no answer: Beam's own colours) and hands only the accent's *name* to the
  player (`--accent-name`), which makes the colours itself; the host still imports no `app.ui`. Explorer's file mode keeps Beam's
  own colours. Casting from the PC: not done (owner).
- Problem reports hold the play trail (`app/services/problem_report.gather_extras`, used by the saved file, the phone's
  `GET /v1/report` and the sent, locked report): the player's `player.log` (+ `.1`, `.2`) and the desktop app's `desktop.log`
  (newest 200 KB each; the hosts log kinds and counts only, so no path, link or title is in them), and `play_facts` in about.txt
  (`app/services/play_facts.py`: `Beam engine: ok | no_vlc | not_64bit | no_binding`, `Desktop app registered: yes | no`,
  `Server start: ok | missing | unreadable | not_python | store_python | other_install`): each a word, never a path, address,
  name or number of the person's. Windows only; the reads are seams (`tests/__init__.py` swaps in an empty `collect_extras`: no
  test reads this PC's logs or registry).
- Pairing without a QR code (docs/docker design 6 / 6a). The desktop app on this PC pairs without a code
  (`app/services/phone/this_pc.py`): on an install with the desktop app only, each start of the phone server writes `%LOCALAPPDATA%\AirGrabber\this-pc.json`
  (wherever AIRGRABBER_DATA_DIR points; never off Windows, in the image or under the Store's Python) with the PC id,
  port, fingerprint and a one-time 128-bit `secrets` code, renewed after each use or 5 wrong tries, deleted when the
  server stops; `/v1/pair`'s `local_code` is taken only from a loopback TCP peer (`Request.peer_address`, never a
  header) and pairs a manager named "This PC". A device that can't scan pairs with a typed invite (`invites.py`:
  `XXXX-XXXX`, Crockford base32, 40 bits, single use, 5 minutes, 5 tries; `POST /v1/devices/invite`, managers only):
  the code never travels, only `invite_proof` (HMAC keyed with it over "device:" + the fingerprint the device sees),
  answered with `fingerprint_proof` (over "server:"). In the image, a start with no device paired writes a lasting
  invite to `<data>/pairing-code.txt` (0o600), deleted once a device has paired. `GET /v1/devices`, `PATCH` /
  `DELETE /v1/devices/{id}` (`manage.py`) are managers only; the last manager is never removed or demoted (409
  `last_manager`). hello gains `devices` / `invites`. No code, token, path or port is logged.
- Use it away from home (`app/services/away/`, helper source `helpers/away`; owner 2026-12-09): AirGrabber's own helper
  (Go, Tailscale's `tsnet`, userspace: no driver, service, admin right or firewall rule) is one more device on the person's
  own Tailscale account, which their phone reaches this PC through. A subprocess of the loop speaking JSON lines
  (`protocol.py`; an unknown line is dropped), run only while `Settings.away_on` and the phone connection run, never when
  `client_only`. Each tailnet connection reaches the phone server's / play links' ingress door behind a PROXY v1 line
  (`proxy_line.py`, 100.64.0.0/10 and fd7a:115c:a1e0::/48 only): that address is the peer, so a remote phone is never
  loopback (no pairing code, file secret, PC-only action or cast). Sign-in is Tailscale's own page, never a password of
  ours. The helper comes from the GitHub release `away-helper-1` into `<data>/tailscale/bin` (never under `app/`),
  size-capped, kept only if it matches `ASSETS`' SHA-256 (reproducible: `helpers/away/build.sh`); a changed helper is a
  new release name. `AIRGRABBER_AWAY_HELPER` names a ready-made one (the image's). When Windows' application control
  blocks it, Tailscale's own app may be offered (`tailscale_app.py`: winget on the person's click, one firewall rule for
  the phone port from 100.64.0.0/10 only, each behind a Windows prompt); AirGrabber never turns off or weakens any
  protection. Routes `/v1/away…` (managers only), hello's `away`, notice `away_changed` (not kept). Logs give states and
  counts only, never an address, link, account, key or exception text; tests fake the helper, process, HTTP and winget.
- Tracking on the tablet (contract docs/companion/2026-11-23-tracking-contract.md): `GET /v1/shows`, `PATCH` / `DELETE
  /v1/shows/{id}`, `POST /v1/shows/{id}/missing` (`{queued, left}`; `app/services/phone/shows.py`), with TMDB ids only
  (shows without one left out). They answer without a library (`library_free_routes`), except …/missing (409
  `no_library`). find/series/{id} also answers a show the phone's person follows, not only one found this run;
  coming-up's episodes carry `tmdb_id` and `episode_name`. Notices gain `shows_changed`; hello gains `tracking`.
- The phone connection (`app/services/phone/`, page `app/ui/phone_settings.py`, for the Companion app; design in
  `docs/companion/`): open to everyone since 3.23.0 (`OPEN_TO_EVERYONE` in `app/services/phone/service.py`, owner's
  decision 2026-11-20): every copy has its Settings page, but nothing listens until `phone_connection_on` (off at first),
  except on an install with the desktop app (HKCU\Software\AirGrabber `DesktopApp`, read only by `this_pc.py`'s
  `desktop_app_installed`): there the phone server alone listens on 127.0.0.1 while it is off (no finder, no play
  links; `PhoneService.local_only`, owner's OK 2026-11-22).
  Before, it was only on a PC whose data folder held `phone-connection.enabled` (`ENABLED_MARKER`); setting the constant
  back to False brings that back, with the hidden switch (seven quick clicks on Settings → Updates & backup's
  "Version …" write or delete that file, `switch_here`; while open, the clicks aren't bound: `can_switch`). The Companion
  app's download code (`app/ui/phone_app.py`; `PHONE_APP_URL` in `app/services/phone/companion_app.py`: the APK as the
  `phone-app` GitHub release's file, replaced per Companion version, uploaded only with the owner's OK; hello's
  `app_update` hands out its version.json and APK links). Home addresses and paired phones only (private IPv4,
  100.64/10, IPv6 ULA and link-local); only a token's hash is kept; the Plex token the server takes (`server_token`: a
  shared / Home server's own) only in `/v1/pair`'s and `/v1/hello`'s answers. Ports: the phone server tries
  `Settings.phone_port`, then 58760, 47760, a free one; the finder listens on 58761 and 47761; play links try 58762,
  47762, a free one; links name the bound port; hello says `play_port`. `firewall.py` asks Windows PowerShell (a
  subprocess of the loop, 20 s limit) whether the network is Public or a firewall rule blocks this Python; the page
  says so naming "Python"; its output (program paths) is never logged. A share that doesn't answer in time is 504
  `folder_timeout`, a file that is gone 404 (/v1/library…, the play-link POST, /v1/cast-stream); release links never leave the PC; the log gets no
  token, code, address or exception text. `cryptography` and `segno` are optional (below `# optional`), imported only
  inside `certificate.py`'s and `code_picture`'s functions; without them the page says so.
  Roles: each phone's own Library manager tick in Settings decides its role (the first phone pairs as one; `manager` in
  `/v1/pair` and `/v1/hello`; missing means manager, so a phone from before keeps its tabs). Settings also renames a phone
  and sets its person (`change_phone`). `/v1/settings` (`settings.py`, owner's OK 2026-11-21, contract
  `docs/companion/2026-11-21-phone-settings-contract.md`): a few shared `Settings` fields through `SettingsService.update`
  (manager phones only, all or nothing, the pause capped like the tray's by `auto_pause.longest_pause`) and the phone's
  own name (any phone) / person (managers) through `change_phone`; logs field names only. Send to phone (`sends.py`, `PUT /v1/on-phone`, design `docs/companion/2026-11-08-send-to-phone-design.md`):
  orders and each phone's last report in `Settings.phone_orders` / `phone_contents`, this PC's own, titles never logged; the Forge routes refuse others with 403 `not_manager`. `GET /v1/suggestions` is
  what the phone may fetch, without what is had (Plex's or the folders'); its genres are always in English with compound names split
  (`_TWO_GENRES`), since the phone joins them to Plex's by name. `/v1/shortlist` is tonight's shared list, this PC's own;
  a tap fetches by the row's id only, never by its text. `/v1/find` (`find.py`) searches TMDB by name; only what it found
  this run (TMDB ids, a film with `found: true`, a single episode as `found_episode`) can be fetched or followed; a TMDB
  id it no longer remembers (a restart) is asked of TMDB by that id, never by text, an adult title counting as not found,
  and kept as found (owner 2026-12-21; hello's `find_by_id`; TMDB out of reach is 502) (`/v1/follow` also follows a series the tracking pages handed out this run,
  `PhoneFind.remembering`, by its TVMaze id), and its log never gets the text, a
  title or a TMDB id; `/v1/person` (`person.py`) lists an actor's credits as find's results (found too, logged as counts only),
  and `downloading` items' `progress` reads only `DownloadStatusService.latest` (`progress.py`). No library, no phone app (owner, 2026-11-08; Plex or the
  user's own folders, `library_source`): without one the page is one line and no code is made, and every route but
  `/v1/pair` / `/v1/hello` answers 409 (`_needs_library`). A Companion that knows the folder library says so on every
  request (`X-Companion-Can: folder-library`, `knows_folders`); one that doesn't sees `no_plex` unless Plex is connected
  (old Companions see today's PC), one that does `no_library` without either. `hello` gives `library` (the main source:
  "plex" with a token, else "folders", else null), `folders` (`folders_on`, beside Plex too: the phone's Downloaded
  section), `plex` stays null without Plex, `api_version` 1. The folder library's routes (`library.py`, `/v1/library…`,
  contract `docs/folder-library/2026-11-16-companion-contract.md`) answer whenever the folders are on, with Plex or
  without (`_while_folders_on`; 409 `plex_library` only while they are off): lists
  from the database, every share read in a thread under `READ_TIMEOUT_S` (a share asleep is 504 `folder_timeout`,
  never a window that waits), places and watched marks the phone's own person's (`PairedPhone.profile_id`), never the
  PC's. Play links (`play_links.py`, for the phone's player and TVs): the ports above, plain http, home addresses only, a
  `secrets` token good for 6 h, in memory only; the link, its token, the address and the path are never logged.
  Phone-sized copies (`copies.py`, contract in the Companion's docs/2026-11-09-phone-sized-copies.md): a 4K film fetched
  from Plex into `<data>\phone-copies` (a folder library film's made straight from the PC's own file, `local_source`)
  and made 1080p HEVC with the video tools' ffmpeg on the first encoder that makes a tiny picture (`hevc_nvenc`,
  `hevc_qsv`, `hevc_amf`, else the processor's `libx265`; away from Windows (the image) NVENC, Quick Sync
  (`-qsv_device`), VAAPI (`/dev/dri/renderD128`; `devices: /dev/dri` in compose.yaml), then `libx265`; a card that fails a film falls back to `libx265`), one at a time; Send to phone takes
  a folder video's key (`movie:<tmdb>`, `episode:<tmdb>:<s>:<e>`; `_PHONE_KEY`), the copies a Plex ratingKey or `movie:<tmdb>` only (`_film_key`), logged only as its kind (`_logged`); `hello`'s `phone_copies` says whether any encoder works. Send to phone's Phone-sized tick (4K films) starts one from
  the PC at once (`phone_sized` in the order; cancelling drops it; `resume_copies` after a restart). The file goes out as a `FileReply` (server.py, Range).
  ffmpeg runs as a subprocess of the loop (no threads); its output holds paths: never logged. Tests fake Plex and ffmpeg.
  Cast sound streams (`cast_stream.py`, owner's OK 2026-11-21; docs/companion/2026-11-21-cast-sound-stream.md): for a Cast TV
  that can't play Dolby / DTS / TrueHD, `POST /v1/cast-stream` finds the file on this PC (never through Plex's stream) and
  makes a `/c/<token>/stream.mp4` link on the play link server (same port, home addresses only, PLAY_LINK_HOURS, in memory
  only); each GET runs MediaForge's ffmpeg (picture copied, sound to AAC, fragmented MP4 from `?t=`), at most MAX_STREAMS
  at once, killed and reaped when the TV goes away, a newer request comes or the server stops. `hello`'s `cast_sound` says
  whether this PC can. The link, token, address, path, title and ffmpeg's own words are never logged; a Plex ratingKey may be.

- Rights belong to a person (`app/models/rights.py`, `person_rights`), checked on the PC at every route (`server.py`'s
  decorators); `manager` = the Settings right; this PC is always allowed everything. A device with
  `PairedPhone.unpicked` never gets more than a viewer's (owner, 2026-12-12). The last manager is never removed or
  demoted (409 `last_manager`); old Companions see `manager` as the person's Settings right.
- "Ask first" (`app/services/approvals.py`, `phone/asking.py`, `/v1/requests`): the call is stored without release
  links and replayed on approval; a request is named after exactly what it will do. A person who may not download
  follows with auto download off. A new request is a `request_created` notice for managers (kept in the bell; the
  window and tray say it too). Logs give ids only.
- The bell (`app/services/notice_store.py`): `services.notices` kinds in `KEPT_KINDS` are kept 7 days in airgrabber.db
  with read marks per device; a new kind worth reading later goes into `KEPT_KINDS`. `GET /v1/search`'s text is never
  logged, like `/v1/find`'s; it leaves out Settings' hidden languages and genres (what you already have is never
  hidden) and gives folder hits a `folder_key`. `KEPT_KINDS` also keeps forge, update_ready and update_available.
- The download journey (`app/services/journey.py`, `GET /v1/downloads/journey`) is built from what AirGrabber has
  anyway, nothing stored of its own, and logs nothing; a download standing still is watched in one place
  (`services.stuck_watch`, used by the window, the server and the journey). Its states: `needs_you`, `on_its_way`,
  `queued`, and give-ups of any age (`given_up`: `episode:<id>` / `movie:<tmdb>`).
- Live downloads: a device that shows them renews `POST /v1/downloads/watching` (lapses after 15 s); only then is the
  torrent program asked every 2 s (5 s for a NAS, backing off to 10 s); notice `downloads_changed` (progress-only
  changes replace the last such notice), page events `shortlist_changed` / `watchlist_changed`, hello's `live`.
  Nothing polls when no device looks.
- Choose another…: `POST /v1/grab`'s optional `replaces` (`grab:<id>`, Downloads right) sends the new release first,
  then removes the old download like the automatic swap (`stuck_swapped`, kept); a failed send leaves the old one.
  An Ask-first request says it replaces a download. `DELETE /v1/downloads/{row}` removes one grab; hello
  `replace_download`.
- English first (owner 2026-12-21; `app/services/picking.py`, `audio_flags.py`, `english_swap.py`): a release whose name puts
  another language in the sound (ITA.ENG, CZ.EN, ENG.ITA …) ranks below every release without one, and is still taken when it
  is the only one. MediaForge's file check (`app/forge/core/file_check.py`) says how each video it renames starts; a video that
  starts in a language nobody asked for flags its download (`MovedTo.other_audio`): the journey shows it as `needs_you`, stuck
  code `other_audio` (`language`, `english`, `count`), hello `other_audio`; "Choose another…" (`POST /v1/grab` `replaces`; it
  sends the new release and removes nothing) or "Keep it" (`DELETE /v1/downloads/audio/{row}`, Downloads right, 404
  `no_longer_there`). Flags live in `<data>/audio-flags.json` (this PC's, 30 days, at most 500, a hash of the path: no name or
  path; no database, never in a backup).
- English swap (owner's OK 2026-12-21 "Yes, replace it"): "Choose another…" on such a card marks the flagged video
  (`AudioFlags.ask_swap`, 72 h, one try per tap); when MediaForge then holds the new download as "already in the library"
  (`app/forge/core/auto.py`'s `SwapLike`), `english_swap.wanted` says yes only when a library file of that name carries the
  mark and the new file's own sound (read now, the video tools' ffprobe) is fine; anything else, an unreadable file too, says
  no and the download waits as before. The replacement is MediaForge's journaled "Use this one instead" run, so Undo brings
  the old file back. It never happens without the mark. This and "Upgrades" (below) are the only
  two places a file replaces another without a click on it. Logs: kinds only, never a path, name or language.
- Upgrades (owner 2026-12-25 "Replace if I chose it"; `app/forge/core/upgrade.py`, contract
  docs/companion/2026-12-25-upgrade-replaces-old-copy-contract.md): a watched download whose film or episode is in the library
  already, also under another name or in another folder, takes the old copy's place by itself only when the person picked that
  download themselves and its picture is better; every other case, an unknown quality too, waits as "You already have this
  film". The old copy moves to Duplicates in one journaled run (Undo puts both back); nothing is ever deleted. Where the old
  copies are comes from AirGrabber (`app/services/old_copies.py`, handed in with `auto.use_elsewhere`): Plex's files and the
  folder library's; a share that doesn't answer in time means nothing is known, so it asks. "Picked" is
  `app/services/by_hand.py` (`<data>/by-hand.json`, this PC's, 14 days, at most 500, title keys only, never in a backup): a
  chosen release or the person's own Download click, never an automatic download or a stuck one's swap. Logs: counts only.
- "Keep the one I have" (owner 2026-12-24) moves the new download to Duplicates (`AutoRenamer.keep_mine`, journaled); one with
  no place to go stays where it is. Fix my library and Find duplicates use MediaForge's own Series / Movies folder, else the
  folders of that kind listed on Settings › Folders.
- "Stop looking" (`stop_looking`, hello key; `DELETE /v1/downloads/looking/{key}`, Downloads right, 404 `no_longer_there`): the
  card of a download given up on when no other release was found has no row and no `given_up`; it carries `stop_looking`
  (its own key) and the route drops it from `StuckWatch`'s memory. The follow and the automatic downloads are untouched.
  A card whose release held a program has it too: `app/services/journey_dismissed.py` (`<data>/journey-dismissed.json`, this
  PC's, never in a backup) keeps that card away until the title is refused again; the refused hash stays refused.
- Stop endless swapping (`app/services/stuck_downloads.py`, `download_again.py`): a title fetched `GIVE_UP_AFTER` (4) times
  within `GIVE_UP_DAYS` (7) is not swapped again — counted from the history, which outlives a restart — its task stays, a
  `stuck_given_up` notice (kept) tells the person and the journey says it needs them. `GET /v1/find/series` says where each
  episode really is.
- `POST /v1/releases` takes `"early": true` (hello `releases_early`): it answers once at least one release is in and
  `EARLY_GRACE_S` (2.5 s) has passed, with `searching: true` and a `search_id`; the same body plus `search_id` asks the same
  search for the rest. Without them nothing changes. Underneath, `ProwlarrIndexer.search_streaming` hands on what the sites
  that have answered found while the slow ones (LimeTorrents, ~20 s) still run; `TorrentSearchService` turns it into updates
  (`done` stays False until the last). ColdFilm releases are always skipped beside LostFilm (owner 2026-12-20, `search.py`).
- The calendar's films (`phone/calendar_films.py`: watchlist and TMDB's popular new releases; release dates the US
  ones, owner 2026-11-21) and each title's scene picture (`phone/backdrops.py`: TMDB's w780 backdrop; the calendar waits
  at most a second for them and says `backdrops_pending`; never logged) answer without a library.
- The news band (`app/services/news.py`, owner 2026-12-18; `GET /v1/news`, hello's `news`, notice `news_changed`; the
  old `GET /v1/spotlight` stays for the window and 4.x apps): about only what the device's person follows. The PC reads
  the public feeds of Deadline, Variety, TVLine, The Hollywood Reporter and Collider every hour (`news_feeds.py`:
  `FEEDS`, https and those hosts only, a redirect only to another of them, size capped, a document with a DOCTYPE or
  entity refused, no article fetched, a link kept only as https on the five sites without query or fragment) and
  matches whole feeds locally (`news_match.py`): what people follow never leaves the PC and no news site is
  contacted by a phone (pictures are the title's own TMDB backdrop). Matching headlines, noticed changes (TMDB
  status / season count, a film's dates; the first look only records) and their baselines are kept 14 days in
  `<data>/news.json` (this PC's cache: no database, no migration, never in a backup). Logs give counts and kinds only,
  never a headline, title, link or feed address; tests use `tests/fixtures/news/` and fakes, never a live feed.
- Library filters (owner 2026-12-25; `app/services/library_filters.py`, `/v1/library-page`, hello `library_filters`; contract
  docs/companion/2026-12-25-library-filters-contract.md): `quality`, `watched`, `years`, `length`, `rating`, `status`, `added`
  and `count_only` combine: one of the choices within a group, every group at once. A fact that isn't known never passes;
  `facts_complete` / `watched_known` say so. Lengths are Plex's, else TMDB's; ratings TMDB's only. They are kept in
  `<data>/library-facts.json` (`phone/library_facts.py`: this PC's cache, no migration, never in a backup). Logs: counts only.
- Names are compared through one folding (`app/text_fold.py`, stdlib only: accents off, Æ Œ Ø ß Ł Đ and the like spelled out),
  used by `subtitle_files.normalize` and search's `normalize_text`; a new comparison of titles uses `normalize`, never a
  folding of its own. A name that folds to nothing never matches.
- Film posters (`app/services/film_posters.py`): a film that isn't on the watchlist gets its poster from memory (what a search
  found, the folder library), else from TMDB by id, once, in the background; the journey never waits for it.
- The Windows app's pop-up cards (owner 2026-12-23; docs/companion/2026-12-23-popup-cards-design.md): the notices of the
  automatic and stuck downloads say which title they are about (`app/services/notice_ids.py`, hello `notice_ids`).
- Library genres (`app/services/phone/genre_book.py`, owner 2026-12-18; `/v1/library-page`'s `genre` / `genres`, hello's
  `library_genres`; `/v1/title`'s `similar`, hello's `title_similar`): `<data>/genres.json` is this PC's cache of library
  genres (Plex's own `Genre` tags from the section listing, TMDB's only for folder titles), mapped to /v1/suggestions'
  English names; no database, no migration, never in a backup.
- The "For you" rows (`app/services/phone/for_you.py`, owner 2026-12-22; `GET /v1/for-you`, hello's `for_you_waiting` / `_finish` /
  `_coming_back` / `_hidden_gems`; contract docs/companion/2026-12-22-for-you-rows-contract.md) replace "Because you follow …" on the
  apps' home (`/v1/discover`'s `because` shelf stays for older apps). Folder-library state is the device's own person's
  (`FolderPlaying.watch_counts`); Plex's marks are the Plex account's (`WatchBook`, in memory, told by the Plex check:
  `PlexService.subscribe_watched`), never claimed for a title Plex hasn't been asked about. Hidden gems: `DiscoveryService.gem_films`
  / `gem_shows` (TMDB discover, `GEM_*` in tmdb.py, hidden languages / genres honoured). Logs: rows and item counts only.
- "Downloading" (owner 2026-12-19): an episode or film is downloading only while the Downloads page lists its grab (on
  its way or finished there) or the grab is under 2 minutes old; an older history entry alone is not. A season pack
  named for a range of seasons counts for each season it names that includes the recorded one (`app/pack_seasons.py`,
  read at read time, SQL function `pack_covers`; no migration); a film follows the same rule (`Progress.film_listed`),
  a season `season_listed`. A person's own click (the window's queue, the apps' tap) passes `by_hand=True` to
  `QuickDownloadService.download`: a history entry alone doesn't stop it; it says "already on the Downloads page"
  only by the rule above, else searches and grabs again. Automatic downloads never pass it (a new caller decides). The player's install list (`app/player_host/install.py`)
  must hold any new app/ module that `app/models` imports.
- The phone app (`<data>/phone-app`: version.json + the APK with its sha256) is offered to paired phones as hello's
  `app_from_pc` and `GET /v1/phone-app/…`; `app_update` (GitHub) stays for 4.0.0 phones and when the PC holds none. The
  real edition fetches what `app/phone_release.json` names (size capped, sha256 checked, `app/services/phone_app.py`);
  the Nightwatch edition's folder is filled by hand; logs give version names only.
- The owner's test copy (`nightwatch.edition` beside main.py, `app/identity.py`) has its own data folder, registry key,
  mutex, ports (finder 58771 / 47771) and names; a new writer of anything two installs would share (registry,
  shortcuts, another program's settings, firewall rule names) takes its name from `identity.NAMES` or calls
  `identity.refuse_shared_write()`.
- `owns_port`: a process that is gone holds no port, on Linux as on Windows. ctypes calls into shell32 / ole32 use
  their own `WinDLL` handles, never the shared `windll` (two lookups at once broke the Downloads folder lookup).

See `filemap.md` for where things live.
