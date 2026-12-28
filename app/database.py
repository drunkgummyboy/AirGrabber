"""SQLite persistence via aiosqlite.

Owns the schema (versioned with PRAGMA user_version) and exposes repositories that accept and
return domain models only. All SQL in the application lives in this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import aiosqlite
from pydantic import BaseModel, ValidationError

from app import db_guard, pack_seasons
from app.models import (
    FAMILY,
    FIRST_PROFILE_ID,
    CalendarEntry,
    DownloadRecord,
    Episode,
    FollowRecord,
    LibraryEntry,
    LibraryStats,
    MediaType,
    Movie,
    Profile,
    ProfileColour,
    Rights,
    Settings,
    Show,
    WatchlistEntry,
    stored_settings,
)
from app.models.deleted import DeletedMark
from app.models.folder_library import FileKind, LibraryFile, WatchPlace
from app.models.plex import PlexCounts, PlexFilms, PlexLibrary, PlexScan, PlexTitle, PlexShows
from app.models.backup import (
    BackupData,
    BackupFilm,
    BackupGrab,
    BackupProfile,
    BackupShow,
    RestoreCounts,
)

log = logging.getLogger(__name__)

# v6: the old subtitles' bookkeeping, no longer read or written (subtitles moved to MediaForge,
# app/forge/core/subtitles.py); the tables stay in the file: no drop, no migration.
SUBTITLES_MIGRATION = """
    CREATE TABLE subtitle_files (
        video_path    TEXT    NOT NULL,
        language      TEXT    NOT NULL,                     -- OpenSubtitles code: 'en', 'pt-BR'
        history_id    INTEGER REFERENCES download_history (id) ON DELETE SET NULL,
        media_type    TEXT    NOT NULL CHECK (media_type IN ('tv', 'movie')),
        media_id      INTEGER NOT NULL,                     -- TVMaze show id / TMDB movie id
        season        INTEGER,
        episode       INTEGER,
        tries         INTEGER NOT NULL DEFAULT 0,
        first_try     TEXT,                                 -- UTC ISO-8601
        last_try      TEXT,
        gave_up       INTEGER NOT NULL DEFAULT 0 CHECK (gave_up IN (0, 1)),
        saved_at      TEXT,                                 -- NULL until a subtitle is there
        subtitle_path TEXT,
        PRIMARY KEY (video_path, language)
    ) STRICT;
    CREATE INDEX ix_subtitle_files_media ON subtitle_files (media_type, media_id, season, episode);

    CREATE TABLE subtitle_grabs (
        history_id INTEGER PRIMARY KEY REFERENCES download_history (id) ON DELETE CASCADE,
        languages  TEXT    NOT NULL,                        -- JSON array the grab is complete for
        done_at    TEXT    NOT NULL                         -- UTC ISO-8601
    ) STRICT;
"""

# v7: the Downloads page's "Clear finished" and "Remove from list": a grab taken off the page. Only
# the page reads it: the grab stays in the history (downloaded marks, "Download
# missing") and its files are never touched. A mark goes with its grab. Self-contained.
CLEARED_MIGRATION = """
    CREATE TABLE cleared_downloads (
        history_id INTEGER PRIMARY KEY REFERENCES download_history (id) ON DELETE CASCADE,
        cleared_at TEXT    NOT NULL                         -- UTC ISO-8601
    ) STRICT;
