# yt-pplayer — YouTube Playlist Player

![yt-pplayer on Omarchy: opening the player with a shortcut, picking a track, then hiding and showing it while the music keeps playing](docs/demo.gif)

*One shortcut opens the player; pressing it again hides it while the music keeps
playing. The demo was recorded with Super+M; the setup below uses Super+Y, because
Omarchy uses Super+M to minimize windows. ([Full-quality video](docs/demo.mp4))*

Terminal audio player for your YouTube playlists. Uses your browser's YouTube login
(Chromium by default; cookies decrypted via the GNOME keyring), yt-dlp to list
playlists and resolve audio streams, and a headless mpv for playback — so no YouTube
ads. Non-music segments are skipped via SponsorBlock. With the optional `mpv-mpris`
package, media keys work too.

## Install

On Arch / Omarchy, download the package from the
[latest release](https://github.com/bh808303/yt-pplayer/releases/latest) and install
it with `sudo pacman -U <file>`, or build it from the PKGBUILD in this repo (it's not
in the AUR yet):

    git clone https://github.com/bh808303/yt-pplayer
    cd yt-pplayer/aur && makepkg -si

### If it quits with `No module named 'yt_dlp'`

This happens in 0.1.4 and older with Omarchy's own `yt-dlp` package, a single-file
program that Python can't import by default. Newer versions find it by themselves. If you
can't update, point Python at it:

    mkdir -p "$(/usr/bin/python3 -m site --user-site)"
    echo /usr/bin/yt-dlp > "$(/usr/bin/python3 -m site --user-site)/yt-dlp-zipapp.pth"

### If tracks don't play when you're logged in

YouTube then needs a JavaScript runtime to hand out streams. Omarchy's `yt-dlp` pulls in
`nodejs`; Arch's `yt-dlp` from the `extra` repo doesn't, so install `nodejs` or `deno` if
you have neither.

### YouTube login

yt-pplayer reuses the YouTube login from your browser: Chromium, unless you set
`YT_PPLAYER_BROWSER` (see [Config](#config-env-vars)). If it finds you logged out (or
the session went stale), press `l` to open YouTube in that browser. Once you're logged
in, yt-pplayer picks up the new login by itself; with Firefox, press `ctrl+r`.

### From source

For development:

    ./setup.sh                          # venv on top of the system yt-dlp
    .venv/bin/yt-pplayer

Rerun `./setup.sh` after a Python upgrade breaks the venv.

## Keys

| Key            | Action                              |
|----------------|-------------------------------------|
| enter          | open playlist / play track          |
| space          | play/pause                          |
| n / b          | next / previous                     |
| r              | jump to a random track              |
| s              | toggle shuffle                      |
| v              | toggle volume normalization         |
| ← / →          | seek ±10s  (`,` / `.` = ±1 min)     |
| + / -          | volume                              |
| m              | mute / unmute                       |
| o              | keep the playlist offline           |
| /              | filter tracks (esc to close)        |
| tab            | switch pane                         |
| ctrl+r         | refresh playlists (re-reads cookies)|
| l              | log in to YouTube (when logged out) |
| q              | quit                                |

## Config (env vars)

- `YT_PPLAYER_BROWSER` — browser to read the YouTube login from, default `chromium`;
  also `chrome`, `brave`, `edge`, `firefox`, `opera` or `vivaldi`
- `YT_PPLAYER_KEYRING` — default `GNOMEKEYRING`
- `YT_PPLAYER_LOUDNESS` — volume normalization target in LUFS, default `-14`
  (YouTube's own level); `off` starts with normalization off
- `YT_PPLAYER_OFFLINE_DIR` — where offline playlists go, default
  `~/Music/yt-pplayer` (your XDG music folder)
- `YT_PPLAYER_OFFLINE_FORMAT` — format of offline tracks: `original` (default; as
  YouTube serves it, mostly webm/Opus), `m4a`, `webm`, or `mp3` (converted at
  192 kbps: plays everywhere, but slightly lower quality and ~20% larger).
  Tracks already downloaded keep their format
- `YT_PPLAYER_THEME` — a built-in Textual theme (e.g. `nord`) instead of following
  the Omarchy theme

To make a setting apply to the Omarchy shortcut too, put it in a file such as
`~/.config/uwsm/env.d/20-yt-pplayer`, then log out and back in:

```sh
export YT_PPLAYER_BROWSER=chrome
```

By default the colors come from the active Omarchy theme
(`~/.local/state/omarchy/current/theme/colors.toml`) and follow
`omarchy theme set` live.

Playlist data is cached in `~/.cache/yt-pplayer/`. yt-dlp comes from pacman,
so if playback breaks after a YouTube change, run `omarchy update` (or
`sudo pacman -Syu yt-dlp`).

## Offline favourites

Press `o` to keep a playlist offline: the highlighted one in the playlist pane,
or the open one in the track list. yt-pplayer asks first, showing the estimated
size and the free space; it won't start if that would leave less than 1 GB free.
Tracks then download in the background, one at a time, while yt-pplayer runs:
`↓` marks what's still to come, `●` what's on disk, `✗` a track that failed
(`ctrl+r` retries). Downloads pause when the disk is full or disconnected, or when
YouTube objects, and resume by themselves. Downloaded tracks play from disk, so
they start instantly and work without internet. An offline playlist stays in
sync: tracks you add on YouTube are downloaded, tracks you remove are deleted.
A track is only deleted if YouTube confirms the video still exists: if it was taken
down or made private, your copy stays, and stays playable.

Press `o` again to stop keeping it offline; yt-pplayer asks whether to delete
the downloaded tracks or keep them (kept tracks are no longer synced; press `o`
on the playlist again to resume, then again to delete).

Each offline playlist gets its own folder named after it, e.g.
`~/Music/yt-pplayer/Oldschool Elektro/`, renamed along when you rename the
playlist on YouTube. Tracks are named `Artist - Title [video id].webm` (or
`.m4a`/`.mp3`, see `YT_PPLAYER_OFFLINE_FORMAT`) and tagged with title and
artist, so other players show them properly. A hidden `.yt-pplayer.json` in each
folder lists the finished tracks and their SponsorBlock skips. A track that's in
two offline playlists is hard-linked, so it takes disk space only once (on FAT and
exFAT disks it's copied). yt-pplayer only deletes files it downloaded itself, so other
files in those folders are safe. Only one yt-pplayer can run at a time.

Which playlists are kept offline is stored in
`~/.local/state/yt-pplayer/offline.json`; if that file is lost, the
downloaded tracks stay, and pressing `o` on the playlist picks them up again.

## Omarchy: Super+Y to show/hide

`yt-pplayer-toggle` (installed by the package, or `omarchy/yt-pplayer-toggle`
in this repo) starts the player on a hidden special workspace, and on later
presses shows or hides it (this needs `jq`) — the music keeps playing while it's hidden.
Closing the window (Super+W) or pressing `q` stops it.

`~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + Y", "YouTube Playlist Player", "yt-pplayer-toggle")
```

Omarchy's Super+M (minimize) ignores windows on special workspaces, so it does nothing
in the player. To make it hide the player and still minimize every other window, add:

```lua
o.rebind("SUPER + M", "Minimize window to the dock", [[if [ "$(hyprctl activewindow -j | jq -r .workspace.name)" = special:music ]; then yt-pplayer-toggle; else omarchy-hyprland-window-minimize; fi]])
```

`~/.config/hypr/hyprland.lua`:

```lua
o.window("org.omarchy.yt-pplayer", { float = true })
o.window("org.omarchy.yt-pplayer", { center = true })
o.window("org.omarchy.yt-pplayer", { size = { 1100, 700 } })
o.window("org.omarchy.yt-pplayer", { workspace = "special:music" })
```

## Tests

    python3 -m unittest            # needs mpv, jq and flock; no network, no sound

## Releasing

    ./release.sh 0.2.0 --dry-run   # rehearse: builds everything, publishes nothing
    ./release.sh 0.2.0             # bump, tag, pin PKGBUILD checksum, GitHub release
    ./release.sh 0.2.0 --aur       # ...and update the AUR package

## License

MIT — see [LICENSE](LICENSE).
