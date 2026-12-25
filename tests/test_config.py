"""The settings file, finding the browser, and the command line."""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from yt_pplayer import app, browser, config, offline
from yt_pplayer.youtube import NotLoggedIn, YouTube

REPO = Path(__file__).parent.parent


class ConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "config.toml"
        self.addCleanup(config._file.clear)
        env = {k: v for k, v in os.environ.items() if not k.startswith("YT_PPLAYER_")}
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def load(self, text):
        self.file.write_text(text)
        config.load(self.file)

    def test_values_are_used(self):
        self.load('browser = "chrome"\nloudness = -18\noffline_dir = "~/x"\noffline_format = "mp3"\ntheme = "nord"')
        self.assertEqual(YouTube().browser, "chrome")
        self.assertEqual(app.loudness_target(), -18)
        self.assertEqual(offline.offline_dir(), Path.home() / "x")
        self.assertEqual(offline.offline_format(), "mp3")
        self.load('loudness = "off"')
        self.assertIsNone(app.loudness_target())
        self.assertIsNone(config.get("theme"))

    def test_environment_goes_first(self):
        self.load('browser = "chrome"')
        with mock.patch.dict(os.environ, YT_PPLAYER_BROWSER="firefox"):
            self.assertEqual(config.get("browser"), "firefox")
        with mock.patch.dict(os.environ, YT_PPLAYER_BROWSER=""):
            self.assertEqual(config.get("browser"), "chrome")

    def test_no_file(self):
        config.load(self.file)
        self.assertEqual([config.get(n) for n in config.NAMES], [None] * len(config.NAMES))
        self.assertEqual(app.loudness_target(), -14)

    def test_mistakes_are_named(self):
        for text, expected in (("browser = chrome", "Can't read"), ('brwser = "chrome"', "unknown setting “brwser”"),
                               ('browser = "netscape"', "can't be “netscape”"), ("offline_dir = 3", "in quotes"),
                               ("loudness = true", "loudness must be"), ('loudness = "loud"', "loudness must be"),
                               ('[browser]\nname = "chrome"', "in quotes")):
            with self.subTest(text), self.assertRaisesRegex(config.ConfigError, expected):
                self.load(text)


class BrowserTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(os.environ["HOME"])
        self.config = Path(os.environ["XDG_CONFIG_HOME"])
        self.addCleanup(shutil.rmtree, self.config, True)
        self.addCleanup(shutil.rmtree, self.home / ".mozilla", True)
        patch = mock.patch.object(browser.shutil, "which", lambda c: c if c in self.installed else None)
        patch.start()
        self.addCleanup(patch.stop)
        self.installed = ["chromium", "google-chrome-stable", "firefox"]

    def cookies(self, path, name, table="cookies", host="host_key", domain=".youtube.com", age=0):
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path)
        db.execute(f"CREATE TABLE {table} ({host}, name)")
        db.execute(f"INSERT INTO {table} VALUES (?, ?)", (domain, name))
        db.commit()
        db.close()
        os.utime(path, (1e9 - age, 1e9 - age))

    def test_the_one_with_a_login(self):
        self.cookies(self.config / "chromium/Default/Cookies", "PREF")
        self.cookies(self.config / "google-chrome/Default/Cookies", "LOGIN_INFO")
        self.assertEqual(browser.detect(), "chrome")

    def test_firefox(self):
        self.cookies(self.home / ".mozilla/firefox/a.default/cookies.sqlite", "LOGIN_INFO", "moz_cookies", "host")
        self.assertEqual(browser.detect(), "firefox")

    def test_last_used_profile_counts(self):
        self.cookies(self.config / "chromium/Default/Cookies", "LOGIN_INFO", age=100)
        self.cookies(self.config / "chromium/Profile 1/Network/Cookies", "PREF")
        self.assertFalse(browser.logged_in("chromium"))

    def test_other_sites_do_not_count(self):
        self.cookies(self.config / "chromium/Default/Cookies", "LOGIN_INFO", domain=".example.com")
        self.assertFalse(browser.logged_in("chromium"))

    def test_nobody_logged_in(self):
        self.assertEqual(browser.detect(), "chromium")
        self.installed = ["firefox"]
        self.assertEqual(browser.detect(), "firefox")
        self.installed = []
        self.assertEqual(browser.detect(), "chromium")

    def test_broken_database(self):
        path = self.config / "chromium/Default/Cookies"
        path.parent.mkdir(parents=True)
        path.write_text("not a database, but long enough to be looked at" * 20)
        self.assertFalse(browser.logged_in("chromium"))

    def test_never_used_browser_means_not_logged_in(self):
        with self.assertRaises(NotLoggedIn):
            YouTube().fetch_playlists()

    def test_expired_login_tries_the_next_browser(self):
        for name in ("chromium", "google-chrome"):
            self.cookies(self.config / name / "Default/Cookies", "LOGIN_INFO")
        yt = YouTube()
        valid = {"chrome"}
        class Ydl:
            def extract_info(self, url, download):
                if yt.browser not in valid:
                    raise RuntimeError("Sign in to continue")
                return {"entries": [{"url": "https://x/?list=PL1", "title": "Mine"}]}
        with mock.patch("yt_pplayer.youtube.extract_cookies_from_browser", return_value=[]), \
                mock.patch.object(yt, "_ydl", lambda flat: Ydl()):
            self.assertEqual(yt.browser, "chromium")
            self.assertEqual([p.title for p in yt.fetch_playlists()], ["Mine"])
            self.assertEqual(yt.browser, "chrome")
            yt.reload_cookies()  # ctrl+r stays with the one that works
            self.assertEqual(yt.browser, "chrome")
            valid.clear()
            with self.assertRaises(NotLoggedIn):
                yt.fetch_playlists()
            valid.add("chromium")  # a browser that was set is the only one used
            with mock.patch.dict(os.environ, YT_PPLAYER_BROWSER="chrome"):
                yt.browser = "chrome"
                with self.assertRaises(NotLoggedIn):
                    yt.fetch_playlists()

    def test_login_in_another_browser_is_picked_up(self):
        yt = YouTube()
        self.assertEqual(yt.browser, "chromium")
        self.cookies(self.config / "google-chrome/Default/Cookies", "LOGIN_INFO")
        with mock.patch("yt_pplayer.youtube.extract_cookies_from_browser", return_value=[]) as extract:
            yt.reload_cookies()
        self.assertEqual((yt.browser, extract.call_args[0][0]), ("chrome", "chrome"))


class CommandLineTest(unittest.TestCase):
    def run_it(self, *args, **env):
        return subprocess.run([sys.executable, "-m", "yt_pplayer", *args], cwd=REPO, capture_output=True, text=True,
                              env={**os.environ, "PATH": "/nonexistent", **env}, timeout=20)

    def test_help_and_version(self):
        self.assertIn("config.toml", self.run_it("--help").stdout)
        self.assertRegex(self.run_it("--version").stdout, r"^yt-pplayer \S+")
        self.assertEqual(self.run_it("--nonsense").returncode, 2)

    def test_mistake_in_the_settings_stops_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "yt-pplayer").mkdir()
            (Path(tmp) / "yt-pplayer/config.toml").write_text('browser = "netscape"')
            p = self.run_it(XDG_CONFIG_HOME=tmp)
        self.assertEqual(p.returncode, 1)
        self.assertIn("netscape", p.stderr)