"""

# v8: people (app/services/profiles.py). Each has their own followed series and film watchlist;
# the rest stays shared. The first person (no name: shown as "Me") gets every row there was.
# tracked_shows and watchlist are rebuilt with the person in their primary key (SQLite can't
# change a key in place); removing a person removes their rows. Per show, `synced_at` stays the
# same in every person's row (sync stamps them all); per film, the release dates and the
# automatic tries likewise (app.database.WatchlistRepository): they are the show's and the film's,
# not a person's. Nothing references the two tables, so dropping the old ones is safe with the
# foreign keys on.
PROFILES_MIGRATION = """
    CREATE TABLE profiles (
        id         INTEGER PRIMARY KEY,
        name       TEXT,                                    -- NULL: never named ("Me")
        colour     TEXT    NOT NULL,                        -- app.models.ProfileColour
        created_at TEXT    NOT NULL                         -- UTC ISO-8601
    ) STRICT;
    INSERT INTO profiles (id, name, colour, created_at)
    VALUES (1, NULL, 'blue', strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'));

    CREATE TABLE tracked_shows_v8 (
        profile_id    INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
        show_id       INTEGER NOT NULL REFERENCES shows (id) ON DELETE CASCADE,
        tracked_at    TEXT    NOT NULL,
        auto_download INTEGER NOT NULL DEFAULT 0 CHECK (auto_download IN (0, 1)),
        synced_at     TEXT,                                 -- NULL = never synced from TVMaze
        auto_since    TEXT,                                 -- UTC ISO-8601; NULL while off
        PRIMARY KEY (profile_id, show_id)
    ) STRICT;
    INSERT INTO tracked_shows_v8
        (profile_id, show_id, tracked_at, auto_download, synced_at, auto_since)
    SELECT 1, show_id, tracked_at, auto_download, synced_at, auto_since FROM tracked_shows;
    DROP TABLE tracked_shows;
    ALTER TABLE tracked_shows_v8 RENAME TO tracked_shows;
    CREATE INDEX ix_tracked_shows_show ON tracked_shows (show_id);

    CREATE TABLE watchlist_v8 (
        profile_id         INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
        movie_id           INTEGER NOT NULL,                -- TMDB movie id
        title              TEXT    NOT NULL,
        movie              TEXT    NOT NULL,                -- JSON of the Movie model
        added_at           TEXT    NOT NULL,                -- UTC ISO-8601
        auto_download      INTEGER NOT NULL DEFAULT 1 CHECK (auto_download IN (0, 1)),
        imdb_id            TEXT,
        digital_release    TEXT,                            -- YYYY-MM-DD, TMDB client's region
        theatrical_release TEXT,                            -- YYYY-MM-DD
        details_at         TEXT,                            -- UTC; NULL = never read from TMDB
        tries              INTEGER NOT NULL DEFAULT 0,      -- automatic searches without a grab
        first_try          TEXT,                            -- UTC
        last_try           TEXT,                            -- UTC
        gave_up            INTEGER NOT NULL DEFAULT 0 CHECK (gave_up IN (0, 1)),
        PRIMARY KEY (profile_id, movie_id)
    ) STRICT;
    INSERT INTO watchlist_v8
        (profile_id, movie_id, title, movie, added_at, auto_download, imdb_id, digital_release,
         theatrical_release, details_at, tries, first_try, last_try, gave_up)
    SELECT 1, movie_id, title, movie, added_at, auto_download, imdb_id, digital_release,
           theatrical_release, details_at, tries, first_try, last_try, gave_up
    FROM watchlist;
    DROP TABLE watchlist;
    ALTER TABLE watchlist_v8 RENAME TO watchlist;
    CREATE INDEX ix_watchlist_movie ON watchlist (movie_id);
"""

# v9: the Downloads page in sync with the torrent program (app/services/download_status.py): a
# grab its program has had at least once. Never had and less than an hour old: waiting for the
# program to pick it up; never had and older: it never did. Had once and gone now: removed in
# the program, so it leaves the page (a cleared_downloads mark). The grabs older than an hour at
# the upgrade count as had: those the program no longer has leave the page at its first check
# instead of turning into problems. A mark goes with its grab. Self-contained.
SEEN_MIGRATION = """
    CREATE TABLE seen_downloads (
        history_id INTEGER PRIMARY KEY REFERENCES download_history (id) ON DELETE CASCADE,
        seen_at    TEXT    NOT NULL                         -- UTC ISO-8601
    ) STRICT;
    INSERT INTO seen_downloads (history_id, seen_at)
    SELECT id, strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now') FROM download_history
    WHERE julianday(downloaded_at) <= julianday('now', '-1 hour');
"""

# v10: Plex (app/services/plex.py): what is in the user's Plex libraries counts as had (since
# 3.1.0 it is all that does: `have_episodes`, the "I already have this" marks of v4 / v5, is kept
# as it is but no longer read). Each check replaces the three tables' contents in one transaction
# (PlexRepository.replace); Disconnect empties them. Episodes by TVMaze show id, season and number
# (they outlive a refresh of the show's episodes; a show that leaves the cache takes its rows
# along), films by TMDB id and / or IMDb id (Plex's old IMDb agent knows only the second). Plex's
# shows match TVMaze's by TheTVDB id, else IMDb id: the shows cache keeps TheTVDB's id from now
# on, and the shows anyone follows are read from TVMaze once more at the next sync (their
# `synced_at` cleared) to learn it.
PLEX_MIGRATION = """
    ALTER TABLE shows ADD COLUMN tvdb_id INTEGER;          -- TheTVDB id (TVMaze's externals)
    UPDATE tracked_shows SET synced_at = NULL;

    CREATE TABLE plex_episodes (
        show_id INTEGER NOT NULL REFERENCES shows (id) ON DELETE CASCADE,
        season  INTEGER NOT NULL,
        episode INTEGER NOT NULL,
        PRIMARY KEY (show_id, season, episode)
    ) STRICT;

    CREATE TABLE plex_movies (
        tmdb_id INTEGER,                                    -- TMDB movie id
        imdb_id TEXT,                                       -- "tt0111161"
        CHECK (tmdb_id IS NOT NULL OR imdb_id IS NOT NULL)
    ) STRICT;
    CREATE INDEX ix_plex_movies_tmdb ON plex_movies (tmdb_id);
    CREATE INDEX ix_plex_movies_imdb ON plex_movies (imdb_id);

    CREATE TABLE plex_state (                               -- one row once a check succeeded
        id              INTEGER PRIMARY KEY CHECK (id = 1),
        checked_at      TEXT    NOT NULL,                   -- UTC ISO-8601
        shows           INTEGER NOT NULL,                   -- Plex shows read
        unmatched_shows INTEGER NOT NULL,                   -- ... AirGrabber doesn't know
        unmatched_films INTEGER NOT NULL,                   -- films without a TMDB or IMDb id
        libraries       TEXT    NOT NULL DEFAULT '[]'       -- JSON: the show and film libraries
    ) STRICT;
"""

# The Library page's titles: every show and film the last Plex check read (replaced per check, like
# plex_episodes). A version before it never reads the table.
LIBRARY_MIGRATION = """
    CREATE TABLE plex_titles (
        kind       TEXT    NOT NULL,                        -- 'show' or 'movie'
        rating_key TEXT    NOT NULL,                        -- Plex's own key
        title      TEXT    NOT NULL,
        year       INTEGER,
        thumb      TEXT,                                    -- the server's picture path
        added_at   TEXT,                                    -- UTC ISO-8601
        seasons    INTEGER,
        episodes   INTEGER,
        resolution TEXT,                                    -- "4K", "1080p", "720p", "SD"
        show_id    INTEGER,                                 -- TVMaze id it was matched to
        tvdb_id    INTEGER,
        imdb_id    TEXT,
        tmdb_id    INTEGER,
        PRIMARY KEY (kind, rating_key)
    ) STRICT;
"""

# v12: the folder library (docs/folder-library/, app/services/folder_library/): without Plex, the
# user's own film and series folders are the library. Its titles go into plex_titles /
# plex_episodes / plex_movies like Plex's (PlexRepository.replace); these two tables are its own.
# `library_files`: per video file what the last check found (an unchanged file, by size and
# change time, isn't read again; its TMDB match is cached here, never read from MediaForge's
# forge.db). `watch_places`: where each person left a folder-library video (▶ Play). New tables
# only: a version before it never reads them.
FOLDER_LIBRARY_MIGRATION = """
    CREATE TABLE library_files (
        path        TEXT PRIMARY KEY,                       -- the file's full path (never logged)
        size        INTEGER NOT NULL,
        mtime       REAL    NOT NULL,                       -- its change time, POSIX seconds
        kind        TEXT,                                   -- 'movie', 'episode'; NULL: unread
        tmdb_id     INTEGER,                                -- the film's or the show's
        season      INTEGER,
        episode     INTEGER,
        episode_end INTEGER,                                -- "S01E02-E03": 3
        quality     TEXT,                                   -- "4K", "1080p", "720p", "SD"
        recognised  INTEGER NOT NULL                        -- 1: matched to a TMDB title
    ) STRICT;

    CREATE TABLE watch_places (
        profile_id  INTEGER NOT NULL,
        item        TEXT    NOT NULL,
        position_ms INTEGER NOT NULL,
        duration_ms INTEGER,
        watched     INTEGER NOT NULL DEFAULT 0,
        updated_at  TEXT    NOT NULL,                       -- UTC ISO-8601
        PRIMARY KEY (profile_id, item)
    ) STRICT;
"""

# v13: two shelves (docs/folder-library/2026-11-16-alongside-plex-design.md): the folder library's
# titles, episodes, films and state get tables of their own beside Plex's, as plex_titles /
# plex_episodes / plex_movies / plex_state (without `libraries`; FolderRepository), so neither
# source's check touches the other's rows and the marks count both. `folder_gone`: what left the
# folders' episodes or films, and when (`left_at`, UTC ISO-8601); it still counts as had for
# GONE_GRACE_DAYS (a file moved by hand into Plex's folder, before Plex has scanned it).
# 3.17.0 kept the folders' rows in the plex_* tables, never mixed with Plex's (Plex's check
# replaced everything; connecting Plex cleared the folders' rows): a title keyed "folder:…" means
# all four tables' rows are the folders'. They are copied over, then removed from plex_* (the
# titles last: they are what tells). New tables only; going back puts the copy of the database
# from before the update in place (app/update_guard.py), so 3.17.0 never reads this one.
FOLDER_TABLES_MIGRATION = """
    CREATE TABLE folder_titles (
        kind       TEXT    NOT NULL,                        -- 'show' or 'movie'
        rating_key TEXT    NOT NULL,                        -- "folder:show:<tmdb id>"
        title      TEXT    NOT NULL,
        year       INTEGER,
        thumb      TEXT,                                    -- TMDB's poster path
        added_at   TEXT,                                    -- UTC ISO-8601
        seasons    INTEGER,
        episodes   INTEGER,
        resolution TEXT,                                    -- "4K", "1080p", "720p", "SD"
        show_id    INTEGER,                                 -- TVMaze id it was matched to
        tvdb_id    INTEGER,
        imdb_id    TEXT,
        tmdb_id    INTEGER,
        PRIMARY KEY (kind, rating_key)
    ) STRICT;

    CREATE TABLE folder_episodes (
        show_id INTEGER NOT NULL REFERENCES shows (id) ON DELETE CASCADE,
        season  INTEGER NOT NULL,
        episode INTEGER NOT NULL,
        PRIMARY KEY (show_id, season, episode)
    ) STRICT;

    CREATE TABLE folder_movies (
        tmdb_id INTEGER,                                    -- TMDB movie id
        imdb_id TEXT,                                       -- "tt0111161"
        CHECK (tmdb_id IS NOT NULL OR imdb_id IS NOT NULL)
    ) STRICT;
    CREATE INDEX ix_folder_movies_tmdb ON folder_movies (tmdb_id);
    CREATE INDEX ix_folder_movies_imdb ON folder_movies (imdb_id);

    CREATE TABLE folder_state (                             -- one row once a check stored
        id              INTEGER PRIMARY KEY CHECK (id = 1),
        checked_at      TEXT    NOT NULL,                   -- UTC ISO-8601
        shows           INTEGER NOT NULL,
        unmatched_shows INTEGER NOT NULL,
        unmatched_films INTEGER NOT NULL
    ) STRICT;

    CREATE TABLE folder_gone (                              -- left the folders, still had a while
        kind    TEXT    NOT NULL CHECK (kind IN ('episode', 'movie')),
        show_id INTEGER REFERENCES shows (id) ON DELETE CASCADE,
        season  INTEGER,
        episode INTEGER,
        tmdb_id INTEGER,
        imdb_id TEXT,
        left_at TEXT    NOT NULL,                           -- UTC ISO-8601
        CHECK (kind <> 'episode'
               OR (show_id IS NOT NULL AND season IS NOT NULL AND episode IS NOT NULL)),
        CHECK (kind <> 'movie' OR tmdb_id IS NOT NULL OR imdb_id IS NOT NULL)
    ) STRICT;
    CREATE INDEX ix_folder_gone_episode ON folder_gone (show_id, season, episode);

    INSERT INTO folder_titles
    SELECT kind, rating_key, title, year, thumb, added_at, seasons, episodes, resolution,
           show_id, tvdb_id, imdb_id, tmdb_id
    FROM plex_titles
    WHERE EXISTS (SELECT 1 FROM plex_titles WHERE rating_key LIKE 'folder:%');
    INSERT INTO folder_episodes (show_id, season, episode)
    SELECT show_id, season, episode FROM plex_episodes
    WHERE EXISTS (SELECT 1 FROM plex_titles WHERE rating_key LIKE 'folder:%');
    INSERT INTO folder_movies (tmdb_id, imdb_id)
    SELECT tmdb_id, imdb_id FROM plex_movies
    WHERE EXISTS (SELECT 1 FROM plex_titles WHERE rating_key LIKE 'folder:%');
    INSERT INTO folder_state (id, checked_at, shows, unmatched_shows, unmatched_films)
    SELECT id, checked_at, shows, unmatched_shows, unmatched_films FROM plex_state
    WHERE EXISTS (SELECT 1 FROM plex_titles WHERE rating_key LIKE 'folder:%');

    DELETE FROM plex_episodes
    WHERE EXISTS (SELECT 1 FROM plex_titles WHERE rating_key LIKE 'folder:%');
    DELETE FROM plex_movies
    WHERE EXISTS (SELECT 1 FROM plex_titles WHERE rating_key LIKE 'folder:%');
    DELETE FROM plex_state
    WHERE EXISTS (SELECT 1 FROM plex_titles WHERE rating_key LIKE 'folder:%');
    DELETE FROM plex_titles
    WHERE EXISTS (SELECT 1 FROM plex_titles WHERE rating_key LIKE 'folder:%');
"""

# Entry i upgrades the schema from version i to i + 1. Append only — never edit a shipped entry.
# v14: what each person may do (app/models/rights.py), and what waits for someone to approve it
# (app/services/approvals.py). Only new tables: an older version's start doesn't see them.
RIGHTS_MIGRATION = """
    CREATE TABLE person_rights (
        profile_id INTEGER PRIMARY KEY REFERENCES profiles (id) ON DELETE CASCADE,
        rights     TEXT    NOT NULL                         -- JSON: app.models.Rights
    ) STRICT;
    CREATE TABLE approval_requests (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        profile_id INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
        thing      TEXT    NOT NULL,                        -- one request per person and thing
        payload    TEXT    NOT NULL,                        -- JSON: the call to make on approval
        created_at TEXT    NOT NULL,                        -- UTC ISO-8601
        UNIQUE (profile_id, thing)
    ) STRICT;
"""

# The bell (app/services/notice_store.py): notices kept 7 days and what each device has read.
# New tables only, so an older version's start can live with them (app/update_guard.py).
NOTICES_MIGRATION = """
    CREATE TABLE kept_notices (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        at           TEXT NOT NULL,
        kind         TEXT NOT NULL,
        payload      TEXT NOT NULL,               -- the notice's values, as JSON
        for_person   INTEGER REFERENCES profiles (id) ON DELETE CASCADE,
        for_managers INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX ix_kept_notices_at ON kept_notices (at);
    CREATE TABLE notice_reads (
        device_id TEXT NOT NULL,
        notice_id INTEGER NOT NULL REFERENCES kept_notices (id) ON DELETE CASCADE,
        PRIMARY KEY (device_id, notice_id)
    ) WITHOUT ROWID;
"""

# v16: what the person deleted from their library on purpose (docs/companion/2026-12-28-delete-files-contract.md §2.3):
# an episode or film that is not "missing" and is never fetched again by itself, whatever the library says. No end
# date (not 30 days, not a restart); it ends with a put-back or the person's own Download click. `pending` is 1 from
# before the files are moved until the job has ended, so a restart that cut a job short can be trimmed. New table
# only: going back to an older version is safe (its start puts back the database copy, as for any migration).
DELETED_MARKS_MIGRATION = """
    CREATE TABLE deleted_marks (
        kind      TEXT    NOT NULL CHECK (kind IN ('episode', 'movie')),
        tmdb_id   INTEGER NOT NULL,                         -- the film's or the show's TMDB id
        show_id   INTEGER,                                  -- TVMaze id; NULL until the show is matched
        season    INTEGER,
        episode   INTEGER,
        pending   INTEGER NOT NULL DEFAULT 0 CHECK (pending IN (0, 1)),
        marked_at TEXT    NOT NULL,                         -- UTC ISO-8601
        ended_at  TEXT,                                     -- UTC ISO-8601: ended (put back, own download, refused); no reader counts it
        CHECK (kind <> 'episode' OR (season IS NOT NULL AND episode IS NOT NULL))
    ) STRICT;
    CREATE UNIQUE INDEX ux_deleted_marks ON deleted_marks (kind, tmdb_id, ifnull(season, -1), ifnull(episode, -1));
    CREATE INDEX ix_deleted_marks_show ON deleted_marks (show_id, season, episode);
"""

MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE shows (
        id                  INTEGER PRIMARY KEY,            -- TVMaze show id
        name                TEXT    NOT NULL,
        status              TEXT,
        type                TEXT,
        language            TEXT,
        genres              TEXT    NOT NULL DEFAULT '[]',  -- JSON array
        premiered           TEXT,                           -- YYYY-MM-DD
        ended               TEXT,
        network             TEXT,
        runtime             INTEGER,
        rating              REAL,
        weight              INTEGER NOT NULL DEFAULT 0,
        imdb_id             TEXT,
        poster_url          TEXT,
        poster_url_original TEXT,
        summary             TEXT    NOT NULL DEFAULT '',
        updated             INTEGER                         -- TVMaze change stamp
    ) STRICT;

    CREATE TABLE episodes (
        id         INTEGER PRIMARY KEY,                     -- TVMaze episode id
        show_id    INTEGER NOT NULL REFERENCES shows (id) ON DELETE CASCADE,
        season     INTEGER NOT NULL,
        number     INTEGER,                                 -- NULL for specials
        name       TEXT    NOT NULL DEFAULT '',
        type       TEXT    NOT NULL DEFAULT 'regular',
        air_date   TEXT,                                    -- network-local YYYY-MM-DD
        air_time   TEXT,                                    -- network-local HH:MM:SS
        airstamp   TEXT,                                    -- UTC instant, ISO-8601
        runtime    INTEGER,
        rating     REAL,
        image_url  TEXT,
        summary    TEXT    NOT NULL DEFAULT ''
    ) STRICT;
    CREATE INDEX ix_episodes_air_date ON episodes (air_date);
    CREATE INDEX ix_episodes_show ON episodes (show_id, season, number);

    CREATE TABLE tracked_shows (
        show_id       INTEGER PRIMARY KEY REFERENCES shows (id) ON DELETE CASCADE,
        tracked_at    TEXT    NOT NULL,
        auto_download INTEGER NOT NULL DEFAULT 0 CHECK (auto_download IN (0, 1)),
        synced_at     TEXT                                  -- NULL = never synced from TVMaze
    ) STRICT;

    CREATE TABLE download_history (
        id            INTEGER PRIMARY KEY,
        media_type    TEXT    NOT NULL CHECK (media_type IN ('tv', 'movie')),
        media_id      INTEGER NOT NULL,                     -- TVMaze show id / TMDB movie id
        season        INTEGER,
        episode       INTEGER,                              -- NULL with a season = season pack
        release_title TEXT    NOT NULL,
        info_hash     TEXT    UNIQUE,
        source        TEXT,
        size_bytes    INTEGER,
        saved_path    TEXT,
        downloaded_at TEXT    NOT NULL,
        CHECK (media_type = 'movie' OR season IS NOT NULL)
    ) STRICT;
    CREATE INDEX ix_history_media ON download_history (media_type, media_id, season, episode);

    CREATE TABLE settings (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL                                 -- JSON-encoded
    ) STRICT;

    CREATE TABLE schedule_fetches (                         -- days pulled from TVMaze /schedule
        air_date   TEXT PRIMARY KEY,
        fetched_at TEXT NOT NULL
    ) STRICT;
    """,
    # v2: automatic downloads of new episodes. `auto_download` already exists (v1, filled by the
    # 1.x import); `auto_since` says from when it applies. Every switch starts off after this
    # upgrade (the user turns the wanted shows on again in My shows), so the 1.x values are reset
    # and `auto_since` stays NULL.
    """
    ALTER TABLE tracked_shows ADD COLUMN auto_since TEXT;   -- UTC ISO-8601; NULL while switched off
    UPDATE tracked_shows SET auto_download = 0;

    CREATE TABLE auto_attempts (                            -- the automatic downloads' tries
        episode_id INTEGER PRIMARY KEY REFERENCES episodes (id) ON DELETE CASCADE,
        tries      INTEGER NOT NULL,                        -- searches that found nothing / failed
        last_try   TEXT    NOT NULL,                        -- UTC ISO-8601
        gave_up    INTEGER NOT NULL DEFAULT 0 CHECK (gave_up IN (0, 1))
    ) STRICT;
    """,
    # v3: the movie watchlist. A film is kept as the JSON of the TMDB list entry it was saved
    # with (the `Movie` model), so its card draws without TMDB; the release dates come from
    # TMDB's details and are refreshed now and then. (Until 2026-11-17 a film left the list once
    # it was downloaded; since then it stays, its switch off: HistoryRepository.add.)
    """
    CREATE TABLE watchlist (
        movie_id           INTEGER PRIMARY KEY,             -- TMDB movie id
        title              TEXT    NOT NULL,
        movie              TEXT    NOT NULL,                -- JSON of the Movie model
        added_at           TEXT    NOT NULL,                -- UTC ISO-8601
        auto_download      INTEGER NOT NULL DEFAULT 1 CHECK (auto_download IN (0, 1)),
        imdb_id            TEXT,
        digital_release    TEXT,                            -- YYYY-MM-DD, TMDB client's region
        theatrical_release TEXT,                            -- YYYY-MM-DD
        details_at         TEXT,                            -- UTC; NULL = never read from TMDB
        tries              INTEGER NOT NULL DEFAULT 0,      -- automatic searches without a grab
        first_try          TEXT,                            -- UTC
        last_try           TEXT,                            -- UTC
        gave_up            INTEGER NOT NULL DEFAULT 0 CHECK (gave_up IN (0, 1))
    ) STRICT;
    """,
    # v4: episodes the user marked "I already have this": no longer counted as missing (the
    # latest season's aired episodes that aren't downloaded; app.services.missing). A mark
    # goes with its episode. Not read since 3.1.0 (only Plex counts as had); kept, and still
    # carried by backups.
    """
    CREATE TABLE have_episodes (
        episode_id INTEGER PRIMARY KEY REFERENCES episodes (id) ON DELETE CASCADE,
        marked_at  TEXT    NOT NULL                         -- UTC ISO-8601
    ) STRICT;
    """,
    # v5: AirGrabber never saw what the user got before (or elsewhere), so the episodes of the
    # tracked shows that aired before this upgrade count as had: only later ones can become
    # missing. Newly tracked shows got the same start until 3.1.0, which reads only Plex as
    # had and leaves these marks as they are, unread (app/services/plex.py).
    """
    INSERT INTO have_episodes (episode_id, marked_at)
    SELECT e.id, strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
    FROM episodes AS e
    JOIN tracked_shows AS t ON t.show_id = e.show_id
    WHERE e.season > 0 AND e.number IS NOT NULL AND e.type = 'regular'
      AND (
          (e.airstamp IS NOT NULL AND julianday(e.airstamp) <= julianday('now'))
          OR (e.airstamp IS NULL AND e.air_date <= date('now', 'localtime'))
      )
      AND NOT EXISTS (
          SELECT 1 FROM download_history AS h
          WHERE h.media_type = 'tv' AND h.media_id = e.show_id AND h.season = e.season
            AND (h.episode IS NULL OR h.episode = e.number)
      )
    ON CONFLICT (episode_id) DO NOTHING;
    """,
    # v6: subtitles; see SUBTITLES_MIGRATION above.
    SUBTITLES_MIGRATION,
    # v7: grabs taken off the Downloads page; see CLEARED_MIGRATION above.
    CLEARED_MIGRATION,
    # v8: people, each with their own followed series and watchlist; see PROFILES_MIGRATION.
    PROFILES_MIGRATION,
    # v9: grabs the torrent program has had (the Downloads page in sync); see SEEN_MIGRATION.
    SEEN_MIGRATION,
    # v10: what is in Plex; see PLEX_MIGRATION.
    PLEX_MIGRATION,
    # v11: Plex's titles for the Library page; see LIBRARY_MIGRATION.
    LIBRARY_MIGRATION,
    # v12: the folder library's files and places; see FOLDER_LIBRARY_MIGRATION.
    FOLDER_LIBRARY_MIGRATION,
    # v13: the folders' own titles, episodes, films and state; see FOLDER_TABLES_MIGRATION.
    FOLDER_TABLES_MIGRATION,
    # v14: rights per person and approval requests; see RIGHTS_MIGRATION.
    RIGHTS_MIGRATION,
    NOTICES_MIGRATION,
    # v16: titles deleted on purpose; see DELETED_MARKS_MIGRATION.
    DELETED_MARKS_MIGRATION,
)

SHOW_COLUMNS = tuple(Show.model_fields)
EPISODE_COLUMNS = tuple(Episode.model_fields)
HISTORY_COLUMNS = tuple(DownloadRecord.model_fields)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _utc(instant: datetime) -> str:
    """An aware datetime as stored: UTC ISO-8601."""
    return instant.astimezone(UTC).isoformat()


def _upsert_sql(table: str, columns: Sequence[str], key: str = "id") -> str:
    names = ", ".join(columns)
    values = ", ".join(f":{column}" for column in columns)
    updates = ", ".join(f"{column} = excluded.{column}" for column in columns if column != key)
    return f"INSERT INTO {table} ({names}) VALUES ({values}) ON CONFLICT ({key}) DO UPDATE SET {updates}"


def _select(alias: str, columns: Sequence[str], prefix: str) -> str:
    """`s.id AS show__id, s.name AS show__name, ...` — disambiguates columns across a JOIN."""
    return ", ".join(f"{alias}.{column} AS {prefix}{column}" for column in columns)


def _section(row: sqlite3.Row, prefix: str) -> dict[str, Any]:
    return {key.removeprefix(prefix): row[key] for key in row.keys() if key.startswith(prefix)}


def _show_to_row(show: Show) -> dict[str, Any]:
    row = show.model_dump(mode="json")
    row["genres"] = json.dumps(row["genres"])
    return row


def _show_from_row(row: Mapping[str, Any]) -> Show:
    return Show.model_validate({**row, "genres": json.loads(row["genres"])})


def _episode_to_row(episode: Episode) -> dict[str, Any]:
    return episode.model_dump(mode="json")


_SHOW_UPSERT = _upsert_sql("shows", SHOW_COLUMNS)
_EPISODE_UPSERT = _upsert_sql("episodes", EPISODE_COLUMNS)
_SHOW_FIELDS = _select("s", SHOW_COLUMNS, "show__")
_EPISODE_FIELDS = _select("e", EPISODE_COLUMNS, "ep__")

# The season pack grab `h` can hold the episode `e`: `e` had aired when it was grabbed (what came
# out later isn't in it). An episode without a date hadn't. The SQL twin of
# app.services.library.downloaded_ids; tests keep them in step.
_PACK_HOLDS = """
    (
        (e.airstamp IS NOT NULL AND julianday(e.airstamp) <= julianday(h.downloaded_at))
        OR (e.airstamp IS NULL AND e.air_date <= substr(h.downloaded_at, 1, 10))
    )"""

# The grab `h` is a season pack of the episode `e`'s season: recorded under it, or a pack named for
# a range of seasons that includes it (`pack_covers`, app/pack_seasons.py; 2026-12-19).
_PACK_OF_SEASON = "(h.season = e.season OR pack_covers(h.release_title, h.season, e.season))"

_IS_DOWNLOADED = f"""
    EXISTS (
        SELECT 1 FROM download_history AS h
        WHERE h.media_type = 'tv' AND h.media_id = e.show_id
          AND (
              (h.season = e.season AND h.episode = e.number)
              OR (h.episode IS NULL AND {_PACK_OF_SEASON} AND {_PACK_HOLDS})
          )
    )"""

# How long an episode or film that left the folders still counts as had (`folder_gone`): a file
# moved by hand into Plex's folder is had again once Plex has scanned it. After that, without Plex
# having it, it counts as missing again (docs/folder-library/2026-11-16-alongside-plex-design.md).
GONE_GRACE_DAYS = 3

# The `folder_gone` row `g` left the folders less than GONE_GRACE_DAYS ago (by SQLite's 'now').
_GONE_RECENTLY = f"julianday(g.left_at) > julianday('now', '-{GONE_GRACE_DAYS} days')"

# The episode `e` is in Plex (app/services/plex.py): the calendar's "✓ In Plex", the show
# window's Plex marks.
_IN_PLEX = """
    EXISTS (
        SELECT 1 FROM plex_episodes AS p
        WHERE p.show_id = e.show_id AND p.season = e.season AND p.episode = e.number
    )"""

# The episode `e` is had from the folders (app/services/folder_library/): in them now, or it
# left them less than GONE_GRACE_DAYS ago.
_IN_FOLDERS = f"""
    (
        EXISTS (
            SELECT 1 FROM folder_episodes AS f
            WHERE f.show_id = e.show_id AND f.season = e.season AND f.episode = e.number
        )
        OR EXISTS (
            SELECT 1 FROM folder_gone AS g
            WHERE g.kind = 'episode' AND g.show_id = e.show_id AND g.season = e.season
              AND g.episode = e.number AND {_GONE_RECENTLY}
        )
    )"""

# The episode `e` was deleted on purpose (deleted_marks): never missing, due or a gap; it is not had (no have cue).
_DELETED = """
    EXISTS (
        SELECT 1 FROM deleted_marks AS d
        WHERE d.kind = 'episode' AND d.ended_at IS NULL
          AND d.show_id = e.show_id AND d.season = e.season AND d.episode = e.number
    )"""

# The episode `e` is had: in Plex or from the folders (both empty while neither is on), or deleted on purpose. This is
# what counts for have / missing and the automatic downloads (the have cues use _IN_PLEX / _IN_FOLDERS, so a deleted
# episode is still shown as not had).
_IN_LIBRARY = f"""
    ({_IN_PLEX}
     OR {_IN_FOLDERS}
     OR {_DELETED})"""

_CALENDAR_SQL = f"""
    SELECT {_SHOW_FIELDS}, {_EPISODE_FIELDS}, {_IS_DOWNLOADED} AS is_downloaded
    FROM episodes AS e
    JOIN tracked_shows AS t ON t.show_id = e.show_id AND t.profile_id = :profile
    JOIN shows AS s ON s.id = e.show_id
    WHERE e.air_date BETWEEN :start AND :end
    ORDER BY e.air_date, e.airstamp, s.name COLLATE NOCASE, e.season, e.number
"""

# Popular shows the person (:profile) doesn't follow airing in the range: one episode per show per
# day, best `per_day` per day.
# Shows of :types rank first; shows of :fallback_types only after them, so they fill the days with
# few of the first kind (US networks air hardly any new scripted episodes on a Saturday).
_SUGGESTIONS_SQL = f"""
    WITH candidates AS (
        SELECT e.id AS episode_id, e.show_id, e.air_date, s.weight,
               s.type NOT IN (SELECT value FROM json_each(:types)) AS is_fallback,
               ROW_NUMBER() OVER (
                   PARTITION BY e.air_date, e.show_id ORDER BY e.season, e.number
               ) AS nth_of_show
        FROM episodes AS e
        JOIN shows AS s ON s.id = e.show_id
        WHERE e.air_date BETWEEN :start AND :end
          AND e.show_id NOT IN (SELECT show_id FROM tracked_shows WHERE profile_id = :profile)
          AND s.language = :language
          AND s.weight >= :min_weight
          AND (
              s.type IN (SELECT value FROM json_each(:types))
              OR s.type IN (SELECT value FROM json_each(:fallback_types))
          )
    ),
    ranked AS (
        SELECT episode_id, air_date,
               ROW_NUMBER() OVER (
                   PARTITION BY air_date ORDER BY is_fallback, weight DESC, show_id
               ) AS day_rank
        FROM candidates
        WHERE nth_of_show = 1
    )
    SELECT {_SHOW_FIELDS}, {_EPISODE_FIELDS}, 0 AS is_downloaded
    FROM ranked AS r
    JOIN episodes AS e ON e.id = r.episode_id
    JOIN shows AS s ON s.id = e.show_id
    WHERE r.day_rank <= :per_day
    ORDER BY r.air_date, r.day_rank
"""

# Episodes the automatic downloads look after: numbered, non-special episodes with an airstamp,
# of a show anyone follows with the switch on, aired after the earliest moment one of them
# switched it on, never grabbed (an episode or its season pack), not had (in Plex or the folders,
# _IN_LIBRARY; both empty while neither is on) and not given up: everyone's lists at once, each episode once (its tries are the episode's,
# not a person's). A give-up without a try (written before 2026-11-15, when an episode missed
# while the PC was off was given up unsearched) doesn't count: such an episode is open again.
# Instants are compared through julianday(), which reads both the 'Z' and the '+00:00'
# spelling of UTC. `_AUTO_LOOKED_AFTER` is the same without the give-up's condition.
_AUTO_LOOKED_AFTER = f"""
    FROM episodes AS e
    JOIN (
        SELECT show_id, MIN(julianday(auto_since)) AS since FROM tracked_shows
        WHERE auto_download = 1 AND auto_since IS NOT NULL
        GROUP BY show_id
    ) AS t ON t.show_id = e.show_id
    JOIN shows AS s ON s.id = e.show_id
    LEFT JOIN auto_attempts AS a ON a.episode_id = e.id
    WHERE e.season > 0 AND e.number IS NOT NULL AND e.airstamp IS NOT NULL
      AND julianday(e.airstamp) > t.since
      AND NOT {_IS_DOWNLOADED}
      AND NOT {_IN_LIBRARY}
"""
_AUTO_ELIGIBLE = f"""{_AUTO_LOOKED_AFTER}
      AND (COALESCE(a.gave_up, 0) = 0 OR a.tries = 0)
"""
_AUTO_ORDER = "ORDER BY julianday(e.airstamp), s.name COLLATE NOCASE, e.season, e.number"

# The episodes the automatic downloads gave up on after trying (the Downloads page's
# "Couldn't find automatically"): still looked after, still not grabbed nor had; the
# latest give-up (its last try) first, at most :limit.
_AUTO_GIVEN_UP_SQL = f"""
    SELECT {_SHOW_FIELDS}, {_EPISODE_FIELDS}, 0 AS is_downloaded, a.last_try AS given_up_try
    {_AUTO_LOOKED_AFTER}
      AND a.gave_up = 1 AND a.tries >= 1
    ORDER BY julianday(a.last_try) DESC, julianday(e.airstamp) DESC, e.id DESC
    LIMIT :limit
"""

# The episodes being looked for (the download journey): aired within [aired_from, aired_until],
# looked after and not given up, with their tries.
_AUTO_LOOKING_SQL = f"""
    SELECT {_SHOW_FIELDS}, {_EPISODE_FIELDS}, 0 AS is_downloaded,
           COALESCE(a.tries, 0) AS looking_tries, a.last_try AS looking_try
    {_AUTO_ELIGIBLE}
      AND julianday(e.airstamp) >= julianday(:aired_from)
      AND julianday(e.airstamp) <= julianday(:aired_until)
    {_AUTO_ORDER}
    LIMIT 100
"""

# Those aired within [aired_from, aired_until], and those aired before it never tried (missed
# while the PC was off, or while the torrent program or NAS couldn't be reached): the backlog,
# at most :backlog of them (the oldest; NULL: no cap). Untried and least-tried episodes first,
# so episodes that keep coming back with nothing found can't crowd newer ones out of a run;
# among the untried the backlog waits behind the new ones; then the one tried (or stopped at,
# `stamp_auto_attempt`) longest ago, then oldest first.
_AUTO_DUE_SQL = f"""
    SELECT * FROM (
        SELECT {_SHOW_FIELDS}, {_EPISODE_FIELDS}, 0 AS is_downloaded,
               COALESCE(a.tries, 0) AS due_tries,
               COALESCE(a.last_try, '') AS due_last_try,
               julianday(e.airstamp) < julianday(:aired_from) AS due_backlog,
               julianday(e.airstamp) AS due_aired,
               s.name AS due_show, e.season AS due_season, e.number AS due_number,
               ROW_NUMBER() OVER (
                   PARTITION BY julianday(e.airstamp) < julianday(:aired_from)
                   ORDER BY COALESCE(a.last_try, ''), julianday(e.airstamp),
                            s.name COLLATE NOCASE, e.season, e.number
               ) AS due_nth
        {_AUTO_ELIGIBLE}
          AND julianday(e.airstamp) <= julianday(:aired_until)
          AND (julianday(e.airstamp) >= julianday(:aired_from) OR COALESCE(a.tries, 0) = 0)
    )
    WHERE NOT due_backlog OR :backlog IS NULL OR due_nth <= :backlog
    -- A stamp (stamp_auto_attempt) only reorders within the same try count, on purpose.
    ORDER BY due_tries, due_backlog, due_last_try, due_aired, due_show COLLATE NOCASE,
             due_season, due_number
    LIMIT :limit
"""

# Only episodes tried at least once: one never tried stays open until it has been.
_AUTO_OVERDUE_SQL = f"""
    SELECT {_SHOW_FIELDS}, {_EPISODE_FIELDS}, 0 AS is_downloaded
    {_AUTO_ELIGIBLE}
      AND a.tries >= 1
      AND julianday(e.airstamp) < julianday(:aired_before)
    {_AUTO_ORDER}
"""


# Per show the person (:profile) follows, its first numbered episode still to air (the Tracked
# cards' "Next: …").
_NEXT_EPISODES_SQL = f"""
    SELECT {_EPISODE_FIELDS} FROM (
        SELECT e.id,
               ROW_NUMBER() OVER (
                   PARTITION BY e.show_id
                   ORDER BY e.air_date, julianday(e.airstamp), e.season, e.number
               ) AS nth
        FROM episodes AS e
        JOIN tracked_shows AS t ON t.show_id = e.show_id AND t.profile_id = :profile
        WHERE e.season > 0 AND e.number IS NOT NULL
          AND (
              (e.airstamp IS NOT NULL AND julianday(e.airstamp) > julianday(:now))
              OR (e.airstamp IS NULL AND e.air_date >= :today)
          )
    ) AS upcoming
    JOIN episodes AS e ON e.id = upcoming.id
    WHERE upcoming.nth = 1
"""


# The missing episodes of the shows one person (:profile) follows, as the CTE `missing` (id,
# show_id, air_date): the regular
# numbered episodes (seasons from 1) of each show's latest season — the highest with such an
# episode aired (an airstamp up to :now, or without one an air date up to :today) — that aren't
# downloaded (the episode or its season pack) nor had (in Plex or the folders, _IN_LIBRARY;
# together the CTE `pending`) and aired
# long enough ago (an airstamp up to :missing_by, or without one an air date up to :missing_day;
# app.services.missing.missing_cutoffs). `pending` minus `missing` are the "new" episodes. The
# SQL twin of app.services.missing.missing_episodes / new_episodes; tests keep them in step.
# Only run while there is a library (LibraryService): without one nothing is missing.
_MISSING_CTE = f"""
    WITH aired AS (
        SELECT e.id, e.show_id, e.season, e.number, e.air_date, e.airstamp
        FROM episodes AS e
        JOIN tracked_shows AS t ON t.show_id = e.show_id AND t.profile_id = :profile
        WHERE e.season > 0 AND e.number IS NOT NULL AND e.type = 'regular'
          AND (
              (e.airstamp IS NOT NULL AND julianday(e.airstamp) <= julianday(:now))
              OR (e.airstamp IS NULL AND e.air_date <= :today)
          )
    ),
    latest AS (
        SELECT show_id, MAX(season) AS season FROM aired GROUP BY show_id
    ),
    pending AS (
        SELECT e.id, e.show_id, e.air_date, e.airstamp
        FROM aired AS e
        JOIN latest AS l ON l.show_id = e.show_id AND l.season = e.season
        WHERE NOT {_IN_LIBRARY}
          AND NOT {_IS_DOWNLOADED}
    ),
    missing AS (
        SELECT id, show_id, air_date
        FROM pending
        WHERE (airstamp IS NOT NULL AND julianday(airstamp) <= julianday(:missing_by))
           OR (airstamp IS NULL AND air_date <= :missing_day)
    )
"""
# Per tracked show, how many episodes are missing (My shows' badges).
_MISSING_COUNTS_SQL = f"""{_MISSING_CTE}
    SELECT show_id, COUNT(*) AS missing FROM missing GROUP BY show_id
"""
# Per show, the seasons and episodes Plex and the folders have together (the Library's one list).
_HAD_COUNTS_SQL = """
    SELECT show_id, COUNT(DISTINCT season), COUNT(*)
    FROM (
        SELECT show_id, season, episode FROM plex_episodes
        UNION
        SELECT show_id, season, episode FROM folder_episodes
    )
    GROUP BY show_id
"""
# The gaps (My shows ⋯ → Find gaps in Plex…): aired episodes of the shows a person follows
# that aren't had (_IN_LIBRARY), in the seasons from the first to the last one Plex or the
# folders have some of.
_GAPS_SQL = f"""
    WITH have AS (
        SELECT show_id, MIN(season) AS first, MAX(season) AS last
        FROM (
            SELECT show_id, season FROM plex_episodes
            UNION ALL
            SELECT show_id, season FROM folder_episodes
        )
        GROUP BY show_id
    )
    SELECT {_SHOW_FIELDS}, {_EPISODE_FIELDS}, {_IS_DOWNLOADED} AS is_downloaded
    FROM episodes AS e
    JOIN tracked_shows AS t ON t.show_id = e.show_id AND t.profile_id = :profile
    JOIN have AS h ON h.show_id = e.show_id
    JOIN shows AS s ON s.id = e.show_id
    WHERE e.season > 0 AND e.number IS NOT NULL AND e.type = 'regular'
      AND e.season BETWEEN h.first AND h.last
      AND (
          (e.airstamp IS NOT NULL AND julianday(e.airstamp) <= julianday(:now))
          OR (e.airstamp IS NULL AND e.air_date <= :today)
      )
      AND NOT {_IN_LIBRARY}
    ORDER BY s.name COLLATE NOCASE, s.id, e.season, e.number
"""
# The missing episodes airing between :start and :end (the calendar's amber marks).
_MISSING_BETWEEN_SQL = f"""{_MISSING_CTE}
    SELECT id FROM missing WHERE air_date BETWEEN :start AND :end
"""
# The new episodes (aired, not yet missing) airing between :start and :end (the calendar's blue
# "New" notes).
_NEW_BETWEEN_SQL = f"""{_MISSING_CTE}
    SELECT id FROM pending
    WHERE air_date BETWEEN :start AND :end AND id NOT IN (SELECT id FROM missing)
"""


def _missing_params(
    profile_id: int, now: datetime, today: date, missing_by: datetime, missing_day: date
) -> dict[str, str | int]:
    return {
        "profile": profile_id,
        "now": _utc(now),
        "today": today.isoformat(),
        "missing_by": _utc(missing_by),
        "missing_day": missing_day.isoformat(),
    }


_TRACKED_SQL = f"""
    SELECT {_SHOW_FIELDS}, t.tracked_at, t.auto_download, t.synced_at
    FROM tracked_shows AS t JOIN shows AS s ON s.id = t.show_id
    WHERE t.profile_id = :profile
"""

# Every show anyone follows, once (the sync): its earliest follow, whether anyone has its switch on,
# and when it was synced (NULL while any person's row was never synced; sync stamps them all).
_FOLLOWED_SQL = f"""
    SELECT {_SHOW_FIELDS}, MIN(t.tracked_at) AS tracked_at, MAX(t.auto_download) AS auto_download,
           CASE WHEN COUNT(t.synced_at) < COUNT(*) THEN NULL ELSE MIN(t.synced_at) END AS synced_at
    FROM tracked_shows AS t JOIN shows AS s ON s.id = t.show_id
    GROUP BY t.show_id
    ORDER BY s.name COLLATE NOCASE
"""


def _library_entry(row: sqlite3.Row) -> LibraryEntry:
    return LibraryEntry(
        show=_show_from_row(_section(row, "show__")),
        tracked_at=row["tracked_at"],
        auto_download=row["auto_download"],
        synced_at=row["synced_at"],
    )


def _calendar_entry(row: sqlite3.Row, *, is_tracked: bool) -> CalendarEntry:
    return CalendarEntry(
        show=_show_from_row(_section(row, "show__")),
        episode=Episode.model_validate(_section(row, "ep__")),
        is_tracked=is_tracked,
        is_downloaded=bool(row["is_downloaded"]),
    )


class Database:
    """One aiosqlite connection shared by the whole app.

    Every statement goes through an asyncio lock, so a coroutine can never observe (or write
    into) another coroutine's half-finished transaction on the shared connection.
    """

    def __init__(self, conn: aiosqlite.Connection) -> None:
        self._conn = conn
        self._lock = asyncio.Lock()
        self._name = ""  # the file's name: a damaged file is noted under it (app/db_guard.py)
        self.profiles = ProfileRepository(self)
        self.requests = RequestRepository(self)
        self.notices = NoticeRepository(self)
        self.library = LibraryRepository(self)
        self.history = HistoryRepository(self)
        self.settings = SettingsRepository(self)
        self.watchlist = WatchlistRepository(self)
        self.plex = PlexRepository(self)
        self.folders = FolderRepository(self)
        self.library_files = LibraryFileRepository(self)
        self.watch_places = WatchPlaceRepository(self)

    @classmethod
    async def open(cls, path: Path | str) -> Database:
        # Autocommit mode: transactions are opened explicitly by `transaction()`.
        conn = await aiosqlite.connect(path, isolation_level=None)
        try:
            conn.row_factory = aiosqlite.Row
            # A season pack named for a range holds every season in it (app/pack_seasons.py).
            await conn.create_function("pack_covers", 3, pack_seasons.covers, deterministic=True)
            for pragma in (
                "foreign_keys = ON",
                f"journal_mode = {db_guard.journal_mode()}",
                "synchronous = NORMAL",
            ):
                await conn.execute(f"PRAGMA {pragma}")
            db = cls(conn)
            db._name = Path(path).name
            await db._migrate()
            await db._check_columns()
        except BaseException:
            await conn.close()
            raise
        return db

    async def close(self) -> None:
        async with self._lock:
            await self._conn.close()

    async def fetch_all(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> list[sqlite3.Row]:
        async with self._lock:
            try:
                return list(await self._conn.execute_fetchall(sql, params))
            except sqlite3.DatabaseError as exc:
                db_guard.found(self._name, exc)  # a damaged file: repaired at the next start
                raise

    async def fetch_one(
        self, sql: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> sqlite3.Row | None:
        rows = await self.fetch_all(sql, params)
        return rows[0] if rows else None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """Atomic unit of work. Use the yielded connection — not `fetch_*` — inside the block."""
        async with self._lock:
            try:
                # Inside the try: a task cancelled here leaves BEGIN on its way to the worker
                # thread, and the ROLLBACK behind it closes what it opens.
                await self._conn.execute("BEGIN IMMEDIATE")
                yield self._conn
            except BaseException as exc:
                if isinstance(exc, sqlite3.DatabaseError):
                    db_guard.found(self._name, exc)  # a damaged file: repaired at the next start
                with contextlib.suppress(sqlite3.OperationalError):  # BEGIN itself failed
                    await self._conn.execute("ROLLBACK")
                raise
            else:
                await self._conn.execute("COMMIT")

    async def _migrate(self) -> None:
        row = await self.fetch_one("PRAGMA user_version")
        current = row[0] if row else 0
        if current > len(MIGRATIONS):
            raise RuntimeError(
                f"Database schema v{current} is newer than this build supports (v{len(MIGRATIONS)})"
            )
        for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
            log.info("Migrating database schema to v%d", version)
            async with self._lock:
                try:
                    await self._conn.executescript(
                        f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {version};\nCOMMIT;"
                    )
                except BaseException:
                    with contextlib.suppress(sqlite3.OperationalError):
                        await self._conn.execute("ROLLBACK")
                    raise

    async def _check_columns(self) -> None:
        """Fail fast if a table drifts from the model it is mapped to."""
        mapped: tuple[tuple[str, type[BaseModel]], ...] = (
            ("shows", Show),
            ("episodes", Episode),
            ("download_history", DownloadRecord),
        )
        for table, model in mapped:
            rows = await self.fetch_all(f"PRAGMA table_info({table})")
            columns = {row["name"] for row in rows}
            if columns != set(model.model_fields):
                raise RuntimeError(
                    f"Table {table!r} columns {sorted(columns)} don't match "
                    f"{model.__name__} fields {sorted(model.model_fields)}"
                )


def _profile(row: sqlite3.Row) -> Profile:
    try:
        colour = ProfileColour(row["colour"])
    except ValueError:  # a newer version's colour
        colour = ProfileColour.BLUE
    return Profile(
        id=row["id"],
        name=row["name"],
        colour=colour,
        created_at=row["created_at"],
        rights=_rights(row["rights"]) if "rights" in row.keys() else None,
    )


def _rights(text: str | None) -> Rights | None:
    """A stored row's rights; one that doesn't read allows nothing."""
    if text is None:
        return None
    try:
        return Rights.model_validate_json(text)
    except ValidationError:
        log.warning("A person's stored rights don't read: they may do nothing")
        return Rights()


_PEOPLE_SQL = (
    "SELECT p.*, r.rights AS rights FROM profiles AS p "
    "LEFT JOIN person_rights AS r ON r.profile_id = p.id ORDER BY p.id"
)
_SET_RIGHTS_SQL = (
    "INSERT INTO person_rights (profile_id, rights) VALUES (?, ?) "
    "ON CONFLICT (profile_id) DO UPDATE SET rights = excluded.rights"
)


class ProfileRepository:
    """The people who share AirGrabber (app/services/profiles.py). Removing a person removes
    their followed shows and watchlist (the foreign keys cascade); the last one is never
    removed."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def all(self) -> list[Profile]:
        """Every person, oldest first, with what they may do (None: not stored yet)."""
        rows = await self._db.fetch_all(_PEOPLE_SQL)
        return [_profile(row) for row in rows]

    async def set_rights(self, profile_id: int, rights: Rights) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(_SET_RIGHTS_SQL, (profile_id, rights.model_dump_json()))

    async def add(
        self,
        name: str | None,
        colour: ProfileColour,
        when: datetime,
        rights: Rights | None = None,
    ) -> Profile:
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO profiles (name, colour, created_at) VALUES (?, ?, ?)",
                (name, colour.value, _utc(when)),
            )
            row_id = cursor.lastrowid
            if rights is not None:
                await conn.execute(_SET_RIGHTS_SQL, (row_id, rights.model_dump_json()))
            rows = await conn.execute_fetchall("SELECT * FROM profiles WHERE id = ?", (row_id,))
        return _profile(list(rows)[0]).model_copy(update={"rights": rights})

    async def update(self, profile_id: int, *, name: str | None, colour: ProfileColour) -> bool:
        """A person's name (None: unnamed, "Me") and colour; False when they are gone."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "UPDATE profiles SET name = ?, colour = ? WHERE id = ?",
                (name, colour.value, profile_id),
            )
            return cursor.rowcount > 0

    async def remove(self, profile_id: int) -> bool:
        """Remove a person with their lists; never the last one. Returns whether they went."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM profiles WHERE id = ? AND (SELECT COUNT(*) FROM profiles) > 1",
                (profile_id,),
            )
            return cursor.rowcount > 0


class NoticeRepository:
    """The bell's kept notices and each device's read marks."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def add(
        self,
        *,
        at: datetime,
        kind: str,
        payload: str,
        for_person: int | None,
        for_managers: bool,
        drop_before: datetime,
    ) -> None:
        """Keep one, and drop what was posted before `drop_before`. One for a person who is
        gone is not kept."""
        async with self._db.transaction() as conn:
            await conn.execute("DELETE FROM kept_notices WHERE at < ?", (_utc(drop_before),))
            await conn.execute(
                "INSERT INTO kept_notices (at, kind, payload, for_person, for_managers) "
                "SELECT :at, :kind, :payload, :person, :managers WHERE :person IS NULL "
                "OR EXISTS (SELECT 1 FROM profiles WHERE id = :person)",
                {
                    "at": _utc(at), "kind": kind, "payload": payload,
                    "person": for_person, "managers": for_managers,
                },
            )

    async def since(self, moment: datetime, kind: str | None = None) -> list[sqlite3.Row]:
        """Those posted at or after `moment`, newest first."""
        return await self._db.fetch_all(
            "SELECT * FROM kept_notices WHERE at >= :since AND (:kind IS NULL OR kind = :kind) "
            "ORDER BY id DESC",
            {"since": _utc(moment), "kind": kind},
        )

    async def read_by(self, device_id: str) -> frozenset[int]:
        rows = await self._db.fetch_all(
            "SELECT notice_id FROM notice_reads WHERE device_id = ?", (device_id,)
        )
        return frozenset(row["notice_id"] for row in rows)

    async def mark_read(self, device_id: str, notice_ids: Iterable[int]) -> None:
        """Ids of no kept notice are passed over."""
        async with self._db.transaction() as conn:
            await conn.executemany(
                "INSERT OR IGNORE INTO notice_reads (device_id, notice_id) "
                "SELECT ?, id FROM kept_notices WHERE id = ?",
                [(device_id, notice_id) for notice_id in notice_ids],
            )


class RequestRepository:
    """Requests waiting for a library manager (app/services/approvals.py); one per person and
    thing. Removing a person removes theirs (the foreign key cascades)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def put(self, profile_id: int, thing: str, payload: str, when: datetime) -> tuple[int, bool]:
        """Keep a request: (its id, True when it is new). Asked again, the open one takes the
        newer payload and keeps its place."""
        async with self._db.transaction() as conn:
            rows = list(
                await conn.execute_fetchall(
                    "SELECT id FROM approval_requests WHERE profile_id = ? AND thing = ?",
                    (profile_id, thing),
                )
            )
            if rows:
                request_id = int(rows[0][0])
                await conn.execute(
                    "UPDATE approval_requests SET payload = ? WHERE id = ?", (payload, request_id)
                )
                return request_id, False
            cursor = await conn.execute(
                "INSERT INTO approval_requests (profile_id, thing, payload, created_at)"
                " VALUES (?, ?, ?, ?)",
                (profile_id, thing, payload, _utc(when)),
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid, True

    async def all(self) -> list[tuple[int, int, str, str]]:
        """(id, person, payload, when it was asked), the oldest first."""
        rows = await self._db.fetch_all(
            "SELECT id, profile_id, payload, created_at FROM approval_requests"
            " ORDER BY created_at, id"
        )
        return [(int(row[0]), int(row[1]), str(row[2]), str(row[3])) for row in rows]

    async def remove(self, request_id: int) -> bool:
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM approval_requests WHERE id = ?", (request_id,)
            )
            return cursor.rowcount > 0


class LibraryRepository:
    """Shows and their episodes (shared), and which of them each person follows (per person:
    every method that takes `profile_id`; the automatic downloads, the sync and the cleanup of
    the schedule cache look at everyone's)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def save_show(self, show: Show, episodes: Iterable[Episode] | None = None) -> None:
        """Upsert a show; when `episodes` is given it becomes the show's complete episode list."""
        episode_rows = None if episodes is None else [_episode_to_row(e) for e in episodes]
        if episode_rows and any(row["show_id"] != show.id for row in episode_rows):
            raise ValueError(f"Episodes passed to save_show must all belong to show {show.id}")
        async with self._db.transaction() as conn:
            await conn.execute(_SHOW_UPSERT, _show_to_row(show))
            if episode_rows is not None:
                # Only episodes that are gone are deleted (the rest are upserted), so rows that
                # cascade from an episode, like its auto_attempts, survive a refresh.
                await conn.execute(
                    "DELETE FROM episodes WHERE show_id = ? "
                    "AND id NOT IN (SELECT value FROM json_each(?))",
                    (show.id, json.dumps([row["id"] for row in episode_rows])),
                )
                await conn.executemany(_EPISODE_UPSERT, episode_rows)

    async def save_schedule_day(
        self, day: date, shows: Iterable[Show], episodes: Iterable[Episode], *, whole: bool = True
    ) -> None:
        """Cache one day of TVMaze's schedules (feeds the calendar's suggestions). `whole`: all of
        them came in; otherwise the day counts as not fetched, and is tried again at the next look."""
        async with self._db.transaction() as conn:
            await conn.executemany(_SHOW_UPSERT, [_show_to_row(s) for s in shows])
            await conn.executemany(_EPISODE_UPSERT, [_episode_to_row(e) for e in episodes])
            if whole:
                await conn.execute(
                    "INSERT INTO schedule_fetches (air_date, fetched_at) VALUES (?, ?) "
                    "ON CONFLICT (air_date) DO UPDATE SET fetched_at = excluded.fetched_at",
                    (day.isoformat(), _now()),
                )

    async def track(self, show_id: int, *, profile_id: int, auto_download: bool = False) -> None:
        """Add a show to a person's library. The show must already be saved (`save_show`).

        `auto_download` switches its automatic downloads on from now. A show the person
        already follows keeps its switch. A show another person follows is synced already:
        this follow starts with the same `synced_at`.
        """
        now = _now()
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO tracked_shows "
                "(profile_id, show_id, tracked_at, auto_download, auto_since, synced_at) "
                "VALUES (:profile, :show, :now, :auto, :since, "
                "        (SELECT MIN(synced_at) FROM tracked_shows WHERE show_id = :show)) "
                "ON CONFLICT (profile_id, show_id) DO NOTHING",
                {
                    "profile": profile_id,
                    "show": show_id,
                    "now": now,
                    "auto": auto_download,
                    "since": now if auto_download else None,
                },
            )

    async def set_auto_download(
        self, show_id: int, on: bool, *, profile_id: int, since: datetime | None = None
    ) -> None:
        """Switch a person's automatic downloads of a show they follow on (from `since`,
        default now) or off.

        Switching on a switch that is already on keeps the moment it went on; switching off
        forgets it. A show the person doesn't follow is ignored.
        """
        async with self._db.transaction() as conn:
            if on:
                await conn.execute(
                    "UPDATE tracked_shows SET auto_download = 1, auto_since = ? "
                    "WHERE profile_id = ? AND show_id = ? "
                    "AND (auto_download = 0 OR auto_since IS NULL)",
                    (_now() if since is None else _utc(since), profile_id, show_id),
                )
            else:
                await conn.execute(
                    "UPDATE tracked_shows SET auto_download = 0, auto_since = NULL "
                    "WHERE profile_id = ? AND show_id = ?",
                    (profile_id, show_id),
                )

    async def auto_due(
        self,
        *,
        aired_from: datetime,
        aired_until: datetime,
        limit: int,
        backlog: int | None = None,
    ) -> list[CalendarEntry]:
        """Episodes the automatic downloads should fetch now, at most `limit`: least tried
        first, those aired within the window before the older ones never tried (the backlog),
        then the one tried (or stopped at) longest ago, then oldest first.

        Those of a show anyone follows with the switch on, numbered and not specials (season
        0), with an airstamp after the earliest moment one of them switched it on and within
        [aired_from, aired_until] (or before `aired_from` and never tried: at most `backlog` of
        those, None = no cap), not in the download history (nor their season pack), not had
        (in Plex or the folders, _IN_LIBRARY) and not given up. Each episode once, however many people follow its show.
        """
        rows = await self._db.fetch_all(
            _AUTO_DUE_SQL,
            {
                "aired_from": _utc(aired_from),
                "aired_until": _utc(aired_until),
                "limit": limit,
                "backlog": backlog,
            },
        )
        return [_calendar_entry(row, is_tracked=True) for row in rows]

    async def auto_looking(
        self, *, aired_from: datetime, aired_until: datetime
    ) -> list[tuple[CalendarEntry, int, datetime | None]]:
        """The episodes the automatic downloads are looking for that aired in the window, with
        how often each was tried and when last."""
        rows = await self._db.fetch_all(
            _AUTO_LOOKING_SQL,
            {"aired_from": _utc(aired_from), "aired_until": _utc(aired_until)},
        )
        return [
            (
                _calendar_entry(row, is_tracked=True),
                row["looking_tries"],
                datetime.fromisoformat(row["looking_try"]).astimezone(UTC)
                if row["looking_try"]
                else None,
            )
            for row in rows
        ]

    async def followers(self) -> dict[int, tuple[int, ...]]:
        """Who follows each followed show."""
        rows = await self._db.fetch_all(
            "SELECT show_id, profile_id FROM tracked_shows ORDER BY show_id, profile_id"
        )
        people: dict[int, list[int]] = {}
        for row in rows:
            people.setdefault(row["show_id"], []).append(row["profile_id"])
        return {show: tuple(ids) for show, ids in people.items()}

    async def record_auto_attempt(self, episode_id: int, when: datetime) -> None:
        """Count one more automatic try at an episode (ignored if the episode is gone). A
        give-up without a try (from before 2026-11-15) is undone by it, so the episode can be
        given up again, as tried."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO auto_attempts (episode_id, tries, last_try) "
                "SELECT id, 1, :when FROM episodes WHERE id = :id "
                "ON CONFLICT (episode_id) DO UPDATE SET "
                "tries = auto_attempts.tries + 1, last_try = excluded.last_try, "
                "gave_up = CASE WHEN auto_attempts.tries = 0 THEN 0 ELSE auto_attempts.gave_up END",
                {"id": episode_id, "when": _utc(when)},
            )

    async def stamp_auto_attempt(self, episode_id: int, when: datetime) -> None:
        """A run stopped at this episode for the program's or the NAS's sake: stamp its last
        try without counting one, so the next run puts it behind the others (ignored if the
        episode is gone)."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO auto_attempts (episode_id, tries, last_try) "
                "SELECT id, 0, :when FROM episodes WHERE id = :id "
                "ON CONFLICT (episode_id) DO UPDATE SET last_try = excluded.last_try",
                {"id": episode_id, "when": _utc(when)},
            )

    async def auto_give_up(self, *, aired_before: datetime) -> list[CalendarEntry]:
        """Mark as given up every episode the automatic downloads look after that was tried at
        least once, aired before `aired_before` and still isn't downloaded nor had (in Plex or
        the folders); returns them, oldest first.

        Each episode is given up once: later calls skip it. One never tried is left open (it is
        due until tried: `auto_due`). The row keeps its last try.
        """
        async with self._db.transaction() as conn:
            rows = await conn.execute_fetchall(
                _AUTO_OVERDUE_SQL, {"aired_before": _utc(aired_before)}
            )
            entries = [_calendar_entry(row, is_tracked=True) for row in rows]
            await conn.executemany(
                "UPDATE auto_attempts SET gave_up = 1 WHERE episode_id = ?",
                [(entry.episode.id,) for entry in entries],
            )
        return entries

    async def auto_given_up(self, *, limit: int) -> list[tuple[CalendarEntry, datetime]]:
        """The episodes the automatic downloads gave up on after trying, with their last try,
        the latest first, at most `limit` (see _AUTO_GIVEN_UP_SQL)."""
        rows = await self._db.fetch_all(_AUTO_GIVEN_UP_SQL, {"limit": limit})
        return [
            (
                _calendar_entry(row, is_tracked=True),
                datetime.fromisoformat(row["given_up_try"]).astimezone(UTC),
            )
            for row in rows
        ]

    async def auto_try_again(self, episode_id: int) -> None:
        """Forget an episode's give-up and its tries (the Downloads page's "Try again"): the
        next automatic run includes it, as one never tried. Its last try stays."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE auto_attempts SET gave_up = 0, tries = 0 WHERE episode_id = ?",
                (episode_id,),
            )

    async def untrack(self, show_id: int, *, profile_id: int) -> FollowRecord | None:
        """Take a show off a person's library: the follow as it was (for Undo), or None when
        they didn't follow it. The show, its episodes and their "I already have this" marks
        stay: they are shared (another person may follow it; `prune_schedule` forgets what
        nobody follows)."""
        async with self._db.transaction() as conn:
            rows = await conn.execute_fetchall(
                "SELECT show_id, profile_id, tracked_at, auto_download, synced_at, auto_since "
                "FROM tracked_shows WHERE profile_id = ? AND show_id = ?",
                (profile_id, show_id),
            )
            await conn.execute(
                "DELETE FROM tracked_shows WHERE profile_id = ? AND show_id = ?",
                (profile_id, show_id),
            )
        for row in rows:
            return FollowRecord(
                show_id=row[0],
                profile_id=row[1],
                tracked_at=row[2],
                auto_download=bool(row[3]),
                synced_at=row[4],
                auto_since=row[5],
            )
        return None

    async def restore_follow(self, record: FollowRecord) -> bool:
        """Put a removed follow back as it was (Undo); False when the show left the cache
        meanwhile, or is followed again already."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT OR IGNORE INTO tracked_shows "
                "(profile_id, show_id, tracked_at, auto_download, synced_at, auto_since) "
                "SELECT ?, id, ?, ?, ?, ? FROM shows WHERE id = ?",
                (
                    record.profile_id,
                    record.tracked_at,
                    int(record.auto_download),
                    record.synced_at,
                    record.auto_since,
                    record.show_id,
                ),
            )
            return cursor.rowcount > 0

    async def untrack_ended(self, *, profile_id: int) -> int:
        """Drop every show a person follows whose status is Ended (other people keep theirs).
        Returns how many were removed."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM tracked_shows WHERE profile_id = ? "
                "AND show_id IN (SELECT id FROM shows WHERE status = 'Ended')",
                (profile_id,),
            )
            return cursor.rowcount

    async def mark_synced(self, show_id: int) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE tracked_shows SET synced_at = ? WHERE show_id = ?", (_now(), show_id)
            )

    async def mark_synced_many(self, show_ids: Iterable[int]) -> None:
        now = _now()
        rows = [(now, show_id) for show_id in show_ids]
        if not rows:
            return
        async with self._db.transaction() as conn:
            await conn.executemany("UPDATE tracked_shows SET synced_at = ? WHERE show_id = ?", rows)

    async def prune_schedule(self, before: date) -> int:
        """Forget cached schedule data from before `before` for shows nobody follows.

        Deletes those shows' older episodes, shows nobody follows left without any episode,
        and the matching `schedule_fetches` rows. A show anyone follows keeps every episode
        (and so their "I already have this" marks). Returns how many episodes were deleted.
        """
        cutoff = before.isoformat()
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM episodes WHERE air_date < ? "
                "AND show_id NOT IN (SELECT show_id FROM tracked_shows)",
                (cutoff,),
            )
            deleted = cursor.rowcount
            await conn.execute(
                "DELETE FROM shows WHERE id NOT IN (SELECT show_id FROM tracked_shows) "
                "AND NOT EXISTS (SELECT 1 FROM episodes AS e WHERE e.show_id = shows.id)"
            )
            await conn.execute("DELETE FROM schedule_fetches WHERE air_date < ?", (cutoff,))
        return deleted

    async def get_show(self, show_id: int) -> Show | None:
        row = await self._db.fetch_one("SELECT * FROM shows WHERE id = ?", (show_id,))
        return _show_from_row(dict(row)) if row else None

    async def tracked(self, *, profile_id: int) -> list[LibraryEntry]:
        """The shows a person follows, by name."""
        rows = await self._db.fetch_all(
            f"{_TRACKED_SQL} ORDER BY s.name COLLATE NOCASE", {"profile": profile_id}
        )
        return [_library_entry(row) for row in rows]

    async def tracked_entry(self, show_id: int, *, profile_id: int) -> LibraryEntry | None:
        """A person's library entry of one show; None when they don't follow it."""
        row = await self._db.fetch_one(
            f"{_TRACKED_SQL} AND t.show_id = :show", {"profile": profile_id, "show": show_id}
        )
        return _library_entry(row) if row else None

    async def tracked_ids(self, *, profile_id: int) -> frozenset[int]:
        """The shows a person follows."""
        rows = await self._db.fetch_all(
            "SELECT show_id FROM tracked_shows WHERE profile_id = ?", (profile_id,)
        )
        return frozenset(row["show_id"] for row in rows)

    async def followed(self) -> list[LibraryEntry]:
        """Every show anyone follows, once, by name (the sync): see _FOLLOWED_SQL."""
        rows = await self._db.fetch_all(_FOLLOWED_SQL)
        return [_library_entry(row) for row in rows]

    async def followed_ids(self) -> frozenset[int]:
        """The shows anyone follows."""
        rows = await self._db.fetch_all("SELECT DISTINCT show_id FROM tracked_shows")
        return frozenset(row["show_id"] for row in rows)

    async def episodes(self, show_id: int) -> list[Episode]:
        rows = await self._db.fetch_all(
            "SELECT * FROM episodes WHERE show_id = ? ORDER BY season, number", (show_id,)
        )
        return [Episode.model_validate(dict(row)) for row in rows]

    async def next_episodes(
        self, *, profile_id: int, now: datetime, today: date
    ) -> list[Episode]:
        """Per show a person follows, its first numbered episode still to air: an airstamp
        after `now`, or (without one) an air date from `today` on. Shows with nothing upcoming
        are left out."""
        rows = await self._db.fetch_all(
            _NEXT_EPISODES_SQL,
            {"profile": profile_id, "now": _utc(now), "today": today.isoformat()},
        )
        return [Episode.model_validate(_section(row, "ep__")) for row in rows]

    async def missing_counts(
        self,
        *,
        profile_id: int,
        now: datetime,
        today: date,
        missing_by: datetime,
        missing_day: date,
    ) -> dict[int, int]:
        """Per id of a show the person follows, how many episodes of its latest season are
        missing (see
        _MISSING_CTE): the latest season by what aired by `now` (without an airstamp: by
        `today`), missing when aired by `missing_by` (without an airstamp: by `missing_day`).
        Shows with none are left out."""
        rows = await self._db.fetch_all(
            _MISSING_COUNTS_SQL, _missing_params(profile_id, now, today, missing_by, missing_day)
        )
        return {row["show_id"]: row["missing"] for row in rows}

    async def missing_between(
        self,
        start: date,
        end: date,
        *,
        profile_id: int,
        now: datetime,
        today: date,
        missing_by: datetime,
        missing_day: date,
    ) -> frozenset[int]:
        """Ids of the missing episodes of the shows a person follows (see _MISSING_CTE,
        `missing_counts`) airing between `start` and `end` (inclusive)."""
        rows = await self._db.fetch_all(
            _MISSING_BETWEEN_SQL,
            {
                **_missing_params(profile_id, now, today, missing_by, missing_day),
                "start": start.isoformat(),
                "end": end.isoformat(),
            },
        )
        return frozenset(row["id"] for row in rows)

    async def new_between(
        self,
        start: date,
        end: date,
        *,
        profile_id: int,
        now: datetime,
        today: date,
        missing_by: datetime,
        missing_day: date,
    ) -> frozenset[int]:
        """Ids of the new episodes of the shows a person follows (aired, neither downloaded nor
        had in Plex or the folders, not yet missing; see _MISSING_CTE) airing between `start`
        and `end` (inclusive)."""
        rows = await self._db.fetch_all(
            _NEW_BETWEEN_SQL,
            {
                **_missing_params(profile_id, now, today, missing_by, missing_day),
                "start": start.isoformat(),
                "end": end.isoformat(),
            },
        )
        return frozenset(row["id"] for row in rows)

    async def plex_between(self, start: date, end: date) -> frozenset[int]:
        """Ids of the episodes airing between `start` and `end` (inclusive) that are in Plex
        (the calendar's stack cards, "✓ In Plex"). Plex only: the folders' are
        `folder_between`."""
        rows = await self._db.fetch_all(
            f"SELECT e.id FROM episodes AS e WHERE e.air_date BETWEEN ? AND ? AND {_IN_PLEX}",
            (start.isoformat(), end.isoformat()),
        )
        return frozenset(row["id"] for row in rows)

    async def folder_between(self, start: date, end: date) -> frozenset[int]:
        """Ids of the episodes airing between `start` and `end` (inclusive) had from the
        folders (in them, or left them less than GONE_GRACE_DAYS ago) that Plex doesn't have:
        with Plex connected, the calendar's "✓ Downloaded"."""
        rows = await self._db.fetch_all(
            f"""
            SELECT e.id FROM episodes AS e
            WHERE e.air_date BETWEEN ? AND ? AND {_IN_FOLDERS} AND NOT {_IN_PLEX}
            """,
            (start.isoformat(), end.isoformat()),
        )
        return frozenset(row["id"] for row in rows)

    async def downloaded_between(
        self, start: date, end: date, today: date, since: datetime
    ) -> frozenset[int]:
        """Ids of the episodes airing between `start` and `end` (inclusive) that AirGrabber
        downloaded since `since` and that aren't had, neither in Plex nor from the folders
        (the calendar's "✓ Downloaded": on its way; one the folders have is `folder_between`'s).
        Only an episode that has aired, and only a recent grab: an older one Plex doesn't have
        was deleted there."""
        rows = await self._db.fetch_all(
            f"""
            SELECT e.id FROM episodes AS e
            WHERE e.air_date BETWEEN ? AND ? AND e.air_date <= ?
              AND EXISTS (
                  SELECT 1 FROM download_history AS h
                  WHERE h.media_type = 'tv' AND h.media_id = e.show_id
                    AND julianday(h.downloaded_at) >= julianday(?)
                    AND (
                        (h.season = e.season AND h.episode = e.number)
                        OR (h.episode IS NULL AND {_PACK_OF_SEASON} AND {_PACK_HOLDS})
                    )
              )
              AND NOT {_IN_LIBRARY}
            """,
            (start.isoformat(), end.isoformat(), today.isoformat(), since.isoformat()),
        )
        return frozenset(row["id"] for row in rows)

    # -- titles deleted on purpose (app/services/deleted_marks.py; DELETED_MARKS_MIGRATION) ----------------------------

    _SHOW_OF = (
        "SELECT show_id FROM folder_titles WHERE kind = 'show' AND tmdb_id = :tmdb AND show_id IS NOT NULL "
        "UNION SELECT show_id FROM plex_titles WHERE kind = 'show' AND tmdb_id = :tmdb AND show_id IS NOT NULL"
    )

    async def mark_deleted(
        self, marks: Iterable[DeletedMark], *, now: datetime, pending: bool = False, revive: bool = False
    ) -> list[DeletedMark]:
        """Write the marks (an episode range as one mark per episode); the ones that were not live before come
        back (one per episode written: `episode_end` None), so a refusal can take just those away again. A mark
        that was ended stays ended unless `revive`: a new delete of the title (the daily look and a start-up never
        bring back a mark the person ended)."""
        written: list[DeletedMark] = []
        async with self._db.transaction() as conn:
            for mark in marks:
                spots: list[tuple[int | None, int | None]] = (
                    [(None, None)] if mark.kind == "movie"
                    else [(mark.season, number) for number in mark.numbers()]
                )
                for season, number in spots:
                    cursor = await conn.execute(
                        "INSERT OR IGNORE INTO deleted_marks (kind, tmdb_id, show_id, season, episode, pending, marked_at) "
                        f"VALUES (:kind, :tmdb, CASE WHEN :kind = 'episode' THEN (SELECT show_id FROM ({self._SHOW_OF}) LIMIT 1) END, "
                        ":season, :episode, "
                        ":pending, :at)",
                        {
                            "kind": mark.kind, "tmdb": mark.tmdb_id, "season": season, "episode": number,
                            "pending": int(pending), "at": _utc(now),
                        },
                    )
                    fresh = cursor.rowcount > 0
                    if not fresh and revive:
                        cursor = await conn.execute(
                            "UPDATE deleted_marks SET ended_at = NULL, pending = :pending, marked_at = :at "
                            "WHERE kind = :kind AND tmdb_id = :tmdb AND season IS :season AND episode IS :episode "
                            "AND ended_at IS NOT NULL",
                            {
                                "kind": mark.kind, "tmdb": mark.tmdb_id, "season": season, "episode": number,
                                "pending": int(pending), "at": _utc(now),
                            },
                        )
                        fresh = cursor.rowcount > 0
                    if fresh:
                        written.append(
                            DeletedMark(kind=mark.kind, tmdb_id=mark.tmdb_id, season=season, episode=number)
                        )
        return written

    async def unmark_deleted(
        self, marks: Iterable[DeletedMark], *, now: datetime, season_pack: bool = False
    ) -> int:
        """End the marks (a range as its episodes): how many were live. `season_pack`: a season's pack was fetched by
        the person, so every episode of the season's marks ends. An ended mark is kept (`ended_at`) so the daily look
        doesn't write it again from a group still in Deleted."""
        gone = 0
        stamp = _utc(now)
        async with self._db.transaction() as conn:
            for mark in marks:
                if mark.kind == "movie":
                    cursor = await conn.execute(
                        "UPDATE deleted_marks SET ended_at = ?, pending = 0 "
                        "WHERE kind = 'movie' AND tmdb_id = ? AND ended_at IS NULL",
                        (stamp, mark.tmdb_id),
                    )
                    gone += cursor.rowcount
                    continue
                if season_pack or mark.episode is None:
                    cursor = await conn.execute(
                        "UPDATE deleted_marks SET ended_at = ?, pending = 0 "
                        "WHERE kind = 'episode' AND tmdb_id = ? AND season IS ? AND ended_at IS NULL",
                        (stamp, mark.tmdb_id, mark.season),
                    )
                    gone += cursor.rowcount
                    continue
                for number in mark.numbers():
                    cursor = await conn.execute(
                        "UPDATE deleted_marks SET ended_at = ?, pending = 0 "
                        "WHERE kind = 'episode' AND tmdb_id = ? AND season IS ? AND episode = ? AND ended_at IS NULL",
                        (stamp, mark.tmdb_id, mark.season, number),
                    )
                    gone += cursor.rowcount
        return gone

    async def unmark_download(
        self, show_or_film: int, *, movie: bool, season: int | None, episode: int | None, now: datetime
    ) -> int:
        """The person's own download of a film (TMDB id), an episode or a season (a TVMaze show id) ends its marks
        (kept as ended, see `unmark_deleted`). How many live marks ended."""
        stamp = _utc(now)
        async with self._db.transaction() as conn:
            if movie:
                cursor = await conn.execute(
                    "UPDATE deleted_marks SET ended_at = ?, pending = 0 "
                    "WHERE kind = 'movie' AND tmdb_id = ? AND ended_at IS NULL",
                    (stamp, show_or_film),
                )
            elif episode is None:
                cursor = await conn.execute(
                    "UPDATE deleted_marks SET ended_at = ?, pending = 0 "
                    "WHERE kind = 'episode' AND show_id = ? AND season IS ? AND ended_at IS NULL",
                    (stamp, show_or_film, season),
                )
            else:
                cursor = await conn.execute(
                    "UPDATE deleted_marks SET ended_at = ?, pending = 0 "
                    "WHERE kind = 'episode' AND show_id = ? AND season IS ? AND episode = ? AND ended_at IS NULL",
                    (stamp, show_or_film, season, episode),
                )
        return cursor.rowcount

    async def settle_deleted(self, kept: Iterable[DeletedMark], *, older_than: datetime) -> int:
        """The pending marks written before `older_than` end their wait: the ones `kept` (what the groups in Deleted
        still hold) stay as marks, the others (a job a restart cut short that moved nothing) are taken away. How many
        went."""
        keep = {
            (mark.kind, mark.tmdb_id, mark.season, number)
            for mark in kept
            for number in (mark.numbers() if mark.kind == "episode" else [None])
        }
        rows = await self._db.fetch_all(
            "SELECT rowid AS id, kind, tmdb_id, season, episode FROM deleted_marks "
            "WHERE pending = 1 AND ended_at IS NULL AND marked_at < ?",
            (_utc(older_than),),
        )
        gone = [row["id"] for row in rows if (row["kind"], row["tmdb_id"], row["season"], row["episode"]) not in keep]
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE deleted_marks SET pending = 0 WHERE pending = 1 AND marked_at < ?", (_utc(older_than),)
            )
            if gone:
                await conn.execute(
                    "DELETE FROM deleted_marks WHERE rowid IN (SELECT value FROM json_each(?))", (json.dumps(gone),)
                )
        return len(gone)

    async def settle_pending(self, marks: Iterable[DeletedMark]) -> None:
        """These marks' job has ended: they stay (no longer pending)."""
        async with self._db.transaction() as conn:
            for mark in marks:
                for number in (mark.numbers() if mark.kind == "episode" else [None]):
                    await conn.execute(
                        "UPDATE deleted_marks SET pending = 0 WHERE kind = ? AND tmdb_id = ? "
                        "AND season IS ? AND episode IS ?",
                        (mark.kind, mark.tmdb_id, mark.season, number),
                    )

    async def complete_deleted(self) -> int:
        """Marks whose show wasn't matched to TVMaze when they were written: find it now (from the folders' and
        Plex's titles). How many were completed."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "UPDATE deleted_marks SET show_id = (SELECT show_id FROM (SELECT show_id FROM folder_titles "
                "WHERE kind = 'show' AND tmdb_id = deleted_marks.tmdb_id AND show_id IS NOT NULL "
                "UNION SELECT show_id FROM plex_titles WHERE kind = 'show' AND tmdb_id = deleted_marks.tmdb_id "
                "AND show_id IS NOT NULL) LIMIT 1) "
                "WHERE kind = 'episode' AND show_id IS NULL AND EXISTS (SELECT 1 FROM folder_titles "
                "WHERE kind = 'show' AND tmdb_id = deleted_marks.tmdb_id AND show_id IS NOT NULL "
                "UNION SELECT 1 FROM plex_titles WHERE kind = 'show' AND tmdb_id = deleted_marks.tmdb_id "
                "AND show_id IS NOT NULL)"
            )
        return cursor.rowcount

    async def deleted_films(self) -> frozenset[int]:
        """TMDB ids of the films deleted on purpose (the watchlist never fetches them again by itself)."""
        rows = await self._db.fetch_all(
            "SELECT tmdb_id FROM deleted_marks WHERE kind = 'movie' AND ended_at IS NULL"
        )
        return frozenset(row["tmdb_id"] for row in rows)

    async def deleted_ids(self, show_id: int) -> frozenset[int]:
        """Ids of the show's episodes deleted on purpose (not missing, not new: no have cue either)."""
        rows = await self._db.fetch_all(
            f"SELECT e.id FROM episodes AS e WHERE e.show_id = ? AND {_DELETED}", (show_id,)
        )
        return frozenset(row["id"] for row in rows)

    async def deleted_in_season(self, show_id: int, season: int) -> bool:
        """Whether an episode of the season was deleted on purpose (its pack is never asked for by itself)."""
        row = await self._db.fetch_one(
            "SELECT 1 FROM deleted_marks WHERE kind = 'episode' AND ended_at IS NULL AND show_id = ? AND season = ? LIMIT 1",
            (show_id, season),
        )
        return row is not None

    async def deleted_count(self) -> int:
        row = await self._db.fetch_one("SELECT COUNT(*) AS n FROM deleted_marks WHERE ended_at IS NULL")
        return int(row["n"]) if row else 0

    async def forget_ended_marks(self, *, older_than: datetime) -> int:
        """Ended marks older than this are dropped for good (no group in Deleted can hold their title any more)."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM deleted_marks WHERE ended_at IS NOT NULL AND ended_at < ?", (_utc(older_than),)
            )
        return cursor.rowcount

    async def plex_ids(self, show_id: int) -> frozenset[int]:
        """Ids of the show's episodes that are in Plex (Plex only: the folders' are
        `folder_ids`)."""
        rows = await self._db.fetch_all(
            f"SELECT e.id FROM episodes AS e WHERE e.show_id = ? AND {_IN_PLEX}", (show_id,)
        )
        return frozenset(row["id"] for row in rows)

    async def gone_ids(self, show_id: int) -> frozenset[int]:
        """Ids of the show's episodes that left the folders less than GONE_GRACE_DAYS ago and are
        in none of them now (in `folder_ids` for that grace, but there is no file to play)."""
        rows = await self._db.fetch_all(
            "SELECT e.id FROM episodes AS e WHERE e.show_id = ? AND EXISTS ("
            "SELECT 1 FROM folder_gone AS g WHERE g.kind = 'episode' AND g.show_id = e.show_id "
            f"AND g.season = e.season AND g.episode = e.number AND {_GONE_RECENTLY}) "
            "AND NOT EXISTS (SELECT 1 FROM folder_episodes AS f WHERE f.show_id = e.show_id "
            "AND f.season = e.season AND f.episode = e.number)",
            (show_id,),
        )
        return frozenset(row["id"] for row in rows)

    async def folder_ids(self, show_id: int) -> frozenset[int]:
        """Ids of the show's episodes had from the folders: in them, or left them less than
        GONE_GRACE_DAYS ago (whether Plex has them too or not). With `plex_ids`, what is had."""
        rows = await self._db.fetch_all(
            f"SELECT e.id FROM episodes AS e WHERE e.show_id = ? AND {_IN_FOLDERS}", (show_id,)
        )
        return frozenset(row["id"] for row in rows)

    async def plex_films(self) -> PlexFilms:
        """The films had, by TMDB id and IMDb id: in Plex or in the folders, or left the
        folders less than GONE_GRACE_DAYS ago (both sources together, despite the name). Its
        `folder_tmdb` / `folder_imdb`: those had from the folders that Plex has by neither id
        (filled whatever the settings; LibraryService keeps them only beside Plex)."""
        rows = await self._db.fetch_all(
            f"""
            SELECT 1 AS plex, tmdb_id, imdb_id FROM plex_movies
            UNION
            SELECT 0, tmdb_id, imdb_id FROM folder_movies
            UNION
            SELECT 0, g.tmdb_id, g.imdb_id FROM folder_gone AS g
            WHERE g.kind = 'movie' AND {_GONE_RECENTLY}
            """
        )
        plex = [row for row in rows if row["plex"]]
        plex_tmdb = frozenset(row["tmdb_id"] for row in plex if row["tmdb_id"] is not None)
        plex_imdb = frozenset(row["imdb_id"] for row in plex if row["imdb_id"] is not None)
        folders_only = [
            row
            for row in rows
            if not row["plex"]
            and row["tmdb_id"] not in plex_tmdb
            and row["imdb_id"] not in plex_imdb
        ]
        return PlexFilms(
            tmdb=frozenset(row["tmdb_id"] for row in rows if row["tmdb_id"] is not None),
            imdb=frozenset(row["imdb_id"] for row in rows if row["imdb_id"] is not None),
            folder_tmdb=frozenset(
                row["tmdb_id"] for row in folders_only if row["tmdb_id"] is not None
            ),
            folder_imdb=frozenset(
                row["imdb_id"] for row in folders_only if row["imdb_id"] is not None
            ),
        )

    async def plex_shows(self) -> PlexShows:
        """The shows with an episode had, by TheTVDB id and IMDb id: in Plex or in the
        folders, or one that left the folders less than GONE_GRACE_DAYS ago (both sources
        together, despite the name). Its `folder_tvdb` / `folder_imdb`: those with no episode
        in Plex (filled whatever the settings; LibraryService keeps them only beside Plex)."""
        rows = await self._db.fetch_all(
            f"""
            SELECT DISTINCT s.tvdb_id, s.imdb_id,
                   s.id NOT IN (SELECT show_id FROM plex_episodes) AS folders_only
            FROM shows AS s
            WHERE s.id IN (
                SELECT show_id FROM plex_episodes
                UNION
                SELECT show_id FROM folder_episodes
                UNION
                SELECT g.show_id FROM folder_gone AS g
                WHERE g.kind = 'episode' AND {_GONE_RECENTLY}
            )
            """
        )
        folders_only = [row for row in rows if row["folders_only"]]
        return PlexShows(
            tvdb=frozenset(row["tvdb_id"] for row in rows if row["tvdb_id"] is not None),
            imdb=frozenset(row["imdb_id"] for row in rows if row["imdb_id"] is not None),
            folder_tvdb=frozenset(
                row["tvdb_id"] for row in folders_only if row["tvdb_id"] is not None
            ),
            folder_imdb=frozenset(
                row["imdb_id"] for row in folders_only if row["imdb_id"] is not None
            ),
        )

    async def calendar(self, start: date, end: date, *, profile_id: int) -> list[CalendarEntry]:
        """The episodes of the shows a person follows airing between `start` and `end`
        (inclusive), in airing order."""
        rows = await self._db.fetch_all(
            _CALENDAR_SQL,
            {"profile": profile_id, "start": start.isoformat(), "end": end.isoformat()},
        )
        return [_calendar_entry(row, is_tracked=True) for row in rows]

    async def gaps(self, *, profile_id: int, now: datetime, today: date) -> list[CalendarEntry]:
        """The aired episodes (by `now`; without an airstamp by `today`) of the shows a person
        follows that aren't had (in Plex or the folders), in the seasons from the first to the
        last one Plex or the folders have some of; by show name, season and number.
        `is_downloaded`: grabbed already."""
        rows = await self._db.fetch_all(
            _GAPS_SQL, {"profile": profile_id, "now": _utc(now), "today": today.isoformat()}
        )
        return [_calendar_entry(row, is_tracked=True) for row in rows]

    async def had_counts(self) -> dict[int, tuple[int, int]]:
        """Per TVMaze show id, the (seasons, episodes) Plex and the folders have together."""
        rows = await self._db.fetch_all(_HAD_COUNTS_SQL)
        return {int(row[0]): (int(row[1]), int(row[2])) for row in rows}

    async def coming_up(
        self, after: date, *, profile_id: int, limit: int
    ) -> list[CalendarEntry]:
        """The next numbered episode after `after` of each show a person follows, soonest first,
        at most `limit` (the rolling week's "Coming up" row)."""
        rows = await self._db.fetch_all(
            f"""
            SELECT {_SHOW_FIELDS}, {_EPISODE_FIELDS}, 0 AS is_downloaded
            FROM (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY show_id ORDER BY air_date, season, number
                ) AS place
                FROM episodes
                WHERE air_date > :after AND number IS NOT NULL
                  AND show_id IN (SELECT show_id FROM tracked_shows WHERE profile_id = :profile)
            ) AS e
            JOIN shows AS s ON s.id = e.show_id
            WHERE e.place = 1
            ORDER BY e.air_date, e.airstamp, s.name COLLATE NOCASE
            LIMIT :limit
            """,
            {"after": after.isoformat(), "profile": profile_id, "limit": limit},
        )
        return [_calendar_entry(row, is_tracked=True) for row in rows]

    async def suggestions(
        self,
        start: date,
        end: date,
        *,
        profile_id: int,
        per_day: int,
        language: str = "English",
        types: Sequence[str] = ("Scripted", "Animation"),
        fallback_types: Sequence[str] = (
            "Reality",
            "Variety",
            "Documentary",
            "Panel Show",
            "Game Show",
        ),
        min_weight: int = 40,
    ) -> list[CalendarEntry]:
        """The most popular shows the person doesn't follow airing each day, from the cached
        TVMaze schedule, best first. A day's shows of `types` come first, its shows of
        `fallback_types` after them: those fill the days with few of the first kind, such as
        Saturdays, when the US networks air hardly any new scripted episodes. (News, talk shows,
        sports and award shows are never suggested.)"""
        rows = await self._db.fetch_all(
            _SUGGESTIONS_SQL,
            {
                "profile": profile_id,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "language": language,
                "types": json.dumps(list(types)),
                "fallback_types": json.dumps(list(fallback_types)),
                "min_weight": min_weight,
                "per_day": per_day,
            },
        )
        return [_calendar_entry(row, is_tracked=False) for row in rows]

    async def schedule_fetches(self, start: date, end: date) -> dict[date, datetime]:
        """When each day in the range was last pulled from TVMaze's schedule."""
        rows = await self._db.fetch_all(
            "SELECT air_date, fetched_at FROM schedule_fetches WHERE air_date BETWEEN ? AND ?",
            (start.isoformat(), end.isoformat()),
        )
        return {
            date.fromisoformat(row["air_date"]): datetime.fromisoformat(row["fetched_at"])
            for row in rows
        }

    async def stats(self, *, profile_id: int) -> LibraryStats:
        """How many shows a person follows, their episodes, and the latest sync (anyone's: the
        sync covers everyone's shows)."""
        row = await self._db.fetch_one(
            """
            SELECT (SELECT COUNT(*) FROM tracked_shows WHERE profile_id = :profile)
                       AS tracked_shows,
                   (SELECT COUNT(*) FROM episodes AS e
                      JOIN tracked_shows AS t ON t.show_id = e.show_id
                      WHERE t.profile_id = :profile) AS episodes,
                   (SELECT MAX(synced_at) FROM tracked_shows) AS last_synced
            """,
            {"profile": profile_id},
        )
        assert row is not None  # an aggregate-only SELECT always yields one row
        return LibraryStats.model_validate(dict(row))


class HistoryRepository:
    """Grabbed releases, used to flag what was already downloaded."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def add(self, record: DownloadRecord) -> bool:
        """Record a grab. Returns True when it got a row of its own, False when this exact
        torrent (info hash) was grabbed before: a new grab of it, so that row becomes this
        grab (same id; this grab's date, target, title, source, size and where it went; a
        season's pack keeps the whole season as its target when it's grabbed again for one
        of that season's episodes) and
        the old grab's Downloads page marks go (taken off the page, had by the torrent
        program): the page lists it again and waits for its program like any fresh grab.

        A film's grab keeps it on every person's watchlist (it stays until they remove it), but
        in the same transaction and however it was grabbed its "Download when it's out" switch
        goes off on every list, its automatic tries and give-up forgotten (`_GRABBED_FILM_SQL`):
        the automatic downloads never fetch it again.
        """
        values = record.model_dump(mode="json", exclude={"id"})
        columns = [column for column in HISTORY_COLUMNS if column != "id"]
        async with self._db.transaction() as conn:
            row = None
            if record.info_hash is not None:
                cursor = await conn.execute(
                    "SELECT id, media_type, media_id, season, episode FROM download_history "
                    "WHERE info_hash = ?",
                    (record.info_hash,),
                )
                row = await cursor.fetchone()
            if (
                row is not None
                and row["episode"] is None
                and (row["media_type"], row["media_id"], row["season"])
                == (record.media_type.value, record.media_id, record.season)
            ):
                # Ruling SF-1: the season's pack grabbed again (for one of its episodes) stays
                # the season, so the rest of it never counts as not fetched.
                values["episode"] = None
            if row is None:
                await conn.execute(
                    f"INSERT INTO download_history ({', '.join(columns)}) "
                    f"VALUES ({', '.join(':' + column for column in columns)})",
                    values,
                )
            else:
                history_id = int(row[0])
                await conn.execute(
                    f"UPDATE download_history "
                    f"SET {', '.join(f'{column} = :{column}' for column in columns)} "
                    "WHERE id = :id",
                    {**values, "id": history_id},
                )
                await conn.execute(
                    "DELETE FROM cleared_downloads WHERE history_id = ?", (history_id,)
                )
                await conn.execute("DELETE FROM seen_downloads WHERE history_id = ?", (history_id,))
            if record.media_type is MediaType.MOVIE:
                await conn.execute(
                    f"{_GRABBED_FILM_SQL} WHERE movie_id = ?", (record.media_id,)
                )
            return row is None

    async def has_episode(
        self, show_id: int, season: int, episode: int | None, since: datetime | None = None
    ) -> bool:
        """True if the episode was grabbed, or a pack of its whole season that can hold it: one
        grabbed after it aired. An episode the cache doesn't know gets the pack's benefit of the
        doubt (better than fetching it twice). `episode` None: the season's pack itself.
        `since`: only grabs made at or after that instant count (a grab of the last moments)."""
        row = await self._db.fetch_one(
            f"""
            SELECT EXISTS (
                SELECT 1 FROM download_history AS h
                WHERE h.media_type = :tv AND h.media_id = :show
                  AND (:since IS NULL OR julianday(h.downloaded_at) >= julianday(:since))
                  AND (
                      (h.season = :season AND h.episode IS :episode)
                      OR (
                          h.episode IS NULL
                          AND (
                              h.season = :season
                              OR pack_covers(h.release_title, h.season, :season)
                          )
                          AND (
                              EXISTS (
                                  SELECT 1 FROM episodes AS e
                                  WHERE e.show_id = h.media_id AND e.season = :season
                                    AND e.number = :episode AND {_PACK_HOLDS}
                              )
                              OR NOT EXISTS (
                                  SELECT 1 FROM episodes AS e
                                  WHERE e.show_id = h.media_id AND e.season = :season
                                    AND e.number = :episode
                              )
                          )
                      )
                  )
            )
            """,
            {
                "tv": MediaType.TV,
                "show": show_id,
                "season": season,
                "episode": episode,
                "since": since.astimezone(UTC).isoformat() if since is not None else None,
            },
        )
        return bool(row and row[0])

    async def show_grabs(self, show_id: int) -> frozenset[tuple[int, int | None, datetime]]:
        """(season, episode, when: its latest) of every grab for a TV show; episode None = a
        season pack."""
        rows = await self._db.fetch_all(
            "SELECT season, episode, release_title, downloaded_at FROM download_history "
            "WHERE media_type = ? AND media_id = ?",
            (MediaType.TV, show_id),
        )
        latest: dict[tuple[int, int | None], datetime] = {}
        for row in rows:
            when = datetime.fromisoformat(row["downloaded_at"])
            # A pack named for a range of seasons is a pack of each (app/pack_seasons.py).
            seasons = (
                (row["season"],)
                if row["episode"] is not None
                else pack_seasons.seasons_of(row["release_title"], row["season"])
            )
            for season in seasons:
                key = (season, row["episode"])
                if key not in latest or when > latest[key]:
                    latest[key] = when
        return frozenset((season, number, when) for (season, number), when in latest.items())

    async def movie_grabbed_since(self, movie_id: int, since: datetime) -> bool:
        """Whether the film was grabbed at or after `since` (a grab of the last moments)."""
        row = await self._db.fetch_one(
            "SELECT EXISTS (SELECT 1 FROM download_history WHERE media_type = ? AND media_id = ? "
            "AND julianday(downloaded_at) >= julianday(?))",
            (MediaType.MOVIE, movie_id, since.astimezone(UTC).isoformat()),
        )
        return bool(row and row[0])

    async def has_movie(self, movie_id: int) -> bool:
        row = await self._db.fetch_one(
            "SELECT EXISTS (SELECT 1 FROM download_history WHERE media_type = ? AND media_id = ?)",
            (MediaType.MOVIE, movie_id),
        )
        return bool(row and row[0])

    async def recent(self, limit: int = 50) -> list[DownloadRecord]:
        rows = await self._db.fetch_all(
            "SELECT * FROM download_history ORDER BY downloaded_at DESC LIMIT ?", (limit,)
        )
        return [DownloadRecord.model_validate(dict(row)) for row in rows]

    async def listed(self, limit: int = 50) -> list[DownloadRecord]:
        """The newest grabs not taken off the Downloads page (`clear`), newest first."""
        rows = await self._db.fetch_all(
            "SELECT h.* FROM download_history AS h "
            "WHERE NOT EXISTS (SELECT 1 FROM cleared_downloads AS c WHERE c.history_id = h.id) "
            "ORDER BY h.downloaded_at DESC LIMIT ?",
            (limit,),
        )
        return [DownloadRecord.model_validate(dict(row)) for row in rows]

    async def clear(self, history_ids: Iterable[int], when: datetime) -> int:
        """Take grabs off the Downloads page ("Clear finished", "Remove from list"): they stay
        in the history. Unknown ids are ignored. Returns how many were newly taken off."""
        ids = json.dumps(sorted(set(history_ids)))
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO cleared_downloads (history_id, cleared_at) "
                "SELECT id, ? FROM download_history WHERE id IN (SELECT value FROM json_each(?)) "
                "ON CONFLICT (history_id) DO NOTHING",
                (_utc(when), ids),
            )
            return cursor.rowcount

    async def forget(self, history_id: int) -> bool:
        """Delete one grab from the history (its Downloads page marks go with it: ON DELETE
        CASCADE): a release the magnet guard caught holding a program (app/services/
        program_guard.py) never counts as fetched. Returns whether there was such a grab."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute("DELETE FROM download_history WHERE id = ?", (history_id,))
            return cursor.rowcount > 0

    async def every_grab(self) -> list[DownloadRecord]:
        """The whole history, newest first (the Downloads page matches the torrent program's
        older tasks to it; it reads it again only when `stamp` changes)."""
        rows = await self._db.fetch_all(
            "SELECT * FROM download_history ORDER BY downloaded_at DESC, id DESC"
        )
        return [DownloadRecord.model_validate(dict(row)) for row in rows]

    async def stamp(self) -> tuple[int, int, str]:
        """(how many grabs, the highest id, the newest grab's time): changes whenever a grab is
        added or removed, or a release grabbed before is grabbed again (`add`)."""
        row = await self._db.fetch_one(
            "SELECT COUNT(*), COALESCE(MAX(id), 0), COALESCE(MAX(downloaded_at), '') "
            "FROM download_history"
        )
        return (int(row[0]), int(row[1]), str(row[2])) if row is not None else (0, 0, "")

    async def seen(self, history_ids: Iterable[int]) -> frozenset[int]:
        """Of these grabs, the ones their torrent program has had (`mark_seen`)."""
        ids = json.dumps(sorted(set(history_ids)))
        rows = await self._db.fetch_all(
            "SELECT history_id FROM seen_downloads "
            "WHERE history_id IN (SELECT value FROM json_each(?))",
            (ids,),
        )
        return frozenset(row["history_id"] for row in rows)

    async def mark_seen(self, history_ids: Iterable[int], when: datetime) -> int:
        """Note that the torrent program has these grabs (the Downloads page). Unknown ids are
        ignored. Returns how many were newly marked."""
        ids = json.dumps(sorted(set(history_ids)))
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "INSERT INTO seen_downloads (history_id, seen_at) "
                "SELECT id, ? FROM download_history WHERE id IN (SELECT value FROM json_each(?)) "
                "ON CONFLICT (history_id) DO NOTHING",
                (_utc(when), ids),
            )
            return cursor.rowcount

    async def latest_tv_grabs(self, since: datetime) -> list[DownloadRecord]:
        """Per TV show, its latest grab at or after `since` (episodes and season packs)."""
        rows = await self._db.fetch_all(
            """
            SELECT * FROM (
                SELECT *, ROW_NUMBER() OVER (
                    PARTITION BY media_id ORDER BY julianday(downloaded_at) DESC, id DESC
                ) AS nth
                FROM download_history
                WHERE media_type = 'tv' AND julianday(downloaded_at) >= julianday(?)
            )
            WHERE nth = 1
            """,
            (_utc(since),),
        )
        return [
            DownloadRecord.model_validate({k: row[k] for k in row.keys() if k != "nth"})
            for row in rows
        ]


