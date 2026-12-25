"""Offline favourites: playlists kept on disk, downloaded in the background.

Each offline playlist gets a folder named after it under ~/Music/yt-pplayer (the XDG
music folder), with tracks named "Artist - Title [<video id>].<ext>". The folder's
hidden .yt-pplayer.json lists its complete tracks (an entry is added once a download
has finished) with their info and SponsorBlock segments. A track in several offline
playlists is hard-linked, so it takes disk space once.
What to keep lives in $XDG_STATE_HOME/yt-pplayer/offline.json.

Deleting is only done when it's certain. Each index entry names the playlist it was
downloaded for ("playlist"; "" = none, never delete by itself). A track is deleted when the
user asks for it, or when a fresh, complete fetch of that playlist no longer lists it while
the video still exists on YouTube. Missing state, unreadable lists, unplugged disks and
videos taken down all mean: keep the file.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from yt_dlp.utils import DownloadCancelled

from .youtube import Playlist, Track, YouTube, sponsorblock

STATE_FILE = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "yt-pplayer/offline.json"

INDEX = ".yt-pplayer.json"
PARTIAL = ".yt-pplayer.partial"  # names the download in progress in a folder, see _in_progress
FORMATS = ("original", "m4a", "webm", "mp3")
BYTES_PER_SECOND = 20_000        # ~1.2 MB/min: a little above YouTube's usual audio bitrates
MP3_BYTES_PER_SECOND = 24_000    # 192 kbps
UNKNOWN_TRACK_BYTES = 100_000_000
RESERVE_BYTES = 1_000_000_000    # never fill the disk beyond this
PAUSE_BETWEEN = 3                # seconds between downloads, so YouTube doesn't throttle us
MAX_ERRORS_IN_ROW = 3            # of other errors (network down, ...) before pausing
NO_FOLDER, DISK_FULL = "offline folder not reachable", "disk almost full"
RETRY_DISK = 30                  # seconds before checking the disk again
RETRY_OTHER = 600                # ... and before retrying after errors or throttling
MAX_NAME_BYTES = 200             # file systems allow 255; leaves room for " [id].temp.webm.part"
# yt-dlp messages for a track that's gone or blocked (removed, private, not in your
# country): skipped with a ✗, the rest carries on.
UNAVAILABLE = ("unavailable", "not available", "private video", "removed", "terminated",
               "copyright", "blocked", "account", "confirm your age")
# YouTube pushing back on the whole session: pause right away instead of hammering it.
THROTTLED = ("rate-limit", "rate limit", "not a bot", "too many requests", "http error 429")
# Only files named like this ("... [<video id>].<ext>") are ever deleted. Includes yt-dlp's in-progress names: .part, .part-Frag<n>, .ytdl,
# and the .temp.<ext> of a fixup or conversion step.
OWN_FILE = re.compile(r".* \[([A-Za-z0-9_-]{11})\](\.temp)?\.[a-z0-9]{2,5}(\.part(-Frag\d+)?|\.ytdl)?")


def music_dir() -> Path:
    """The XDG music folder (~/.config/user-dirs.dirs), else ~/Music."""
    try:
        for line in (Path.home() / ".config/user-dirs.dirs").read_text().splitlines():
            if line.startswith("XDG_MUSIC_DIR="):
                value = line.split("=", 1)[1].strip().strip('"')
                return Path(value.replace("$HOME", str(Path.home())))
    except OSError:
        pass
    return Path.home() / "Music"


def offline_dir() -> Path:
    custom = os.environ.get("YT_PPLAYER_OFFLINE_DIR")
    return Path(custom).expanduser() if custom else music_dir() / "yt-pplayer"


def offline_format() -> str:
    """YT_PPLAYER_OFFLINE_FORMAT: original (default), m4a, webm or mp3."""
    fmt = os.environ.get("YT_PPLAYER_OFFLINE_FORMAT", "original").strip().lower()
    return fmt if fmt in FORMATS else "original"


def safe_name(text: str, limit: int = 150) -> str:
    """Text made safe as a file or folder name, also on FAT/exFAT USB sticks."""
    name = re.sub(r'[*?"<>|]', "", text).replace(": ", " - ")
    name = re.sub(r'[/\\:\x00-\x1f]', "-", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(".")[:limit]
    name = name.encode()[:MAX_NAME_BYTES].decode(errors="ignore").strip()
    return "_" + name[1:] if name.startswith(".") else name


def folder_name(title: str) -> str:
    return safe_name(title) or "Playlist"


def file_name(track: Track) -> str:
    """ "Artist - Title [<id>]" (no extension). YouTube Music's generated tracks have a
    bare title and an "Artist - Topic" channel: put the artist in front."""
    title = track.title
    if " - " not in title and track.channel.endswith(" - Topic"):
        title = f"{track.channel.removesuffix(' - Topic')} - {title}"
    return f"{safe_name(title) or 'Track'} [{track.id}]"


def bytes_per_second() -> int:
    return MP3_BYTES_PER_SECOND if offline_format() == "mp3" else BYTES_PER_SECOND


def estimate(tracks: list[Track]) -> tuple[int, int]:
    """(estimated bytes, number of tracks of unknown length) for downloading tracks."""
    known = [t.duration for t in tracks if t.duration]
    return int(sum(known) * bytes_per_second()), len(tracks) - len(known)


def fmt_size(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _disk_mounted(path: Path) -> bool:
    """False for a folder on a removable disk that isn't mounted: writing there would
    silently fill the disk the mount point lives on instead."""
    for root in (Path("/run/media"), Path("/media"), Path("/mnt")):
        if path.is_relative_to(root):
            return any(p.exists() and os.path.ismount(p)
                       for p in [path, *path.parents] if p.is_relative_to(root) and p != root)
    return True


def _entry_track(track: Track) -> dict:
    """The track info stored in the index."""
    return {"id": track.id, "title": track.title, "channel": track.channel, "duration": track.duration}


def _track(d: dict) -> Track:
    return Track(d["id"], d["title"], d.get("channel", ""), d.get("duration"))


class Offline:
    def __init__(self, yt: YouTube, on_event: Callable[[str, str], None]) -> None:
        """on_event(kind, message) is called from the download thread: kind is
        "done" (a track finished), "paused" or "error"."""
        self.yt = yt
        self.dir = offline_dir()
        self._on_event = on_event
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = False
        self._cancel: str | None = None       # track id whose download must abort
        self.playlists: dict[str, Playlist] = {}
        self.folders: dict[str, str] = {}     # playlist id -> its folder name
        self.kept: dict[str, dict[str, dict]] = {}  # folder -> tracks kept there ("keep")
        self.kept_from: dict[str, str] = {}   # kept folder -> id of the playlist it was for
        self.files: dict[str, dict[str, Path]] = {}  # track id -> folder -> audio file
        self.meta: dict[str, dict] = {}       # track id -> index entry (track info, segments)
        self.index: dict[str, dict[str, dict]] = {}  # folder -> its .yt-pplayer.json
        self.wanted: dict[str, Track] = {}    # everything to keep, in download order
        self.need: dict[str, list[str]] = {}  # track id -> folders it belongs in
        self.current: tuple[str, str] | None = None  # (track id, folder) being downloaded
        self.paused = ""                      # reason downloads stopped, until woken
        self.failed: dict[str, str] = {}      # id -> reason (this session only)
        self._transient: set[str] = set()     # failed ids worth retrying after a pause
        self._last_pause = ""                 # reason last reported, to report it only once
        self._errors_in_row = 0
        self._synced: set[str] = set()        # playlists fetched this session
        self._spared: set[tuple[str, str]] = set()  # (track, folder) not deleted: video is gone
        self._renames: list[Playlist] | None = None  # renames waiting for a download to finish
        self._hard_links: bool | None = None  # whether the disk supports them, once known
        self.version = 0                      # bumped whenever markers may have changed
        self._load()
        self._thread = threading.Thread(target=self._run, name="offline", daemon=True)
        self._thread.start()

    # -- state -----------------------------------------------------------

    def _load(self) -> None:
        try:
            state = json.loads(STATE_FILE.read_text())
            self.playlists = {p["id"]: Playlist(**p) for p in state.get("playlists", [])}
            self.folders = {pid: state.get("folders", {}).get(pid) or folder_name(p.title)
                            for pid, p in self.playlists.items()}
            self.kept = {folder: {t["id"]: t for t in tracks}
                         for folder, tracks in state.get("kept", {}).items()}
            self.kept_from = dict(state.get("kept_from", {}))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            self.playlists, self.folders, self.kept, self.kept_from = {}, {}, {}, {}
            try:
                STATE_FILE.replace(STATE_FILE.with_suffix(".json.bad"))  # don't overwrite it
            except OSError:
                pass
        self._scan()
        self._remove_partial()
        self._recompute()

    def _scan(self) -> None:
        """Read which tracks are on disk. Repeated while running: files can be deleted by
        hand, and the disk they're on can come and go."""
        with self._lock:
            files: dict[str, dict[str, Path]] = {}
            meta: dict[str, dict] = {}
            index: dict[str, dict[str, dict]] = {}
            active = {folder: pid for pid, folder in self.folders.items()}
            for path in self.dir.glob(f"*/{INDEX}") if self.dir.is_dir() else ():
                folder = path.parent.name
                try:
                    entries = json.loads(path.read_text())
                    entries = {tid: e for tid, e in entries.items() if (path.parent / e["file"]).exists()}
                    if folder in active:
                        for e in entries.values():  # written before entries had an owner
                            e.setdefault("playlist", active[folder])
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
                index[folder] = entries
                for tid, e in entries.items():
                    files.setdefault(tid, {})[folder] = path.parent / e["file"]
                    meta[tid] = e
            if files != self.files:
                self.version += 1
            self.files, self.meta, self.index = files, meta, index

    def _save(self) -> None:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "playlists": [asdict(p) for p in self.playlists.values()],
            "folders": self.folders,
            "kept": {folder: list(tracks.values()) for folder, tracks in self.kept.items() if tracks},
            "kept_from": {f: pid for f, pid in self.kept_from.items() if self.kept.get(f)},
        }, indent=1))
        tmp.replace(STATE_FILE)

    def _recompute(self) -> None:
        # Under the lock as a whole: otherwise the download thread could store a result
        # computed from the choices as they were just before a change.
        with self._lock:
            wanted: dict[str, Track] = {}
            need: dict[str, list[str]] = {}
            for pid, p in self.playlists.items():
                for t in self.yt.cached_tracks(p):
                    need.setdefault(t.id, []).append(self.folders[pid])
                    if t.available or t.id in self.files:
                        wanted.setdefault(t.id, t)
            for folder, tracks in self.kept.items():
                for tid, t in tracks.items():
                    wanted.setdefault(tid, _track(t))
                    need.setdefault(tid, []).append(folder)
            if (wanted, need) != (self.wanted, self.need):
                self.version += 1
            self.wanted, self.need = wanted, need

    def refresh(self) -> None:
        """A playlist's track list changed (e.g. it was re-fetched): re-evaluate."""
        self._recompute()
        self._wake.set()

    def rename(self, playlists: list[Playlist]) -> None:
        """Follow playlists renamed on YouTube: rename their folders too."""
        changed = False
        with self._lock:
            self._renames = None
            for p in playlists:
                old = self.folders.get(p.id)
                if old is None or self.playlists[p.id].title == p.title:
                    continue
                if self.current and self.current[1] == old:
                    self._renames = playlists  # yt-dlp is writing there: do it afterwards
                    continue
                if not (self.dir / old).is_dir() and not self._reachable():
                    continue  # disk not connected: next time
                new = self._unique_folder(p)
                if new != old and not (self.dir / new).exists():
                    try:
                        if (self.dir / old).is_dir():
                            (self.dir / old).rename(self.dir / new)
                    except OSError:
                        continue
                    self.folders[p.id] = new
                self.playlists[p.id] = p
                changed = True
            if changed:
                self._save()
                self._scan()
                self._recompute()

    def _reachable(self) -> bool:
        return _disk_mounted(self.dir) and self.dir.is_dir()

    def _unique_folder(self, playlist: Playlist) -> str:
        for folder, pid in self.kept_from.items():
            if pid == playlist.id and self.kept.get(folder):
                return folder  # its own kept tracks: continue there
        name = folder_name(playlist.title)
        taken = {f for pid, f in self.folders.items() if pid != playlist.id}
        taken |= {f for f, tracks in self.kept.items() if tracks}
        taken |= {f for f, entries in self.index.items()
                  if any(e.get("playlist") not in (None, "", playlist.id) for e in entries.values())}
        return f"{name} ({playlist.id[-6:]})" if name in taken else name

    # -- deleting --------------------------------------------------------

    @contextmanager
    def _in_progress(self, folder: str, name: str):
        """Note on disk that <name>.* is being written in a folder, so that what's left of it
        after an error, or a crash, can be removed without guessing which files are ours."""
        path = self.dir / folder / PARTIAL
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = {p.name for p in path.parent.iterdir() if p.name.startswith(name + ".")}
        path.write_text(json.dumps({"name": name, "existing": sorted(existing)}))
        try:
            yield existing
        finally:
            self._remove_partial()

    def _remove_partial(self) -> None:
        """Delete unfinished downloads: files of a noted download the index doesn't list."""
        for path in list(self.dir.glob(f"*/{PARTIAL}")) if self.dir.is_dir() else ():
            try:
                note = json.loads(path.read_text())
                prefix, spare = note["name"] + ".", set(note["existing"])
            except (OSError, ValueError, KeyError, TypeError):
                prefix, spare = None, set()
            try:
                index = path.with_name(INDEX)
                if index.exists():
                    spare |= {e["file"] for e in json.loads(index.read_text()).values()}
                for p in list(path.parent.iterdir()) if prefix else ():
                    if p.name.startswith(prefix) and p.name not in spare and OWN_FILE.fullmatch(p.name):
                        p.unlink(missing_ok=True)
                path.unlink(missing_ok=True)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass  # can't tell what's complete: leave it

    def _save_index(self, folder: str) -> None:
        path = self.dir / folder / INDEX
        if not path.parent.is_dir():
            return
        entries = self.index.get(folder, {})
        if not entries:
            path.unlink(missing_ok=True)
            return
        tmp = path.with_name(INDEX + ".tmp")
        tmp.write_text(json.dumps(entries, indent=1))
        tmp.replace(path)

    def _delete(self, track_ids: list[str], folder: str) -> None:
        with self._lock:
            paths = []
            for tid in track_ids:
                where = self.files.get(tid, {})
                if (path := where.pop(folder, None)) is not None:
                    paths.append(path)
                if not where:
                    self.files.pop(tid, None)
                self.index.get(folder, {}).pop(tid, None)
            self._save_index(folder)
            self.version += 1
            for path in paths:
                if OWN_FILE.fullmatch(path.name):
                    path.unlink(missing_ok=True)
            try:
                (self.dir / folder).rmdir()  # only if nothing else is left in it
            except OSError:
                pass

    def _cleanup(self) -> None:
        """Delete downloads of tracks the user removed from their playlist on YouTube."""
        for pid, folder in list(self.folders.items()):
            playlist = self.playlists.get(pid)
            if playlist is None or pid not in self._synced:
                continue  # no fresh list to go by
            for tid, entry in list(self.index.get(folder, {}).items()):
                if (entry.get("playlist") != pid or folder in self.need.get(tid, [])
                        or (tid, folder) in self._spared):
                    continue
                if self._stop:
                    return
                if not self.yt.exists(tid):
                    self._spared.add((tid, folder))  # taken down, not removed by the user
                    continue
                with self._lock:
                    # Checking took a while: the user may have changed things meanwhile.
                    tracks = self.yt.known_tracks(playlist)
                    if (self.folders.get(pid) == folder and tracks
                            and all(t.id != tid for t in tracks)):
                        self._delete([tid], folder)

    # -- queries (UI thread) ---------------------------------------------

    def status(self, track_id: str) -> str:
        """"done", "failed" (this session), "wanted" or ""."""
        if track_id in self.files:
            return "done"
        if track_id not in self.wanted:
            return ""
        return "failed" if track_id in self.failed else "wanted"

    def local(self, track_id: str) -> tuple[Path, list[tuple[float, float]]] | None:
        for path in self.files.get(track_id, {}).values():
            if path.exists():
                return path, [tuple(s) for s in self.meta.get(track_id, {}).get("segments", [])]
        return None

    def playlist_progress(self, playlist: Playlist) -> tuple[int, int] | None:
        """(downloaded, total) for an offline playlist, else None."""
        folder = self.folders.get(playlist.id)
        if folder is None:
            return None
        have = [folder in self.files.get(t.id, {}) for t in self.yt.cached_tracks(playlist)
                if t.available or t.id in self.files]
        return sum(have), len(have)

    def progress(self) -> tuple[int, int]:
        with self._lock:
            return sum(1 for t in self.wanted if t in self.files), len(self.wanted)

    def failed_count(self, playlist: Playlist | None = None) -> int:
        ids = [t.id for t in self.yt.cached_tracks(playlist)] if playlist else list(self.wanted)
        return sum(1 for i in ids if i in self.failed and i in self.wanted)

    def missing(self, tracks: list[Track]) -> list[Track]:
        """Tracks that will take up space (ones on disk elsewhere are just linked, if the
        disk can do that)."""
        missing = [t for t in tracks if t.available and t.id not in self.files]
        copies = [t for t in tracks if t.id in self.files]
        return missing + copies if copies and not self._can_link() else missing

    def _can_link(self) -> bool:
        """Whether the offline disk supports hard links (FAT and exFAT don't)."""
        if self._hard_links is None:
            try:
                with tempfile.TemporaryDirectory(dir=self.dir, prefix=".yt-pplayer-") as tmp:
                    (Path(tmp) / "a").touch()
                    try:
                        os.link(Path(tmp) / "a", Path(tmp) / "b")
                        self._hard_links = True
                    except OSError:
                        self._hard_links = False
            except OSError:
                return False
        return self._hard_links

    def downloaded_in(self, playlist: Playlist) -> list[str]:
        """Tracks on disk for a playlist, including ones no longer in it."""
        folder = self.folders.get(playlist.id)
        listed = {t.id for t in self.yt.cached_tracks(playlist)}
        with self._lock:
            return [tid for tid, e in self.index.get(folder, {}).items()
                    if e.get("playlist") == playlist.id or tid in listed]

    def size_in(self, playlist: Playlist) -> int:
        folder = self.folders.get(playlist.id)
        size = 0
        for tid in self.downloaded_in(playlist):
            try:
                size += self.files[tid][folder].stat().st_size
            except (OSError, KeyError):
                pass  # deleted by hand just now
        return size

    def free_space(self) -> int | None:
        """Free bytes on the disk the offline folder is (or will be) on; None if unreachable."""
        path = self.dir
        if not _disk_mounted(path):
            return None
        while not path.exists():
            path = path.parent
        return shutil.disk_usage(path).free

    # -- changes (UI thread) ---------------------------------------------

    def add_playlist(self, playlist: Playlist) -> None:
        with self._lock:
            self._scan()
            folder = self._unique_folder(playlist)
            self.playlists[playlist.id] = playlist
            self.folders[playlist.id] = folder
            self.kept.pop(folder, None)  # tracks kept there are covered by the playlist again
            self.kept_from.pop(folder, None)
            # Files already in the folder: sync the playlist's own, never touch the others.
            listed = {t.id for t in self.yt.cached_tracks(playlist)}
            self._set_owner(folder, {tid: playlist.id if tid in listed else ""
                                     for tid in self.index.get(folder, {})})
            self._save()
        self.resume()

    def _set_owner(self, folder: str, owners: dict[str, str]) -> None:
        for tid, owner in owners.items():
            if tid in self.index.get(folder, {}):
                self.index[folder][tid]["playlist"] = owner
        if owners:
            try:
                self._save_index(folder)
            except OSError:
                pass

    def resume(self) -> None:
        """Retry what failed or was paused (e.g. while the network was down)."""
        self.paused = self._last_pause = ""
        self._errors_in_row = 0
        self.failed.clear()
        self._transient.clear()
        self._recompute()
        self._wake.set()

    def remove_playlist(self, playlist: Playlist, keep: bool) -> None:
        """Stop keeping a playlist offline; keep=True keeps its downloaded tracks."""
        with self._lock:
            ids = self.downloaded_in(playlist)
            self.playlists.pop(playlist.id, None)
            folder = self.folders.pop(playlist.id, None)
            if folder and self.current and self.current[1] == folder:
                self._cancel = self.current[0]
            if keep and folder and ids:
                self.kept[folder] = {tid: _entry_track(_track(self.meta[tid]["track"])) for tid in ids}
                self.kept_from[folder] = playlist.id
                self._set_owner(folder, dict.fromkeys(ids, ""))
            self._save()
            self._recompute()
            if not keep and folder and ids:
                self._delete(ids, folder)
        self._wake.set()

    def shutdown(self) -> None:
        self._stop = True
        if self.current:
            self._cancel = self.current[0]
        self._wake.set()
        self._thread.join(timeout=3)
        self._remove_partial()

    # -- download thread -------------------------------------------------

    def _todo(self) -> list[tuple[Track, str]]:
        with self._lock:
            return [(t, folder) for t in self.wanted.values() for folder in self.need.get(t.id, [])
                    if folder not in self.files.get(t.id, {}) and t.id not in self.failed]

    def _run(self) -> None:
        while not self._stop:
            try:
                wait = self._step()
            except Exception as e:  # e.g. the disk disappeared: must not end the thread
                self._pause("repeated errors", f"Offline downloads paused: {e}")
                wait = None
            if wait == 0 or self._stop:
                continue
            if self.paused:
                disk = self.paused in (NO_FOLDER, DISK_FULL)
                if not self._wake.wait(RETRY_DISK if disk else RETRY_OTHER):
                    for tid in self._transient:
                        self.failed.pop(tid, None)
                    self._transient.clear()
                    self.paused = ""  # try again; pauses again if nothing changed
            else:
                self._wake.wait(wait)
            self._wake.clear()

    def _pause(self, reason: str, message: str) -> None:
        self.paused = reason
        if reason != self._last_pause:
            self._last_pause = reason
            self._on_event("paused", message)

    def _step(self) -> float | None:
        """Do one thing; returns how long to wait before the next (None: until woken)."""
        # Fetch each offline playlist once per session, so tracks added on YouTube
        # get downloaded (and removed ones deleted).
        for p in list(self.playlists.values()):
            if p.id not in self._synced and not self._stop:
                try:
                    if self.yt.fetch_tracks(p):
                        self._synced.add(p.id)
                except Exception:
                    pass  # offline or logged out: work from the cached list
        if self._renames:
            self.rename(self._renames)
        self._scan()
        self._remove_partial()
        self._recompute()
        self._cleanup()
        links = True
        while links and not self._stop and not self.paused:
            todo = self._todo()
            if not todo:
                return None
            # Tracks already on disk for another playlist first: that takes no time.
            links = [(t, f) for t, f in todo if t.id in self.files]
            for track, folder in links:
                if self._stop or not self._link(track, folder):
                    break
        if self.paused or self._stop:
            return None
        track, folder = todo[0]
        if not self._space_for((track.duration or 0) * bytes_per_second() or UNKNOWN_TRACK_BYTES):
            return None
        try:
            if not self._download(track, folder):
                return 0
            self._errors_in_row = 0
            self._last_pause = ""
            self._on_event("done", track.title)
        except Exception as e:
            if isinstance(e, DownloadCancelled) or self._stop or self._cancel == track.id:
                return 0  # stopped on purpose (finally still runs)
            self._download_failed(track, e)
        finally:
            with self._lock:
                self.current = None
                self._cancel = None
                self.version += 1
        return PAUSE_BETWEEN

    def _download_failed(self, track: Track, e: Exception) -> None:
        message = str(e).lower()
        reason = str(e).split(": ", 2)[-1]
        self.failed[track.id] = reason
        if any(s in message for s in THROTTLED):
            self._transient.add(track.id)
            self._pause("YouTube is throttling",
                        f"Offline downloads paused, YouTube is throttling: {reason}")
        elif any(s in message for s in UNAVAILABLE):
            pass  # this video is gone or blocked; it gets a ✗, the rest carries on
        else:
            self._transient.add(track.id)
            self._errors_in_row += 1
            if self._errors_in_row >= MAX_ERRORS_IN_ROW:
                self._errors_in_row = 0
                self._pause("repeated errors", f"Offline downloads paused after repeated errors: {reason}")
            elif not self._last_pause:
                self._on_event("error", f"Could not download “{track.title}”: {reason}")

    def _space_for(self, size: float) -> bool:
        """Whether size bytes fit while keeping the reserve; pauses if not."""
        free = self.free_space()
        if free is not None and free - size >= RESERVE_BYTES:
            return True
        reason = NO_FOLDER if free is None else DISK_FULL
        self._pause(reason, f"Offline downloads paused: {reason}")
        return False

    def _claim(self, track: Track, folder: str) -> bool:
        """Mark a track as being written, unless its folder was renamed or dropped just now."""
        with self._lock:
            if folder not in self.need.get(track.id, []):
                return False
            self.current = (track.id, folder)
            self.version += 1
            return True

    def _add_entry(self, track_id: str, folder: str, data: dict, owned: bool) -> None:
        """Record a finished track in the folder's index (this marks it complete)."""
        with self._lock:
            if folder not in self.need.get(track_id, []):
                raise DownloadCancelled()  # no longer wanted: removed as unfinished
            owner = next((pid for pid, f in self.folders.items() if f == folder), "") if owned else ""
            data = {**data, "playlist": owner}
            self.index.setdefault(folder, {})[track_id] = data
            self._save_index(folder)
            self.files.setdefault(track_id, {})[folder] = self.dir / folder / data["file"]
            self.meta[track_id] = data
            self.version += 1

    def _download(self, track: Track, folder: str) -> bool:
        if not self._claim(track, folder):
            return False

        def hook(_status: dict) -> None:
            if self._cancel == track.id or self._stop:
                raise DownloadCancelled()

        name = file_name(track)
        with self._in_progress(folder, name) as existing:
            path = self.yt.download(track.id, self.dir / folder, name, offline_format(), hook)
            data = {"track": _entry_track(track), "file": path.name, "segments": sponsorblock(track.id)}
            self._add_entry(track.id, folder, data, owned=path.name not in existing)
        return True

    def _link(self, track: Track, folder: str) -> bool:
        """Add a track that's on disk for another playlist; False if that didn't work."""
        src = next((p for p in list(self.files.get(track.id, {}).values()) if p.exists()), None)
        if src is None:
            self._scan()  # deleted by hand: forget it, so it's downloaded again
            return False
        if not self._claim(track, folder):
            return False
        try:
            dest = self.dir / folder / src.name
            with self._in_progress(folder, src.stem) as existing:
                if src.name not in existing:
                    try:
                        os.link(src, dest)  # same disk: no extra space
                    except OSError:
                        if not self._space_for(src.stat().st_size):
                            return False
                        tmp = dest.with_name(f"{src.stem}.temp{src.suffix}")
                        shutil.copy2(src, tmp)
                        tmp.replace(dest)
                self._add_entry(track.id, folder, {**self.meta[track.id], "file": src.name},
                                owned=src.name not in existing)
            return True
        except DownloadCancelled:
            return False
        finally:
            with self._lock:
                self.current = None
                self._cancel = None
