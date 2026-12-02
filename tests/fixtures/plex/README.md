# Plex fixtures

**Built by hand** from Plex's published API shapes (plex.tv's `/api/v2/pins` and
`/api/v2/resources`, a Plex Media Server's `/identity`, `/library/sections` and
`/library/sections/{key}/all`, all with `Accept: application/json`), not recorded: AirGrabber's
tests never call plex.tv or a real server. Every name, address, id and token in them is made up.

- `pin_new.json`: `POST /api/v2/pins` (a 4-character code, no token yet)
- `pin_linked.json`: `GET /api/v2/pins/{id}` once the code was entered (`authToken`)
- `resources.json`: `GET /api/v2/resources?includeHttps=1&includeRelay=0`: the owned server
  "Alex-NAS" (a remote https, a local http and a local https plex.direct connection, in that
  order), a player (not a server) and a friend's shared server (not owned)
- `resources_two.json`: two owned servers
- `identity.json`: `GET /identity` of Alex-NAS
- `sections.json`: `GET /library/sections`: TV Shows (show, key 1), Movies (movie, key 2), Home
  videos (movie, key 3), Music (artist, key 4: never read)
- `shows.json`: `GET /library/sections/1/all?type=2&includeGuids=1`: shows from Plex's new agent
  (a `Guid` list), the old TheTVDB agent, the old IMDb agent (a TV show), Hama, and one
  AirGrabber doesn't know
- `episodes.json`: `GET /library/sections/1/all?type=4`: episodes of those shows (one without a
  number)
- `movies.json`: `GET /library/sections/2/all?type=1&includeGuids=1`: films from the new agent,
  the old TheMovieDB agent, the old IMDb agent and a local one without any outside id
- `metadata_movie.json`: `GET /library/metadata/3001`: the film Dune: Part Two with two versions
  (4K first, then 1080p), each with its Part's `file` as the server sees it (▶ Play plays the
  first) and `viewCount`
- `metadata_episode_markers.json`: `GET /library/metadata/42?includeMarkers=1`: an episode of
  The Ark (S02E02) left at 20:00 (`viewOffset`), 45 minutes long (`duration`), with an intro
  `Marker` (1:01–2:22) and a credits one from 42:30, times in milliseconds
- `all_leaves.json`: `GET /library/metadata/1001/allLeaves`: The Ark's episodes in Plex's own
  order (a special first; season 1 watched; season 2: E01 watched, E02 and E03 not; E04 without
  a file), each with its Part's `file` under `/volume1/video/TV/The Ark (2023)/Season NN/`
- `continue_watching.json`: `GET /hubs/continueWatching`: the "home.continue" hub (made-up
  titles): Harbour Lights S02E02 left at 20:00 of 45:00, the film The Glass Orchard (2025) with
  a 1080p version first and a 4K one second (▶ Play takes the 4K one), Saltmarsh S01E05 (no
  `Media` length) and a clip (passed over)
- `on_deck.json`: `GET /library/onDeck` (a server without the hub): Harbour Lights S02E03, not
  begun
- `matches_movie.json`: `GET /library/metadata/{key}/matches?manual=1&title=tmdb-10140` from Plex's new movie
  agent (Fix match's search): the Dawn Treader first (a `plex://movie/…` guid, its name and year), another film
  after it
- `matches_old_agent.json`: the same search under the old TheMovieDB agent: guids that name the TMDB id
  (`com.plexapp.agents.themoviedb://10140?lang=en`), the wanted film second