# Whether a watchlist row's film is in the download history (`WatchlistEntry.downloaded`).
_FILM_DOWNLOADED = """
    EXISTS (
        SELECT 1 FROM download_history AS h
        WHERE h.media_type = 'movie' AND h.media_id = watchlist.movie_id
    )
"""

# When a watchlist row's film was last grabbed (NULL: never; `WatchlistEntry.downloaded_at`).
_FILM_DOWNLOADED_AT = """
    (
        SELECT h.downloaded_at FROM download_history AS h
        WHERE h.media_type = 'movie' AND h.media_id = watchlist.movie_id
        ORDER BY julianday(h.downloaded_at) DESC LIMIT 1
    )
"""

_WATCHLIST_SQL = f"""
    SELECT movie_id, movie, added_at, auto_download, imdb_id, digital_release,
           theatrical_release, details_at, tries, first_try, last_try, gave_up,
           {_FILM_DOWNLOADED} AS downloaded, {_FILM_DOWNLOADED_AT} AS downloaded_at
    FROM watchlist
    WHERE profile_id = :profile
"""

# Every film anyone has on their list, once (the automatic downloads): its switch is on while
# anyone's is. The release dates and the tries are the film's (kept the same in every row).
def _films_sql(where: str = "") -> str:
    return f"""
    SELECT movie_id, movie, MIN(added_at) AS added_at, MAX(auto_download) AS auto_download,
           imdb_id, digital_release, theatrical_release, MAX(details_at) AS details_at,
           MAX(tries) AS tries, MIN(first_try) AS first_try, MAX(last_try) AS last_try,
           MAX(gave_up) AS gave_up, {_FILM_DOWNLOADED} AS downloaded,
           {_FILM_DOWNLOADED_AT} AS downloaded_at
    FROM watchlist
    {where}
    GROUP BY movie_id
    ORDER BY movie_id
"""


