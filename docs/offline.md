# Offline playlists

Press `o` to keep a playlist offline: the highlighted one in the playlist list, or the open
one in the track list. Before it starts, yt-pplayer shows the estimated size and your free
space. It won't start if less than 1 GB would be left.

## Downloading

Tracks download in the background, one at a time, while yt-pplayer runs.

| Mark | Meaning                              |
|------|--------------------------------------|
| `↓`  | Still to be downloaded               |
| `●`  | On disk                              |
| `✗`  | Failed; press `ctrl+r` to try again  |

Downloads pause when the disk is full or disconnected, or when YouTube objects, and resume
by themselves. Downloaded tracks play from disk, so they start at once and work without
internet.

## Staying in sync

- Tracks you add to the playlist on YouTube are downloaded.
- Tracks you remove from it are deleted, but only if YouTube confirms the video still
  exists. If it was taken down or made private, your copy stays and still plays.
- If you rename the playlist, its folder is renamed too.

## Stopping

Press `o` again. yt-pplayer asks whether to delete the downloaded tracks or keep them. Kept
tracks are no longer synced. To delete them later, press `o` to resume, then `o` again.

## Files

Each playlist has its own folder, such as `~/Music/yt-pplayer/Oldschool Elektro/`. Tracks are
named `Artist - Title [video id].webm` and tagged with title and artist, so other players
show them properly.

- yt-pplayer only deletes files it downloaded itself. Your other files are safe.
- A track in two offline playlists takes up space only once, except on FAT and exFAT disks.
- The hidden `.yt-pplayer.json` in each folder lists the finished tracks and the parts to skip.
- The list of offline playlists is in `~/.local/state/yt-pplayer/offline.json`. If it gets
  lost, your tracks stay; press `o` on the playlist to pick them up again.

## File format

Set `offline_format` in the [settings](../README.md#settings) to choose a format. Tracks you already have keep theirs.

| Value      | What you get                                                                 |
|------------|------------------------------------------------------------------------------|
| `original` | The audio as YouTube serves it, mostly webm/Opus                             |
| `m4a`      | m4a                                                                          |
| `webm`     | webm, if YouTube has it                                                      |
| `mp3`      | Converted to 192 kbps: plays everywhere, slightly lower quality, ~20% larger |
