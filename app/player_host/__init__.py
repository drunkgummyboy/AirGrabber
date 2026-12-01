"""AirGrabber Player, standalone (docs/player/2026-11-29-standalone-player-design.md, server plan stage 4).

The player window process (`app.media_player`, unchanged) plus this slim host, which does what the PC window's host
(app/ui/media_player.py) does, through the AirGrabber server's API (`GET /v1/play/{key}`, `POST
/v1/play/{key}/progress`) instead of in-process. The desktop app starts it (`python -m app.player_host`) and talks
to it over stdin / stdout (`control.py`).

- `client.py`: the two routes over httpx, the server's certificate pinned by its fingerprint.
- `host.py`: `StandaloneHost`, the player process and its messages (app/media_protocol.py).
- `control.py`: the lines between the desktop app and the host.
- `install.py`: what the player's own install holds (`PLAYER_ENTRIES`).

Nothing here imports `app.services`, `app.database`, tkinter or customtkinter (tests/test_player_host.py checks
it): only the window process opens a window. It talks only to the AirGrabber server, never to Plex or the
internet. Logs give counts, kinds and outcome names: never a path, file name, title, link, address or token.
"""