_FILMS_SQL = _films_sql()
_FILM_SQL = _films_sql("WHERE movie_id = :id")

# A film onto a person's list (:profile). When someone else has it already, the film's own
# columns (release dates, the automatic tries, given up) come from their row: they are the
# film's, not a person's; a film given up starts with its switch off, as given-up films have
# it, and so does a film downloaded already (it would only be fetched again). (The WHERE keeps
# SQLite from reading ON CONFLICT as the join's ON.)
_ADD_FILM_SQL = """
    INSERT INTO watchlist (profile_id, movie_id, title, movie, added_at, auto_download, imdb_id,
                           digital_release, theatrical_release, details_at, tries, first_try,
                           last_try, gave_up)
    SELECT :profile, :id, :title, :movie, :when,
           CASE
               WHEN COALESCE(o.gave_up, 0) THEN 0
               WHEN EXISTS (
                   SELECT 1 FROM download_history AS h
                   WHERE h.media_type = 'movie' AND h.media_id = :id
               ) THEN 0
               ELSE :auto
           END,
           COALESCE(o.imdb_id, :imdb_id), o.digital_release, o.theatrical_release, o.details_at,
           COALESCE(o.tries, 0), o.first_try, o.last_try, COALESCE(o.gave_up, 0)
    FROM (SELECT 1) AS one
    LEFT JOIN (
        SELECT * FROM watchlist WHERE movie_id = :id
        ORDER BY details_at IS NULL, julianday(details_at) DESC LIMIT 1
    ) AS o ON 1
    WHERE 1
    ON CONFLICT (profile_id, movie_id) DO NOTHING
"""


