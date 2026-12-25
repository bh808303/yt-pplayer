# Development

## Run it from source

```sh
./setup.sh              # makes .venv; yt-dlp comes from the system
.venv/bin/yt-pplayer
```

Run `./setup.sh` again if a Python upgrade breaks it. Only one yt-pplayer can run at a time,
so quit the installed one first.

## Where things are

| Path                    | What it does                                                   |
|-------------------------|----------------------------------------------------------------|
| `yt_pplayer/app.py`     | The interface, keys and play queue                             |
| `yt_pplayer/youtube.py` | YouTube through yt-dlp: login, playlists, streams, SponsorBlock |
| `yt_pplayer/offline.py` | Offline playlists: downloading, syncing and deleting           |
| `yt_pplayer/player.py`  | Controls mpv                                                   |
| `yt_pplayer/mpris.py`   | Media keys and desktop media controls                          |
| `yt_pplayer/config.py`  | Settings                                                       |
| `yt_pplayer/browser.py` | Finds the browser with your YouTube login                      |
| `yt_pplayer/theme.py`   | Follows the Omarchy theme                                      |
| `yt_pplayer/driver.py`  | Quits cleanly when the terminal is closed                      |
| `omarchy/`              | Show/hide script, app launcher entry and icon                  |
| `aur/`                  | Arch package                                                   |
| `tests/`                | Tests                                                          |

Playlists and track lists are cached in `~/.cache/yt-pplayer/`. Where you stopped is in
`~/.local/state/yt-pplayer/session.json`.

## Test

```sh
python3 -m unittest     # needs mpv, jq, flock and dbus-daemon; no network, no sound
```

## Release

```sh
./release.sh 0.2.0 --dry-run   # rehearse: builds everything, publishes nothing
./release.sh 0.2.0             # publish the version on GitHub
./release.sh 0.2.0 --aur       # and update the AUR package
```

The package isn't in the AUR yet.
