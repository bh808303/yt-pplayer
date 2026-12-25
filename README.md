# yt-pplayer

**Play your own YouTube playlists in the terminal, without ads.**

![Opening the player with a shortcut, picking a track, then hiding and showing it while the music keeps playing](docs/demo.gif)

<sub>[Watch in full quality](docs/demo.mp4)</sub>

- **Your playlists, ready to go.** It uses the YouTube login from your browser.
- **Just the music.** No ads, and [SponsorBlock](https://sponsor.ajay.app) skips the parts that aren't music.
- **Works offline.** Press `o` to keep a playlist on disk and in sync.
- **Even volume.** Loud and quiet tracks play at the same level.
- **At home on [Omarchy](https://omarchy.org).** One key shows or hides it, and it follows your theme.

## Install

yt-pplayer is made for Arch Linux and Omarchy. Download the package from the
[latest release](https://github.com/bh808303/yt-pplayer/releases/latest) and install it:

```sh
sudo pacman -U yt-pplayer-*.pkg.tar.zst
```

Or build it yourself:

```sh
git clone https://github.com/bh808303/yt-pplayer
cd yt-pplayer/aur && makepkg -si
```

For media keys, also install `mpv-mpris`.

## First start

1. Log in to YouTube in Chromium. Using another browser? [Set it first](#settings).
2. Run `yt-pplayer`.
3. Pick a playlist, then a track, with the arrow keys and `enter`.

If the player says you're logged out, press `l` to open YouTube in your browser. It
notices the new login by itself; with Firefox, press `ctrl+r` afterwards.

## Keys

| Key           | What it does                             |
|---------------|------------------------------------------|
| `enter`       | Open a playlist or play a track          |
| `tab`         | Switch between playlists and tracks      |
| `space`       | Play or pause                            |
| `n` / `b`     | Next / previous track                    |
| `←` / `→`     | Back / forward 10 seconds                |
| `,` / `.`     | Back / forward 1 minute                  |
| `r`           | Jump to a random track                   |
| `s`           | Shuffle on or off                        |
| `+` / `-`     | Volume up / down                         |
| `m`           | Mute or unmute                           |
| `v`           | Even volume on or off                    |
| `/`           | Search in the tracks (`esc` closes it)   |
| `o`           | Keep the playlist offline, or stop       |
| `ctrl+r`      | Refresh the playlists and login          |
| `l`           | Log in to YouTube, when logged out       |
| `q`           | Quit                                     |

## Show and hide it on Omarchy

Add a shortcut to `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + Y", "YouTube Playlist Player", "yt-pplayer-toggle")
```

And make it a floating window in `~/.config/hypr/hyprland.lua`:

```lua
o.window("org.omarchy.yt-pplayer", { float = true })
o.window("org.omarchy.yt-pplayer", { center = true })
o.window("org.omarchy.yt-pplayer", { size = { 1100, 700 } })
```

**Super+Y** now opens the player, hides it, and brings it back on the workspace you're on.
The music keeps playing while it's hidden. To stop it, press `q` or close the window with
Super+W. This needs `jq`.

The player is in the app launcher too. To keep its icon in the dock, run
`omarchy dock pin org.omarchy.yt-pplayer`.

## Offline playlists

Press `o` on a playlist to download it to `~/Music/yt-pplayer`. You first see how much
space it needs. While yt-pplayer runs, it keeps the playlist in sync: tracks you add on
YouTube are downloaded, and tracks you remove are deleted. If a video is taken down or made
private, you keep your copy.

Press `o` again to stop, and choose whether to keep the files.

[More about offline playlists](docs/offline.md)

## Settings

Settings are environment variables:

| Variable                    | Default              | What it sets |
|-----------------------------|----------------------|--------------|
| `YT_PPLAYER_BROWSER`        | `chromium`           | Browser with your YouTube login: `chromium`, `chrome`, `brave`, `edge`, `firefox`, `opera` or `vivaldi` |
| `YT_PPLAYER_KEYRING`        | `GNOMEKEYRING`       | Keyring that protects the browser's cookies |
| `YT_PPLAYER_LOUDNESS`       | `-14`                | Volume level in LUFS, or `off` to start without even volume |
| `YT_PPLAYER_THEME`          | your Omarchy theme   | A built-in [Textual](https://textual.textualize.io) theme, such as `nord` |
| `YT_PPLAYER_OFFLINE_DIR`    | `~/Music/yt-pplayer` | Folder for offline playlists |
| `YT_PPLAYER_OFFLINE_FORMAT` | `original`           | Format of new downloads: `original`, `m4a`, `webm` or `mp3` ([which one?](docs/offline.md#file-format)) |

On Omarchy, put them in a file such as `~/.config/uwsm/env.d/20-yt-pplayer`, then log out
and back in:

```sh
export YT_PPLAYER_BROWSER=chrome
```

## Something not working?

- **Tracks stopped playing.** YouTube changes often, and yt-dlp keeps up with it. Update
  with `omarchy update`, or `sudo pacman -Syu`.
- **Tracks don't play while you're logged in.** YouTube then needs a JavaScript runtime.
  Install `nodejs` or `deno` if you have neither.
- **It quits with `No module named 'yt_dlp'`.** Update yt-pplayer to 0.1.5 or newer.
- **You can't click other windows while it's open.** Update to 0.1.6 or newer, and remove
  the `workspace = "special:music"` rule from `hyprland.lua` if you have it.

Still stuck? [Open an issue](https://github.com/bh808303/yt-pplayer/issues).

## How it works

[yt-dlp](https://github.com/yt-dlp/yt-dlp) finds your playlists and their audio, and
[mpv](https://mpv.io) plays it in the background. Your login is read from the browser and
only kept in memory.

Want to change something? See [Development](docs/development.md).

## License

[MIT](LICENSE)