# A film's automatic tries and its give-up forgotten (on every list that has it): it starts
# afresh (a switch turned on again, "Try again").
_FORGET_TRIES_SQL = (
    "UPDATE watchlist SET tries = 0, first_try = NULL, last_try = NULL, gave_up = 0 "
    "WHERE movie_id = ?"
)

# A film was downloaded (HistoryRepository.add, a backup's grabs): it stays on every list, its
# switch off and its automatic search over (tries and give-up forgotten). Add the WHERE.
_GRABBED_FILM_SQL = (
    "UPDATE watchlist SET auto_download = 0, tries = 0, first_try = NULL, last_try = NULL, "
    "gave_up = 0"
)


def _watchlist_entry(row: sqlite3.Row) -> WatchlistEntry:
    return WatchlistEntry(
        movie=Movie.model_validate_json(row["movie"]),
        added_at=row["added_at"],
        auto_download=bool(row["auto_download"]),
        imdb_id=row["imdb_id"],
        digital_release=row["digital_release"],
        theatrical_release=row["theatrical_release"],
        details_at=row["details_at"],
        tries=row["tries"],
        first_try=row["first_try"],
        last_try=row["last_try"],
        gave_up=bool(row["gave_up"]),
        downloaded="downloaded" in row.keys() and bool(row["downloaded"]),
        downloaded_at=row["downloaded_at"] if "downloaded_at" in row.keys() else None,
    )


