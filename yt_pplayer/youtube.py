"""YouTube access via yt-dlp: playlists, tracks, stream resolution, SponsorBlock."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

import yt_dlp
from yt_dlp.cookies import extract_cookies_from_browser
from yt_dlp.postprocessor.metadataparser import MetadataParserPP

from . import browser, config

CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "yt-pplayer"

# Segments skipped inside a track. Intro/outro are left out on purpose: in DJ mixes
# those are usually music.
SPONSORBLOCK_CATEGORIES = ["sponsor", "selfpromo", "interaction", "music_offtopic"]

# What YouTube calls a playlist entry whose video was taken down or made private.
GONE_TITLES = ("[Private video]", "[Deleted video]", "[Unavailable video]")

# YouTube needs a JavaScript runtime to hand out streams, at least when logged in. yt-dlp only
# looks for deno by itself, and its config files don't apply here; it uses what's installed.
JS_RUNTIMES = ("deno", "node", "bun", "quickjs")


class NotLoggedIn(Exception):
    """YouTube rejected the browser cookies (logged out, or the session went stale)."""


def is_auth_error(e: Exception) -> bool:
    msg = str(e).lower()
    return any(s in msg for s in ("401", "unauthorized", "sign in", "login required", "authentication"))


@dataclass
class Playlist:
    id: str
    title: str
    url: str


@dataclass
class Track:
    id: str
    title: str
    channel: str = ""
    duration: float | None = None
    available: bool = True  # False: still in the playlist, but gone from YouTube


@dataclass
class Stream:
    url: str
    headers: dict[str, str]
    expires: float
    segments: list[tuple[float, float]] = field(default_factory=list)
    available_at: float = 0  # YouTube refuses the stream (403) until then, a few seconds at most


class YouTube:
    def __init__(self) -> None:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.browser = config.get("browser") or browser.detect()
        self._cookies = None
        self._cookie_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._local = threading.local()
        self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="ytdl")
        self._streams: dict[str, Future[Stream]] = {}

    # -- yt-dlp plumbing -------------------------------------------------

    def _cookiejar(self):
        # Decrypting browser cookies is slow; do it once and share the jar in memory
        # (nothing is written to disk).
        with self._cookie_lock:
            if self._cookies is None:
                self._cookies = self._read_cookies()
            return self._cookies

    def _read_cookies(self):
        try:
            return extract_cookies_from_browser(self.browser, None, keyring=config.get("keyring") or "GNOMEKEYRING")
        except FileNotFoundError as e:
            raise NotLoggedIn(str(e)) from e  # the browser was never used

    def reload_cookies(self) -> None:
        """Re-read the browser's cookies, e.g. after logging in again."""
        if not config.get("browser") and not browser.logged_in(self.browser):
            self.browser = browser.detect()  # the user may have logged in in another one
        fresh = self._read_cookies()
        with self._cookie_lock:
            if self._cookies is None:
                self._cookies = fresh
                return
            # Refill the shared jar in place: yt-dlp's request handlers keep a reference to it.
            self._cookies.clear()
            for cookie in fresh:
                self._cookies.set_cookie(cookie)

    def cookie_stamp(self) -> float:
        """Last change of the browser's cookie database (0 if unknown), to notice a login."""
        try:
            return browser.cookie_file(self.browser).stat().st_mtime
        except (AttributeError, OSError):
            return 0.0

    def open_login(self) -> None:
        """Open YouTube in the browser whose cookies we read, so the user can log in."""
        cmd = browser.command(self.browser) or "xdg-open"
        subprocess.Popen([cmd, "https://www.youtube.com/"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def _ydl(self, flat: bool) -> yt_dlp.YoutubeDL:
        key = "flat" if flat else "full"
        ydl = getattr(self._local, key, None)
        if ydl is None:
            opts = _base_options()
            if flat:
                opts["extract_flat"] = "in_playlist"
                # Fail on a half-received playlist instead of returning part of it: the
                # rest would look like tracks the user removed.
                opts["extractor_args"] = {"youtube": {"raise_incomplete_data": ["1"]}}
            else:
                opts["format"] = "bestaudio/best"
            ydl = yt_dlp.YoutubeDL(opts)
            ydl.__dict__["cookiejar"] = self._cookiejar()
            setattr(self._local, key, ydl)
        return ydl

    # -- playlists -------------------------------------------------------

    def cached_playlists(self) -> list[Playlist]:
        return [Playlist(**p) for p in _read_json(CACHE_DIR / "playlists.json", [])]

    def fetch_playlists(self) -> list[Playlist]:
        """Fetch the user's playlists. On an auth error, re-read the cookies and retry, also with
        the other browsers that have a login (unless one is set): an old login may have expired."""
        url = "https://www.youtube.com/feed/playlists"
        try:
            info = self._ydl(flat=True).extract_info(url, download=False)
        except Exception as e:
            if not is_auth_error(e):
                raise
            # The browser may have refreshed its session since we read the cookies.
            self.reload_cookies()
            info = self._retry_logins(url)
        result = []
        for e in info.get("entries") or []:
            url = e.get("url") or ""
            pid = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("list", [e.get("id")])[0]
            result.append(Playlist(id=pid, title=e.get("title") or pid, url=url))
        _write_json(CACHE_DIR / "playlists.json", [asdict(p) for p in result])
        return result

    def _retry_logins(self, url: str) -> dict:
        first = self.browser
        others = [] if config.get("browser") else [
            b for b in config.BROWSERS if b != first and browser.logged_in(b)]
        error: Exception | None = None
        for self.browser in (first, *others):
            try:
                if self.browser != first:
                    self.reload_cookies()
                return self._ydl(flat=True).extract_info(url, download=False)
            except Exception as e:
                if not isinstance(e, NotLoggedIn) and not is_auth_error(e):
                    raise
                error = error or e
        self.browser = first
        raise NotLoggedIn(str(error)) from error

    def known_tracks(self, playlist: Playlist) -> list[Track] | None:
        """The cached track list, or None if there is none (or it can't be read)."""
        data = _read_json(CACHE_DIR / f"pl_{playlist.id}.json", None)
        try:
            return None if data is None else [Track(**t) for t in data]
        except TypeError:
            return None

    def cached_tracks(self, playlist: Playlist) -> list[Track]:
        return self.known_tracks(playlist) or []

    def fetch_tracks(self, playlist: Playlist) -> list[Track]:
        """Fetch a playlist's tracks. Ones gone from YouTube are included with
        available=False, so a downloaded copy isn't mistaken for a removed track."""
        info = self._ydl(flat=True).extract_info(playlist.url, download=False)
        with self._cache_lock:
            cached = self.known_tracks(playlist) or []
            known = {t.id: t for t in cached}
            result = []
            for e in info.get("entries") or []:
                if not e or not e.get("id"):
                    continue
                title = e.get("title") or e["id"]
                if title in GONE_TITLES:
                    old = known.get(e["id"]) or Track(e["id"], title)
                    result.append(Track(old.id, old.title, old.channel, old.duration, available=False))
                    continue
                result.append(Track(
                    id=e["id"],
                    title=title,
                    channel=e.get("channel") or e.get("uploader") or "",
                    duration=e.get("duration"),
                ))
            # Suddenly empty is more likely a hiccup than a playlist cleared on purpose:
            # keep the list we know.
            if result or not cached:
                _write_json(CACHE_DIR / f"pl_{playlist.id}.json", [_track_dict(t) for t in result])
        return result

    def exists(self, track_id: str) -> bool:
        """True only if YouTube confirms the video is still there. False can also mean
        private, not embeddable, or no connection."""
        url = "https://www.youtube.com/oembed?" + urllib.parse.urlencode(
            {"format": "json", "url": f"https://www.youtube.com/watch?v={track_id}"})
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.status == 200
        except (OSError, ValueError):
            return False

    # -- streams ---------------------------------------------------------

    def stream(self, track_id: str) -> Future[Stream]:
        """Resolve (or return the in-flight/cached resolution of) a track's audio stream."""
        fut = self._streams.get(track_id)
        if fut is not None:
            if not fut.done():
                return fut
            if not fut.cancelled() and fut.exception() is None and fut.result().expires > time.time() + 60:
                return fut
        fut = self._pool.submit(self._resolve, track_id)
        self._streams[track_id] = fut
        return fut

    def forget_stream(self, track_id: str) -> None:
        """Drop a stream that turned out not to play, so the next try resolves it again."""
        self._streams.pop(track_id, None)

    def cancel_queued(self, keep: str) -> None:
        """Drop resolutions that haven't started yet (tracks skipped past), except keep."""
        for track_id, fut in list(self._streams.items()):
            if track_id != keep and fut.cancel():
                del self._streams[track_id]

    def _resolve(self, track_id: str) -> Stream:
        info = self._ydl(flat=False).extract_info(f"https://www.youtube.com/watch?v={track_id}", download=False)
        url = info["url"]
        expire = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("expire", [0])[0]
        return Stream(
            url=url,
            headers=info.get("http_headers") or {},
            expires=float(expire) or time.time() + 3600,
            segments=sponsorblock(track_id),
            available_at=info.get("available_at") or 0,
        )

    def download(self, track_id: str, dest: Path, name: str, fmt: str, progress) -> Path:
        """Download a track's audio to dest/<name>.<ext>, with title/artist tags.

        fmt: "original" (as YouTube serves it), "m4a", "webm" or "mp3" (re-encoded).
        progress is a yt-dlp progress hook; raising DownloadCancelled in it aborts.
        """
        formats = {"m4a": "bestaudio[ext=m4a]/bestaudio", "webm": "bestaudio[ext=webm]/bestaudio"}
        postprocessors = []
        if fmt in ("m4a", "mp3"):
            # Converts only when needed: an m4a download is kept as it is.
            postprocessors.append({"key": "FFmpegExtractAudio", "preferredcodec": fmt,
                                   "preferredquality": "192"})
        postprocessors += [
            # "Artist - Title" uploads: tag artist and title separately instead of the
            # channel as artist (YouTube Music tracks already carry proper tags).
            {"key": "MetadataParser", "when": "pre_process",
             "actions": [(MetadataParserPP.interpretter, "title", r"(?P<artist>.+?) - (?P<title>.+)")]},
            {"key": "FFmpegMetadata", "add_metadata": True},
        ]
        opts = {
            **_base_options(),
            "format": formats.get(fmt, "bestaudio/best"),
            "outtmpl": str(dest / (name.replace("%", "%%") + ".%(ext)s")),
            "continuedl": False, "progress_hooks": [progress], "postprocessors": postprocessors,
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.__dict__["cookiejar"] = self._cookiejar()
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={track_id}", download=True)
        return Path(info["requested_downloads"][0]["filepath"])

    def has_cached_tracks(self, playlist: Playlist) -> bool:
        return self.known_tracks(playlist) is not None

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def sponsorblock(track_id: str) -> list[tuple[float, float]]:
    query = urllib.parse.urlencode({"videoID": track_id, "categories": json.dumps(SPONSORBLOCK_CATEGORIES)})
    try:
        with urllib.request.urlopen(f"https://sponsor.ajay.app/api/skipSegments?{query}", timeout=4) as r:
            data = json.load(r)
    except Exception:
        return []  # 404 = no segments; network errors are not worth failing playback over
    return sorted((float(s["segment"][0]), float(s["segment"][1])) for s in data if s.get("actionType") == "skip")


def _base_options() -> dict:
    return {"quiet": True, "no_warnings": True, "noprogress": True, "logger": _SilentLogger(),
            "js_runtimes": {name: {} for name in JS_RUNTIMES}}


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data) -> None:
    # A temporary file of its own per write: threads may write the same path at once.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.stem, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data))
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _track_dict(track: Track) -> dict:
    d = asdict(track)
    if track.available:
        del d["available"]
    return d


class _SilentLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass
