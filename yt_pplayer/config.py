"""Settings from ~/.config/yt-pplayer/config.toml. A YT_PPLAYER_* environment variable
(e.g. YT_PPLAYER_BROWSER for browser) goes before the file."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

CONFIG_FILE = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "yt-pplayer/config.toml"

BROWSERS = ("chromium", "chrome", "brave", "edge", "firefox", "opera", "vivaldi")
FORMATS = ("original", "m4a", "webm", "mp3")
NAMES = ("browser", "keyring", "loudness", "theme", "offline_dir", "offline_format")
CHOICES = {"browser": BROWSERS, "offline_format": FORMATS}

_file: dict[str, str] = {}


class ConfigError(Exception):
    """The settings file has a mistake; the message says what and where."""


def load(path: Path = CONFIG_FILE) -> None:
    """Read the settings file, if there is one. Raises ConfigError on any mistake: carrying on
    with a default could, for example, download to the wrong disk."""
    _file.clear()
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        raise ConfigError(f"Can't read {path}: {e}") from e
    values = {name: _check(path, name, value) for name, value in data.items()}
    _file.update(values)


def _check(path: Path, name: str, value) -> str:
    if name not in NAMES:
        raise ConfigError(f"{path}: unknown setting “{name}”. Settings are: {', '.join(NAMES)}.")
    if name == "loudness":
        if value != "off" and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ConfigError(f'{path}: loudness must be a number, such as -14, or "off".')
    elif not isinstance(value, str):
        raise ConfigError(f'{path}: {name} must be text in quotes: {name} = "…".')
    elif name in CHOICES and value not in CHOICES[name]:
        raise ConfigError(f"{path}: {name} can't be “{value}”. Choose from: {', '.join(CHOICES[name])}.")
    return str(value)


def get(name: str) -> str | None:
    """A setting's value, or None if it isn't set."""
    return os.environ.get(f"YT_PPLAYER_{name.upper()}") or _file.get(name) or None