def _iso_date(day: date | None) -> str | None:
    return day.isoformat() if day is not None else None


def _readable(rows: Iterable[sqlite3.Row]) -> list[WatchlistEntry]:
    """The rows as entries; a row whose stored film no longer reads as a `Movie` is skipped
    (and logged) rather than hiding the whole list."""
    entries: list[WatchlistEntry] = []
    for row in rows:
        try:
            entries.append(_watchlist_entry(row))
        except ValidationError:
            log.warning("Skipping watchlist film %d: its stored data no longer reads", row[0])
    return entries


class WatchlistRepository:
    """The film watchlists, a person's each (every method that takes `profile_id`): films by
    TMDB id, with their release dates and automatic tries. Those two are the film's: they are
    written to every row of the film (whoever's list it is on) and come along when another
    person adds it, so a film is searched for (and given up) once, not once per person."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def entries(self, *, profile_id: int) -> list[WatchlistEntry]:
        """Every film on a person's list, newest first (see `_readable`)."""
        rows = await self._db.fetch_all(
            f"{_WATCHLIST_SQL} ORDER BY julianday(added_at) DESC, movie_id DESC",
            {"profile": profile_id},
        )
        return _readable(rows)

    async def entry(self, movie_id: int, *, profile_id: int) -> WatchlistEntry | None:
        row = await self._db.fetch_one(
            f"{_WATCHLIST_SQL} AND movie_id = :id", {"profile": profile_id, "id": movie_id}
        )
        return _watchlist_entry(row) if row else None

    async def owners(self) -> dict[int, tuple[int, ...]]:
        """Whose lists each film is on."""
        rows = await self._db.fetch_all(
            "SELECT movie_id, profile_id FROM watchlist ORDER BY movie_id, profile_id"
        )
        people: dict[int, list[int]] = {}
        for row in rows:
            people.setdefault(row["movie_id"], []).append(row["profile_id"])
        return {movie: tuple(ids) for movie, ids in people.items()}

    async def films(self) -> list[WatchlistEntry]:
        """Every film on anyone's list, once (see _FILMS_SQL)."""
        return _readable(await self._db.fetch_all(_FILMS_SQL))

    async def film(self, movie_id: int) -> WatchlistEntry | None:
        """One film as `films` has it; None when it is on nobody's list."""
        row = await self._db.fetch_one(_FILM_SQL, {"id": movie_id})
        return _watchlist_entry(row) if row else None

    async def add(
        self, movie: Movie, *, profile_id: int, auto_download: bool, when: datetime
    ) -> bool:
        """Put a film on a person's list. A film already on it keeps its row (and switch);
        returns whether it was added. See _ADD_FILM_SQL."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                _ADD_FILM_SQL,
                {
                    "profile": profile_id,
                    "id": movie.id,
                    "title": movie.title,
                    "movie": movie.model_dump_json(),
                    "when": _utc(when),
                    "auto": auto_download,
                    "imdb_id": movie.imdb_id,
                },
            )
            return cursor.rowcount > 0

    async def remove(self, movie_id: int, *, profile_id: int) -> bool:
        """Take a film off a person's list; returns whether it was on it."""
        async with self._db.transaction() as conn:
            cursor = await conn.execute(
                "DELETE FROM watchlist WHERE profile_id = ? AND movie_id = ?",
                (profile_id, movie_id),
            )
            return cursor.rowcount > 0

    async def set_auto_download(self, movie_id: int, on: bool, *, profile_id: int) -> None:
        """Switch a person's "Download when it's out" on or off. Switching it on starts
        afresh: the film's tries and a given-up mark are forgotten (on every list)."""
        async with self._db.transaction() as conn:
            if on:
                cursor = await conn.execute(
                    "UPDATE watchlist SET auto_download = 1 "
                    "WHERE profile_id = ? AND movie_id = ? AND auto_download = 0",
                    (profile_id, movie_id),
                )
                if cursor.rowcount > 0:
                    await conn.execute(_FORGET_TRIES_SQL, (movie_id,))
            else:
                await conn.execute(
                    "UPDATE watchlist SET auto_download = 0 WHERE profile_id = ? AND movie_id = ?",
                    (profile_id, movie_id),
                )

    async def try_again(self, movie_id: int) -> None:
        """The Downloads page's "Try again" on a film given up: its switch on again on every
        list that has it (giving up turned them all off) and its tries forgotten, as switching
        it on does; the next automatic run includes it. A film downloaded meanwhile keeps its
        switch off (it would only be fetched again)."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE watchlist SET auto_download = 1 "
                f"WHERE movie_id = ? AND NOT {_FILM_DOWNLOADED}",
                (movie_id,),
            )
            await conn.execute(_FORGET_TRIES_SQL, (movie_id,))

    async def switch_off(self, movie_id: int) -> None:
        """Switch "Download when it's out" off on every list that has the film (the automatic
        downloads found it downloaded already)."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE watchlist SET auto_download = 0 WHERE movie_id = ?", (movie_id,)
            )

    async def set_release_dates(
        self,
        movie_id: int,
        *,
        imdb_id: str | None,
        digital: date | None,
        theatrical: date | None,
        when: datetime,
    ) -> None:
        """Store what TMDB's details say about a film (on every list that has it); an IMDb id
        already known is kept when the details name none."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE watchlist SET imdb_id = COALESCE(?, imdb_id), digital_release = ?, "
                "theatrical_release = ?, details_at = ? WHERE movie_id = ?",
                (imdb_id, _iso_date(digital), _iso_date(theatrical), _utc(when), movie_id),
            )

    async def record_try(self, movie_id: int, when: datetime, *, give_up: bool) -> None:
        """Count one more automatic try at a film (on every list that has it); with `give_up`
        the automatic downloads stop looking and every switch of it goes off. Ignored for a
        film that is on nobody's list, and for one downloaded meanwhile (its search is over)."""
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE watchlist SET tries = tries + 1, first_try = COALESCE(first_try, :when), "
                "last_try = :when, gave_up = :give_up, "
                "auto_download = CASE WHEN :give_up THEN 0 ELSE auto_download END "
                f"WHERE movie_id = :id AND NOT {_FILM_DOWNLOADED}",
                {"id": movie_id, "when": _utc(when), "give_up": give_up},
            )


