"""Which browser to read the YouTube login from."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path

from yt_dlp.cookies import _firefox_browser_dirs, _get_chromium_based_browser_settings

from .config import BROWSERS

# Commands that open each browser, tried in order.
COMMANDS = {
    "brave": ["brave", "brave-browser"],
    "chrome": ["google-chrome-stable", "google-chrome"],
    "chromium": ["chromium"],
    "edge": ["microsoft-edge-stable", "microsoft-edge"],
    "firefox": ["firefox"],
    "opera": ["opera"],
    "vivaldi": ["vivaldi-stable", "vivaldi"],
}
LOGIN_COOKIE = "LOGIN_INFO"  # YouTube sets it only for a logged-in user


def command(browser: str) -> str | None:
    return next((c for c in COMMANDS.get(browser, []) if shutil.which(c)), None)


def cookie_file(browser: str) -> Path | None:
    """The browser's cookie database; of the last used profile if there are more, as yt-dlp does."""
    try:
        if browser == "firefox":
            files = [f for d in _firefox_browser_dirs() for pattern in ("*/", "Profiles/*/")
                     for f in Path(d).glob(pattern + "cookies.sqlite")]
        else:
            root = Path(_get_chromium_based_browser_settings(browser)["browser_dir"])
            files = [f for pattern in ("Cookies", "Network/Cookies", "*/Cookies", "*/Network/Cookies")
                     for f in root.glob(pattern)]
        return max(files, key=lambda f: f.stat().st_mtime, default=None)
    except Exception:
        return None  # yt-dlp changed, or a file just went away


def logged_in(browser: str) -> bool:
    """Whether the browser has a YouTube login. Only looks at cookie names, not at their values."""
    source = cookie_file(browser)
    if source is None:
        return False
    table, host = ("moz_cookies", "host") if browser == "firefox" else ("cookies", "host_key")
    try:
        # A copy, as a running browser keeps its database locked.
        with tempfile.TemporaryDirectory(prefix="yt-pplayer-") as tmp:
            copy = Path(tmp) / "cookies"
            shutil.copyfile(source, copy)
            wal = source.with_name(source.name + "-wal")
            if wal.exists():
                shutil.copyfile(wal, copy.with_name("cookies-wal"))
            db = sqlite3.connect(copy)
            try:
                return db.execute(f"SELECT 1 FROM {table} WHERE name = ? AND {host} LIKE '%youtube.com' LIMIT 1",
                                  (LOGIN_COOKIE,)).fetchone() is not None
            finally:
                db.close()
    except (OSError, sqlite3.Error):
        return False


def detect() -> str:
    """The first browser with a YouTube login, else the first one installed."""
    for found in (logged_in, command):
        for browser in BROWSERS:
            if found(browser):
                return browser
    return BROWSERS[0]