# plex_titles' columns and the PlexTitle fields they hold, in the same order.
_TITLE_COLUMNS = (
    "kind", "rating_key", "title", "year", "thumb", "added_at", "seasons", "episodes",
    "resolution", "show_id", "tvdb_id", "imdb_id", "tmdb_id",
)
_TITLE_FIELDS = (
    "kind", "key", "title", "year", "thumb", "added_at", "seasons", "episodes",
    "resolution", "show_id", "tvdb_id", "imdb_id", "tmdb_id",
)


def _title_row(title: PlexTitle) -> tuple[Any, ...]:
    values = title.model_dump()
    values["added_at"] = _utc(title.added_at) if title.added_at is not None else None
    return tuple(values[field] for field in _TITLE_FIELDS)


def _plex_library(item: Any) -> PlexLibrary | None:
    """A library as plex_state.libraries keeps it; None for one that doesn't read."""
    try:
        return PlexLibrary.model_validate(item)
    except ValidationError:
        return None


async def _replace_contents(
    conn: aiosqlite.Connection, shelf: str, scan: PlexScan
) -> None:
    """Make `scan`'s episodes (of shows still in the cache), films and titles what `shelf`'s
    tables ("plex" or "folder") hold; inside the caller's transaction."""
    await conn.execute(f"DELETE FROM {shelf}_episodes")
    await conn.execute(f"DELETE FROM {shelf}_movies")
    await conn.executemany(
        f"INSERT INTO {shelf}_episodes (show_id, season, episode) "
        "SELECT id, ?, ? FROM shows WHERE id = ? "
        "ON CONFLICT (show_id, season, episode) DO NOTHING",
        [(season, episode, show_id) for show_id, season, episode in sorted(scan.episodes)],
    )
    await conn.executemany(
        f"INSERT INTO {shelf}_movies (tmdb_id, imdb_id) VALUES (?, ?)",
        sorted(scan.films, key=lambda film: (film[0] or 0, film[1] or "")),
    )
    await conn.execute(f"DELETE FROM {shelf}_titles")
    await conn.executemany(
        f"INSERT INTO {shelf}_titles ({', '.join(_TITLE_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in _TITLE_COLUMNS)}) "
        "ON CONFLICT (kind, rating_key) DO NOTHING",
        [_title_row(title) for title in scan.titles],
    )


async def _contents(
    db: Database, shelf: str
) -> tuple[frozenset[tuple[int, int, int]], frozenset[tuple[int | None, str | None]]]:
    episodes = await db.fetch_all(f"SELECT show_id, season, episode FROM {shelf}_episodes")
    films = await db.fetch_all(f"SELECT tmdb_id, imdb_id FROM {shelf}_movies")
    return (
        frozenset((row["show_id"], row["season"], row["episode"]) for row in episodes),
        frozenset((row["tmdb_id"], row["imdb_id"]) for row in films),
    )


async def _titles(db: Database, shelf: str) -> list[PlexTitle]:
    rows = await db.fetch_all(
        f"SELECT {', '.join(_TITLE_COLUMNS)} FROM {shelf}_titles ORDER BY title COLLATE NOCASE"
    )
    found = []
    for row in rows:
        values = dict(zip(_TITLE_FIELDS, tuple(row), strict=True))
        try:
            found.append(PlexTitle.model_validate(values))
        except ValidationError:
            continue  # a row a newer version wrote differently
    return found


async def _titles_by_key(
    db: Database, shelf: str, keys: Iterable[tuple[str, str]]
) -> dict[tuple[str, str], PlexTitle]:
    wanted = set(keys)
    if not wanted:
        return {}
    rating_keys = sorted({key for _kind, key in wanted})
    rows = await db.fetch_all(
        f"SELECT {', '.join(_TITLE_COLUMNS)} FROM {shelf}_titles "
        f"WHERE rating_key IN ({', '.join('?' for _ in rating_keys)})",
        tuple(rating_keys),
    )
    found: dict[tuple[str, str], PlexTitle] = {}
    for row in rows:
        values = dict(zip(_TITLE_FIELDS, tuple(row), strict=True))
        if (values["kind"], values["key"]) not in wanted:
            continue
        try:
            title = PlexTitle.model_validate(values)
        except ValidationError:
            continue  # a row a newer version wrote differently
        found[(title.kind, title.key)] = title
    return found


class PlexRepository:
    """What is in the user's Plex libraries (app/services/plex.py): the episodes of the shows
    AirGrabber knows, the films, and the last check's state. Shared by everyone. Plex's rows
    only: the folders' are FolderRepository's, and neither touches the other's."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def known_shows(self) -> list[tuple[int, int | None, str | None]]:
        """Every show in the cache with a TheTVDB or IMDb id: (show id, tvdb id, imdb id)."""
        rows = await self._db.fetch_all(
            "SELECT id, tvdb_id, imdb_id FROM shows "
            "WHERE tvdb_id IS NOT NULL OR imdb_id IS NOT NULL ORDER BY id"
        )
        return [(row["id"], row["tvdb_id"], row["imdb_id"]) for row in rows]

    async def contents(
        self,
    ) -> tuple[frozenset[tuple[int, int, int]], frozenset[tuple[int | None, str | None]]]:
        """What is stored: the episodes (show id, season, episode) and the films (TMDB id,
        IMDb id)."""
        return await _contents(self._db, "plex")

    async def replace(self, scan: PlexScan, when: datetime) -> None:
        """Make `scan` what is stored, in one transaction: its episodes (of shows still in the
        cache), its films, its titles and the state row. The folders' tables stay."""
        libraries = json.dumps([library.model_dump(mode="json") for library in scan.libraries])
        async with self._db.transaction() as conn:
            await _replace_contents(conn, "plex", scan)
            await conn.execute(
                "INSERT INTO plex_state "
                "(id, checked_at, shows, unmatched_shows, unmatched_films, libraries) "
                "VALUES (1, :when, :shows, :unmatched_shows, :unmatched_films, :libraries) "
                "ON CONFLICT (id) DO UPDATE SET checked_at = excluded.checked_at, "
                "shows = excluded.shows, unmatched_shows = excluded.unmatched_shows, "
                "unmatched_films = excluded.unmatched_films, libraries = excluded.libraries",
                {
                    "when": _utc(when),
                    "shows": scan.shows,
                    "unmatched_shows": scan.unmatched_shows,
                    "unmatched_films": scan.unmatched_films,
                    "libraries": libraries,
                },
            )

    async def titles(self) -> list[PlexTitle]:
        """The Library page's shows and films, as the last check read them, by title."""
        return await _titles(self._db, "plex")

    async def titles_by_key(
        self, keys: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], PlexTitle]:
        """The stored shows and films among `keys` ((kind, Plex key): Continue watching's few),
        by those keys; the others (and rows that don't read) left out."""
        return await _titles_by_key(self._db, "plex", keys)

    async def clear(self) -> None:
        """Forget everything of Plex's (Disconnect); the folders' rows stay."""
        async with self._db.transaction() as conn:
            await conn.execute("DELETE FROM plex_titles")
            await conn.execute("DELETE FROM plex_episodes")
            await conn.execute("DELETE FROM plex_movies")
            await conn.execute("DELETE FROM plex_state")

    async def counts(self) -> PlexCounts:
        """The Settings box's counts: the stored episodes of the shows anyone follows and how
        many of those shows have any, the films, and the last check."""
        row = await self._db.fetch_one(
            """
            SELECT (SELECT COUNT(*) FROM plex_episodes
                      WHERE show_id IN (SELECT show_id FROM tracked_shows)) AS episodes,
                   (SELECT COUNT(DISTINCT show_id) FROM plex_episodes
                      WHERE show_id IN (SELECT show_id FROM tracked_shows)) AS shows,
                   (SELECT COUNT(*) FROM plex_movies) AS films,
                   (SELECT unmatched_shows FROM plex_state WHERE id = 1) AS unmatched_shows,
                   (SELECT checked_at FROM plex_state WHERE id = 1) AS checked_at
            """
        )
        assert row is not None  # an aggregate-only SELECT always yields one row
        return PlexCounts(
            episodes=row["episodes"],
            shows=row["shows"],
            films=row["films"],
            unmatched_shows=row["unmatched_shows"] or 0,
            checked_at=row["checked_at"],
        )

    async def libraries(self) -> tuple[PlexLibrary, ...]:
        """The show and film libraries the last check saw."""
        row = await self._db.fetch_one("SELECT libraries FROM plex_state WHERE id = 1")
        if row is None:
            return ()
        try:
            items = json.loads(row["libraries"])
        except ValueError:
            return ()
        if not isinstance(items, list):
            return ()
        found = (_plex_library(item) for item in items)
        return tuple(library for library in found if library is not None)


_LIBRARY_FILE_COLUMNS = tuple(LibraryFile.model_fields)


def _folder_prefixes(folder: str) -> tuple[str, str]:
    """What the paths of the files below `folder` start with: the folder without its trailing
    separators, then a backslash or a slash ("M:\\" → "M:\\", "M:/")."""
    base = folder.rstrip("\\/")
    return base + "\\", base + "/"


class LibraryFileRepository:
    """The folder library's files (app/services/folder_library/): what the last check found per
    video file, by path. Each folder's rows are replaced on their own (a folder that couldn't be
    reached keeps its rows). Shared by everyone."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def all(self) -> dict[str, LibraryFile]:
        """Every stored file, by path; a row that doesn't read (a newer version's) left out."""
        rows = await self._db.fetch_all(
            f"SELECT {', '.join(_LIBRARY_FILE_COLUMNS)} FROM library_files"
        )
        found: dict[str, LibraryFile] = {}
        for row in rows:
            try:
                file = LibraryFile.model_validate(dict(zip(_LIBRARY_FILE_COLUMNS, tuple(row))))
            except ValidationError:
                continue
            found[file.path] = file
        return found

    async def of_title(self, kind: FileKind, tmdb_id: int) -> list[LibraryFile]:
        """A film's (`kind` "movie") or a show's ("episode") recognised files, by path; a row
        that doesn't read left out."""
        rows = await self._db.fetch_all(
            f"SELECT {', '.join(_LIBRARY_FILE_COLUMNS)} FROM library_files "
            "WHERE kind = ? AND tmdb_id = ? AND recognised = 1 ORDER BY path",
            (kind, tmdb_id),
        )
        found: list[LibraryFile] = []
        for row in rows:
            try:
                found.append(
                    LibraryFile.model_validate(dict(zip(_LIBRARY_FILE_COLUMNS, tuple(row))))
                )
            except ValidationError:
                continue
        return found

    async def replace_folder(self, folder: str, rows: Iterable[LibraryFile]) -> None:
        """Make `rows` what is stored for the files below `folder`, in one transaction; the
        other folders' rows stay."""
        prefixes = _folder_prefixes(folder)
        values = [
            tuple(row.model_dump()[column] for column in _LIBRARY_FILE_COLUMNS) for row in rows
        ]
        async with self._db.transaction() as conn:
            await conn.execute(
                "DELETE FROM library_files WHERE substr(path, 1, ?) IN (?, ?)",
                (len(prefixes[0]), *prefixes),
            )
            await conn.executemany(
                f"INSERT INTO library_files ({', '.join(_LIBRARY_FILE_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in _LIBRARY_FILE_COLUMNS)}) "
                "ON CONFLICT (path) DO UPDATE SET "
                + ", ".join(f"{c} = excluded.{c}" for c in _LIBRARY_FILE_COLUMNS[1:]),
                values,
            )

    async def remove(self, paths: Iterable[str]) -> None:
        """Forget these files (exactly these paths): what lies below no folder set any more, or
        was stored under a folder's other spelling."""
        async with self._db.transaction() as conn:
            await conn.executemany(
                "DELETE FROM library_files WHERE path = ?", [(path,) for path in paths]
            )

    async def clear(self) -> None:
        """Forget every file (the folder library switched off, or no folder left)."""
        async with self._db.transaction() as conn:
            await conn.execute("DELETE FROM library_files")


class FolderRepository:
    """The folder library's shelf (app/services/folder_library/): its titles, the episodes of
    the shows AirGrabber knows, the films and the last check's state, in tables of their own
    beside Plex's (`folder_*`; the same method names as PlexRepository where they mean the
    same). What leaves the folders is kept in `folder_gone` for GONE_GRACE_DAYS, so it still
    counts as had (_IN_LIBRARY) while Plex catches up. Shared by everyone."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def contents(
        self,
    ) -> tuple[frozenset[tuple[int, int, int]], frozenset[tuple[int | None, str | None]]]:
        """What is stored: the episodes (show id, season, episode) and the films (TMDB id,
        IMDb id); not what left (`folder_gone`)."""
        return await _contents(self._db, "folder")

    async def replace(self, scan: PlexScan, when: datetime) -> None:
        """Make `scan` what is stored, in one transaction: its episodes (of shows still in the
        cache), its films, its titles and the state row. The episodes and films that leave are
        written to `folder_gone` as left at `when` (one that left before keeps its time); what
        is back (a film by either id) leaves it, and rows that left more than GONE_GRACE_DAYS
        before `when` are dropped. Plex's tables stay."""
        stamp = _utc(when)
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO folder_gone (kind, show_id, season, episode, left_at) "
                "SELECT 'episode', f.show_id, f.season, f.episode, ? FROM folder_episodes AS f "
                "WHERE NOT EXISTS (SELECT 1 FROM folder_gone AS g WHERE g.kind = 'episode' "
                "AND g.show_id = f.show_id AND g.season = f.season AND g.episode = f.episode)",
                (stamp,),
            )
            await conn.execute(
                "INSERT INTO folder_gone (kind, tmdb_id, imdb_id, left_at) "
                "SELECT 'movie', f.tmdb_id, f.imdb_id, ? FROM folder_movies AS f "
                "WHERE NOT EXISTS (SELECT 1 FROM folder_gone AS g WHERE g.kind = 'movie' "
                "AND g.tmdb_id IS f.tmdb_id AND g.imdb_id IS f.imdb_id)",
                (stamp,),
            )
            await _replace_contents(conn, "folder", scan)
            # What is (still or again) in the folders hasn't left.
            await conn.execute(
                "DELETE FROM folder_gone WHERE kind = 'episode' AND EXISTS ("
                "SELECT 1 FROM folder_episodes AS f WHERE f.show_id = folder_gone.show_id "
                "AND f.season = folder_gone.season AND f.episode = folder_gone.episode)"
            )
            await conn.execute(
                "DELETE FROM folder_gone WHERE kind = 'movie' AND EXISTS ("
                "SELECT 1 FROM folder_movies AS f "
                "WHERE f.tmdb_id = folder_gone.tmdb_id OR f.imdb_id = folder_gone.imdb_id)"
            )
            await conn.execute(
                "DELETE FROM folder_gone WHERE julianday(left_at) <= julianday(?, ?)",
                (stamp, f"-{GONE_GRACE_DAYS} days"),
            )
            await conn.execute(
                "INSERT INTO folder_state "
                "(id, checked_at, shows, unmatched_shows, unmatched_films) "
                "VALUES (1, :when, :shows, :unmatched_shows, :unmatched_films) "
                "ON CONFLICT (id) DO UPDATE SET checked_at = excluded.checked_at, "
                "shows = excluded.shows, unmatched_shows = excluded.unmatched_shows, "
                "unmatched_films = excluded.unmatched_films",
                {
                    "when": stamp,
                    "shows": scan.shows,
                    "unmatched_shows": scan.unmatched_shows,
                    "unmatched_films": scan.unmatched_films,
                },
            )

    async def titles(self) -> list[PlexTitle]:
        """The Downloaded shelf's shows and films, as the last check stored them, by title."""
        return await _titles(self._db, "folder")

    async def titles_by_key(
        self, keys: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], PlexTitle]:
        """The stored shows and films among `keys` ((kind, key)), by those keys; the others
        (and rows that don't read) left out."""
        return await _titles_by_key(self._db, "folder", keys)

    async def film_poster_path(self, tmdb_id: int) -> str | None:
        """TMDB's poster path ("/abc.jpg") the last check stored for a film of the folders (its
        TMDB id), None when it has none."""
        row = await self._db.fetch_one(
            "SELECT thumb FROM folder_titles WHERE kind = 'movie' AND rating_key = ?",
            (f"folder:movie:{tmdb_id}",),
        )
        return None if row is None else row["thumb"]

    async def checked_at(self) -> datetime | None:
        """When the last check stored its result (None: never)."""
        row = await self._db.fetch_one("SELECT checked_at FROM folder_state WHERE id = 1")
        if row is None:
            return None
        try:
            return datetime.fromisoformat(row["checked_at"]).astimezone(UTC)
        except ValueError:
            return None

    async def stored(self) -> bool:
        """Anything of the folders' is stored (titles, episodes, films, what left, the state
        row): `clear` has something to forget."""
        row = await self._db.fetch_one(
            "SELECT EXISTS (SELECT 1 FROM folder_titles) "
            "OR EXISTS (SELECT 1 FROM folder_episodes) OR EXISTS (SELECT 1 FROM folder_movies) "
            "OR EXISTS (SELECT 1 FROM folder_state) OR EXISTS (SELECT 1 FROM folder_gone) AS stored"
        )
        return row is not None and bool(row["stored"])

    async def clear(self) -> None:
        """Forget everything of the folders' ("Stop using folders"), what left them too; Plex's
        rows stay."""
        async with self._db.transaction() as conn:
            await conn.execute("DELETE FROM folder_titles")
            await conn.execute("DELETE FROM folder_episodes")
            await conn.execute("DELETE FROM folder_movies")
            await conn.execute("DELETE FROM folder_state")
            await conn.execute("DELETE FROM folder_gone")


_WATCH_PLACE_COLUMNS = tuple(WatchPlace.model_fields)


class WatchPlaceRepository:
    """Where each person left the folder library's videos (`watch_places`, playing.py): one
    row per person and item. Rows of a person removed since stay unread."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def places(self, profile_id: int) -> dict[str, WatchPlace]:
        """The person's places, by item; a row that doesn't read left out."""
        return {
            place.item: place
            for place in await self._read("WHERE profile_id = ?", (profile_id,))
        }

    async def get(self, profile_id: int, item: str) -> WatchPlace | None:
        found = await self._read("WHERE profile_id = ? AND item = ?", (profile_id, item))
        return found[0] if found else None

    async def recent(self, profile_id: int, limit: int) -> list[WatchPlace]:
        """The person's videos with a place to go on from, the newest first (Continue
        watching), at most `limit`."""
        return await self._read(
            "WHERE profile_id = ? AND position_ms > 0 ORDER BY updated_at DESC, item LIMIT ?",
            (profile_id, limit),
        )

    async def put(self, place: WatchPlace) -> None:
        """Store `place` (it replaces the person's row for its item)."""
        async with self._db.transaction() as conn:
            await conn.execute(
                f"INSERT INTO watch_places ({', '.join(_WATCH_PLACE_COLUMNS)}) "
                f"VALUES ({', '.join('?' for _ in _WATCH_PLACE_COLUMNS)}) "
                "ON CONFLICT (profile_id, item) DO UPDATE SET "
                + ", ".join(f"{c} = excluded.{c}" for c in _WATCH_PLACE_COLUMNS[2:]),
                (
                    place.profile_id,
                    place.item,
                    place.position_ms,
                    place.duration_ms,
                    int(place.watched),
                    _utc(place.updated_at),
                ),
            )

    async def _read(self, where: str, params: Sequence[Any]) -> list[WatchPlace]:
        rows = await self._db.fetch_all(
            f"SELECT {', '.join(_WATCH_PLACE_COLUMNS)} FROM watch_places {where}", params
        )
        found: list[WatchPlace] = []
        for row in rows:
            try:
                found.append(
                    WatchPlace.model_validate(dict(zip(_WATCH_PLACE_COLUMNS, tuple(row))))
                )
            except ValidationError:
                continue
        return found


def rewrite_copied_settings(
    conn: sqlite3.Connection, values: Mapping[str, object], drop: Iterable[str]
) -> None:
    """In a copy of the database (tools/nightwatch_copy.py), whatever its version: `values` stored,
    the `drop` keys removed (back to their defaults)."""
    conn.executemany("DELETE FROM settings WHERE key = ?", [(key,) for key in drop])
    conn.executemany(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
        [(key, json.dumps(value)) for key, value in values.items()],
    )


class SettingsRepository:
    """Preferences as key/value rows, validated as one `Settings` model on the way out."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def load(self) -> Settings:
        rows = await self._db.fetch_all("SELECT key, value FROM settings")
        # A key the rows lack means what it meant when they were stored (`stored_settings`).
        stored = stored_settings({row["key"]: json.loads(row["value"]) for row in rows})
        try:
            return Settings.model_validate(stored)
        except ValidationError as exc:
            # Keep the valid preferences rather than resetting everything over one bad value.
            invalid = {str(error["loc"][0]) for error in exc.errors() if error["loc"]}
            log.warning("Ignoring invalid stored settings: %s", ", ".join(sorted(invalid)) or "?")
            try:
                return Settings.model_validate({k: v for k, v in stored.items() if k not in invalid})
            except ValidationError:
                return Settings()

    async def save(self, settings: Settings) -> None:
        rows = [(key, json.dumps(value)) for key, value in settings.model_dump(mode="json").items()]
        async with self._db.transaction() as conn:
            await conn.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                rows,
            )
            # Drop retired keys (e.g. the old size limits) so they do not linger in the table.
            fields = tuple(Settings.model_fields)
            placeholders = ", ".join("?" * len(fields))
            await conn.execute(f"DELETE FROM settings WHERE key NOT IN ({placeholders})", fields)


# -- backups (app/services/backup.py) -------------------------------------------------------------

_BACKUP_SHOWS_SQL = f"""
    SELECT {_SHOW_FIELDS}, t.profile_id, t.tracked_at, t.auto_download, t.auto_since
    FROM tracked_shows AS t JOIN shows AS s ON s.id = t.show_id
    ORDER BY t.profile_id, s.name COLLATE NOCASE, s.id
"""
_BACKUP_EPISODES_SQL = """
    SELECT e.* FROM episodes AS e
    WHERE e.show_id IN (SELECT show_id FROM tracked_shows)
    ORDER BY e.show_id, e.season, e.number, e.id
"""
_BACKUP_HAVE_SQL = """
    SELECT e.show_id, m.episode_id FROM have_episodes AS m
    JOIN episodes AS e ON e.id = m.episode_id
    WHERE e.show_id IN (SELECT show_id FROM tracked_shows)
    ORDER BY m.episode_id
"""
_BACKUP_FILMS_SQL = """
    SELECT movie_id, movie, added_at, auto_download, imdb_id, digital_release,
           theatrical_release, details_at, tries, first_try, last_try, gave_up, profile_id
    FROM watchlist
    ORDER BY profile_id, julianday(added_at), movie_id
"""
_BACKUP_HISTORY_SQL = """
    SELECT h.*, EXISTS (SELECT 1 FROM cleared_downloads AS c WHERE c.history_id = h.id) AS cleared
    FROM download_history AS h
    ORDER BY julianday(h.downloaded_at), h.id
"""
# A grab from a backup, unless the history has it: the same torrent (info hash), or without a
# hash the same release of the same title recorded at the same moment (so loading a backup
# twice adds nothing).
_RESTORE_GRAB_SQL = """
    INSERT INTO download_history (media_type, media_id, season, episode, release_title,
                                  info_hash, source, size_bytes, saved_path, downloaded_at)
    SELECT :media_type, :media_id, :season, :episode, :release_title, :info_hash, :source,
           :size_bytes, :saved_path, :downloaded_at
    WHERE NOT EXISTS (
        SELECT 1 FROM download_history AS h
        WHERE h.info_hash = :info_hash
           OR (:info_hash IS NULL AND h.info_hash IS NULL
               AND h.media_type = :media_type AND h.media_id = :media_id
               AND h.season IS :season AND h.episode IS :episode
               AND h.release_title = :release_title
               AND julianday(h.downloaded_at) = julianday(:downloaded_at))
    )
"""
# A film from a backup onto a person's watchlist, unless it is on their list already; one
# downloaded (here, or in the backup's history) comes with its switch off, as a grab leaves it.
# (The WHERE keeps SQLite from reading ON CONFLICT as part of the SELECT.)
_RESTORE_FILM_SQL = """
    INSERT INTO watchlist (profile_id, movie_id, title, movie, added_at, auto_download, imdb_id,
                           digital_release, theatrical_release)
    SELECT :profile_id, :movie_id, :title, :movie, :added_at,
           CASE
               WHEN EXISTS (
                   SELECT 1 FROM download_history
                   WHERE media_type = 'movie' AND media_id = :movie_id
               ) THEN 0
               ELSE :auto_download
           END,
           :imdb_id, :digital_release, :theatrical_release
    WHERE 1
    ON CONFLICT (profile_id, movie_id) DO NOTHING
"""


def _backup_show(
    row: sqlite3.Row, episodes: Sequence[Episode], have: Sequence[int]
) -> BackupShow:
    return BackupShow(
        profile=row["profile_id"],
        show=_show_from_row(_section(row, "show__")),
        tracked_at=row["tracked_at"],
        auto_download=bool(row["auto_download"]),
        auto_since=row["auto_since"],
        episodes=tuple(episodes),
        have=tuple(have),
    )


def _backup_grab(row: sqlite3.Row) -> BackupGrab:
    fields = {key: row[key] for key in row.keys() if key not in ("id", "cleared")}
    return BackupGrab(record=DownloadRecord.model_validate(fields), cleared=bool(row["cleared"]))


def _backup_rights(person: BackupProfile) -> str:
    return Rights.model_validate(person.rights or {}).model_dump_json()


def _film_row(film: BackupFilm, profile_id: int) -> dict[str, Any]:
    return {
        "profile_id": profile_id,
        "movie_id": film.movie.id,
        "title": film.movie.title,
        "movie": film.movie.model_dump_json(),
        "added_at": _utc(film.added_at),
        "auto_download": film.auto_download,
        "imdb_id": film.imdb_id or film.movie.imdb_id,
        "digital_release": _iso_date(film.digital_release),
        "theatrical_release": _iso_date(film.theatrical_release),
    }


def _backup_colour(person: BackupProfile) -> ProfileColour:
    try:
        return ProfileColour(person.colour)
    except ValueError:  # a newer version's colour
        return ProfileColour.BLUE


def match_people(
    backup: Sequence[BackupProfile], here: Sequence[Profile]
) -> tuple[dict[int, int], list[BackupProfile], list[Profile]]:
    """Which person here each of a backup's people is: first by name (ignoring case, both
    named), then the rest in order, oldest first. Returns ({backup id: id here}, the backup's
    people nobody here matches, the people here nobody in the backup matches)."""
    left = list(here)
    by_name = {person.name.casefold(): person for person in here if person.name}
    mapping: dict[int, int] = {}
    unmatched: list[BackupProfile] = []
    ordered = sorted(backup, key=lambda person: person.id)
    for person in ordered:
        match = by_name.get(person.name.casefold()) if person.name else None
        if match is not None and match in left:
            mapping[person.id] = match.id
            left.remove(match)
        else:
            unmatched.append(person)
    extra: list[BackupProfile] = []
    for person in unmatched:
        if left:
            mapping[person.id] = left.pop(0).id
        else:
            extra.append(person)
    return mapping, extra, left


class BackupRepository:
    """A backup's database part (app/services/backup.py): the people, the shows each follows
    with their episodes, automatic-download switches and "I already have this" marks, each
    person's film watchlist and the download history. Read in one go; written back in one
    transaction."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def read(self) -> BackupData:
        """Everything a backup holds from the database, as one consistent snapshot. A
        watchlist film whose stored data no longer reads is left out (and logged)."""
        async with self._db.transaction() as conn:
            profile_rows = await conn.execute_fetchall(_PEOPLE_SQL)
            show_rows = await conn.execute_fetchall(_BACKUP_SHOWS_SQL)
            episode_rows = await conn.execute_fetchall(_BACKUP_EPISODES_SQL)
            have_rows = await conn.execute_fetchall(_BACKUP_HAVE_SQL)
            film_rows = await conn.execute_fetchall(_BACKUP_FILMS_SQL)
            grab_rows = await conn.execute_fetchall(_BACKUP_HISTORY_SQL)
        people = tuple(
            BackupProfile(
                id=person.id,
                name=person.name,
                colour=person.colour.value,
                created_at=person.created_at,
                rights=person.rights.model_dump(mode="json") if person.rights else None,
            )
            for person in (_profile(row) for row in profile_rows)
        )
        episodes: dict[int, list[Episode]] = {}
        for row in episode_rows:
            episode = Episode.model_validate(dict(row))
            episodes.setdefault(episode.show_id, []).append(episode)
        have: dict[int, list[int]] = {}
        for row in have_rows:
            have.setdefault(row["show_id"], []).append(row["episode_id"])
        films: list[BackupFilm] = []
        for row in film_rows:
            try:
                entry = _watchlist_entry(row)
            except ValidationError:
                log.warning("Leaving watchlist film %d out of the backup: it doesn't read", row[0])
                continue
            films.append(
                BackupFilm(
                    profile=row["profile_id"],
                    movie=entry.movie,
                    added_at=entry.added_at,
                    auto_download=entry.auto_download,
                    imdb_id=entry.imdb_id,
                    digital_release=entry.digital_release,
                    theatrical_release=entry.theatrical_release,
                )
            )
        shows = []
        carried: set[int] = set()  # shows whose episodes and marks are in the file already
        for row in show_rows:
            show_id = row["show__id"]
            first = show_id not in carried
            carried.add(show_id)
            shows.append(
                _backup_show(
                    row,
                    episodes.get(show_id, ()) if first else (),
                    have.get(show_id, ()) if first else (),
                )
            )
        return BackupData(
            profiles=people,
            shows=tuple(shows),
            films=tuple(films),
            grabs=tuple(_backup_grab(r) for r in grab_rows),
        )

    async def restore(
        self, data: BackupData, *, replace: bool, when: datetime, selected: int
    ) -> RestoreCounts:
        """Write a backup's database part, all or nothing.

        People: a backup from before people (no `profiles`) is one person's lists, written to
        the `selected` person; no one is added or removed. Else its people are matched to the
        people here (`match_people`) and those nobody here matches are added. `replace`: the
        people become the backup's (a match takes its name and colour; people here nobody in
        it matches are removed, with their lists).

        Per matched person, as before people: `replace`: their followed shows and watchlist
        become the backup's (shows it lacks are no longer followed, films it lacks leave the
        list; a show followed here too takes the backup's switch). Else the backup's shows and
        films are added and what is here wins (a show followed here keeps its switch). A show's
        "I already have this" marks (shared) become the backup's with `replace`, or when nobody
        here followed it yet; a show anyone here follows keeps the episodes stored here. Either
        way the backup's download history is added to this one (no grab twice); a downloaded
        film stays on the watchlists with its switch off, as a grab leaves it (HistoryRepository
        .add). A newly followed show is synced from TVMaze at the next
        sync. `when`: the moment marks, cleared grabs and new people are stamped with.
        """
        async with self._db.transaction() as conn:
            rows = await conn.execute_fetchall("SELECT * FROM profiles ORDER BY id")
            here = [_profile(row) for row in rows]
            people_added = people_removed = 0
            if not data.profiles:
                mapping = {FIRST_PROFILE_ID: selected}
            else:
                mapping, extra, unmatched = match_people(data.profiles, here)
                backup_people = {person.id: person for person in data.profiles}
                if replace:
                    for backup_id, here_id in mapping.items():
                        person = backup_people[backup_id]
                        created = _opt_utc(person.created_at)
                        await conn.execute(
                            "UPDATE profiles SET name = ?, colour = ?, "
                            "created_at = COALESCE(?, created_at) WHERE id = ?",
                            (person.name, _backup_colour(person).value, created, here_id),
                        )
                        if person.rights is not None:
                            await conn.execute(_SET_RIGHTS_SQL, (here_id, _backup_rights(person)))
                for person in extra:
                    created = _utc(person.created_at or when)
                    cursor = await conn.execute(
                        "INSERT INTO profiles (name, colour, created_at) VALUES (?, ?, ?)",
                        (person.name, _backup_colour(person).value, created),
                    )
                    assert cursor.lastrowid is not None
                    mapping[person.id] = cursor.lastrowid
                    people_added += 1
                    # A backup from before rights: they start as anyone new does.
                    added = _backup_rights(person) if person.rights is not None else None
                    await conn.execute(
                        _SET_RIGHTS_SQL, (cursor.lastrowid, added or FAMILY.model_dump_json())
                    )
                if replace and unmatched:
                    gone = json.dumps(sorted(person.id for person in unmatched))
                    cursor = await conn.execute(
                        "DELETE FROM profiles WHERE id IN (SELECT value FROM json_each(?))",
                        (gone,),
                    )
                    people_removed = cursor.rowcount

            rows = await conn.execute_fetchall("SELECT profile_id, show_id FROM tracked_shows")
            tracked = {(row[0], row[1]) for row in rows}
            followed = {show_id for _, show_id in tracked}  # by anyone, before this load
            episodes: dict[int, dict[int, Episode]] = {}
            have: dict[int, set[int]] = {}
            for item in data.shows:
                episodes.setdefault(item.show.id, {}).update((e.id, e) for e in item.episodes)
                have.setdefault(item.show.id, set()).update(item.have)

            shows_removed = 0
            if replace:
                for backup_id, here_id in mapping.items():
                    wanted = json.dumps(
                        sorted({item.show.id for item in data.shows if item.profile == backup_id})
                    )
                    cursor = await conn.execute(
                        "DELETE FROM tracked_shows WHERE profile_id = ? "
                        "AND show_id NOT IN (SELECT value FROM json_each(?))",
                        (here_id, wanted),
                    )
                    shows_removed += cursor.rowcount
            shows_added = 0
            saved: set[int] = set()  # shows (and episodes) written from the backup
            marked: set[int] = set()  # shows whose marks are done
            for item in data.shows:
                local_id = mapping.get(item.profile)
                if local_id is None:
                    continue  # a person the file doesn't list
                show_id = item.show.id
                since = (item.auto_since or when) if item.auto_download else None
                if (local_id, show_id) in tracked:
                    if replace:
                        await conn.execute(
                            "UPDATE tracked_shows SET tracked_at = ?, auto_download = ?, "
                            "auto_since = ? WHERE profile_id = ? AND show_id = ?",
                            (
                                _utc(item.tracked_at),
                                item.auto_download,
                                _opt_utc(since),
                                local_id,
                                show_id,
                            ),
                        )
                else:
                    if show_id not in followed and show_id not in saved:
                        saved.add(show_id)
                        await conn.execute(_SHOW_UPSERT, _show_to_row(item.show))
                        await conn.executemany(
                            _EPISODE_UPSERT,
                            [_episode_to_row(episode) for episode in episodes[show_id].values()],
                        )
                    await conn.execute(
                        "INSERT INTO tracked_shows "
                        "(profile_id, show_id, tracked_at, auto_download, auto_since) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (
                            local_id,
                            show_id,
                            _utc(item.tracked_at),
                            item.auto_download,
                            _opt_utc(since),
                        ),
                    )
                    tracked.add((local_id, show_id))
                    shows_added += 1
                if show_id in marked or (not replace and show_id in followed):
                    continue  # once a show; what is here wins when adding
                marked.add(show_id)
                # Its "I already have this" marks become the backup's.
                await conn.execute(
                    "DELETE FROM have_episodes "
                    "WHERE episode_id IN (SELECT id FROM episodes WHERE show_id = ?)",
                    (show_id,),
                )
                await conn.execute(
                    "INSERT INTO have_episodes (episode_id, marked_at) "
                    "SELECT id, ? FROM episodes "
                    "WHERE show_id = ? AND id IN (SELECT value FROM json_each(?)) "
                    "ON CONFLICT (episode_id) DO NOTHING",
                    (_utc(when), show_id, json.dumps(sorted(have[show_id]))),
                )

            grabs_added = 0
            downloaded_films: set[int] = set()
            for grab in data.grabs:
                record = grab.record
                cursor = await conn.execute(
                    _RESTORE_GRAB_SQL, record.model_dump(mode="json", exclude={"id"})
                )
                if cursor.rowcount <= 0:
                    continue
                grabs_added += 1
                if record.media_type is MediaType.MOVIE:
                    downloaded_films.add(record.media_id)
                if grab.cleared:
                    await conn.execute(
                        "INSERT INTO cleared_downloads (history_id, cleared_at) VALUES (?, ?) "
                        "ON CONFLICT (history_id) DO NOTHING",
                        (cursor.lastrowid, _utc(when)),
                    )
                # As at the v9 upgrade: a restored grab counts as had by its torrent program, so
                # one it no longer has leaves the Downloads page instead of becoming a problem.
                await conn.execute(
                    "INSERT INTO seen_downloads (history_id, seen_at) VALUES (?, ?) "
                    "ON CONFLICT (history_id) DO NOTHING",
                    (cursor.lastrowid, _utc(when)),
                )
            if downloaded_films:  # as HistoryRepository.add: kept, the switch off everywhere
                await conn.execute(
                    f"{_GRABBED_FILM_SQL} WHERE movie_id IN (SELECT value FROM json_each(?))",
                    (json.dumps(sorted(downloaded_films)),),
                )

            rows = await conn.execute_fetchall("SELECT profile_id, movie_id FROM watchlist")
            listed = {(row[0], row[1]) for row in rows}
            films_removed = 0
            if replace:
                for backup_id, here_id in mapping.items():
                    wanted_films = {
                        film.movie.id for film in data.films if film.profile == backup_id
                    }
                    had = {movie_id for person, movie_id in listed if person == here_id}
                    await conn.execute("DELETE FROM watchlist WHERE profile_id = ?", (here_id,))
                    films_removed += len(had - wanted_films)
            films_added = 0
            for film in data.films:
                local_id = mapping.get(film.profile)
                if local_id is None:
                    continue
                cursor = await conn.execute(_RESTORE_FILM_SQL, _film_row(film, local_id))
                if cursor.rowcount > 0 and (local_id, film.movie.id) not in listed:
                    films_added += 1
        return RestoreCounts(
            shows_added=shows_added,
            shows_removed=shows_removed,
            films_added=films_added,
            films_removed=films_removed,
            grabs_added=grabs_added,
            people_added=people_added,
            people_removed=people_removed,
        )


def _opt_utc(instant: datetime | None) -> str | None:
    return _utc(instant) if instant is not None else None
