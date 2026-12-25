"""Continuing where you stopped, and media keys."""

import asyncio
import json
import shutil
import subprocess
import unittest
from unittest import mock

from jeepney import DBusAddress, MessageType, Properties, new_method_call
from jeepney.io.asyncio import open_dbus_router

from yt_pplayer import app as app_module
from yt_pplayer.app import YtPPlayer
from yt_pplayer.mpris import BUS_NAME, PATH, PLAYER, ROOT, track_path
from yt_pplayer.youtube import Playlist, Track

from .test_app import FakeYouTube, until

PLAYLISTS = [Playlist("one", "One", "u"), Playlist("two", "Two", "u")]
TRACKS = {p.id: [Track(f"{p.id}-{i}", f"Song {i}", "Band", 30) for i in range(5)] for p in PLAYLISTS}


class YT(FakeYouTube):
    def cached_playlists(self): return PLAYLISTS
    def fetch_playlists(self): return PLAYLISTS
    def cached_tracks(self, p): return TRACKS[p.id]
    def fetch_tracks(self, p): return TRACKS[p.id]


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = None
        app_module.SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        app_module.SESSION_FILE.unlink(missing_ok=True)

    async def asyncTearDown(self):
        await self.close()
        app_module.SESSION_FILE.unlink(missing_ok=True)

    async def open(self):
        with mock.patch.object(app_module, "YouTube", YT):
            self.app = YtPPlayer()
        self.context = self.app.run_test()
        self.pilot = await self.context.__aenter__()
        await until(lambda: self.app.mpv.running and self.app.offline)
        await self.pilot.pause(.2)

    async def close(self):
        if self.app:
            await self.app.action_quit()
            await self.context.__aexit__(None, None, None)
            self.app = None

    async def play(self, playlist, index):
        self.app.open_playlist(playlist)
        await until(lambda: self.app.shown is playlist and self.app.tracks)
        self.app.start_queue(index)
        await self.playing(index)

    async def playing(self, index):
        await until(lambda: self.app.current == index and self.app.mpv.entry and not self.app.loading
                    and self.app.time_pos is not None)

    def session(self, **values):
        app_module.SESSION_FILE.write_text(json.dumps(values))


class SessionTest(Base):
    async def test_continues_at_the_same_place(self):
        await self.open()
        await self.play(PLAYLISTS[1], 3)
        await self.app.action_volume(-35)
        self.app.action_shuffle()
        await self.app.action_normalize()
        await self.app.mpv.command("seek", 12, "absolute")
        await until(lambda: self.app.time_pos >= 12 and self.app.volume == 65)
        await self.close()

        await self.open()
        self.assertEqual((self.app.shown.id, self.app.current, self.app.volume, self.app.shuffle, self.app.normalize),
                         ("two", 3, 65, True, False))
        self.assertGreaterEqual(self.app.time_pos, 12)
        self.assertEqual(self.app.media_state().status, "Paused")
        self.assertIsNone(self.app.mpv.entry)  # nothing plays by itself
        self.assertEqual(self.app.query_one("#tracks").cursor_row, 3)
        self.assertEqual(self.app.query_one("#playlists").highlighted, 1)
        self.assertEqual(await self.app.mpv.command("get_property", "volume"), 65)
        await self.pilot.press("space")
        await self.playing(3)
        self.assertTrue(12 <= self.app.time_pos < 20, self.app.time_pos)
        entry = self.app.mpv.entry
        self.app.action_next()  # and the next track starts at its beginning
        await until(lambda: self.app.mpv.entry not in (entry, None))
        await self.playing(self.app.current)
        self.assertLess(self.app.time_pos, 5)

    async def test_quitting_again_without_playing_keeps_the_place(self):
        self.session(volume=80, playlist="two", track="two-2", position=9)
        for _ in range(2):
            await self.open()
            self.assertEqual((self.app.current, self.app.time_pos), (2, 9))
            await self.close()

    async def test_random_and_next_after_a_restart(self):
        self.session(playlist="one", track="one-1", position=9)
        await self.open()
        await self.pilot.press("n")
        await self.playing(2)
        self.assertLess(self.app.time_pos, 5)
        await self.close()
        self.session(playlist="one", track="one-1", position=9)
        await self.open()
        await self.pilot.press("r")
        await until(lambda: self.app.current != 1)
        await self.playing(self.app.current)

    async def test_almost_finished_track_starts_over(self):
        self.session(playlist="one", track="one-1", position=28)
        await self.open()
        self.assertEqual((self.app.current, self.app.resume_at), (1, 0))

    async def test_gone_or_damaged(self):
        for text in ('{"playlist": "x", "track": "y"}', '{"playlist": "one", "track": "y", "position": "z"}',
                     '{"volume": "loud", "playlist": []}', "[1]", "{", ""):
            with self.subTest(text):
                app_module.SESSION_FILE.write_text(text)
                await self.open()
                self.assertIsNone(self.app.current)
                await self.play(PLAYLISTS[0], 0)
                await self.close()

    async def test_unknown_theme(self):
        with mock.patch.dict("os.environ", YT_PPLAYER_THEME="no-such-theme"):
            await self.open()
            self.assertTrue(self.app.mpv.running)


@unittest.skipUnless(shutil.which("dbus-daemon"), "needs dbus-daemon")
class MediaKeysTest(Base):
    """Talks to the player as a desktop does, over a private bus."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address"],
                                    stdout=subprocess.PIPE, text=True)
        address = self.bus.stdout.readline().strip()
        patch = mock.patch.dict("os.environ", DBUS_SESSION_BUS_ADDRESS=address)
        patch.start()
        self.addCleanup(patch.stop)
        self.router_context = open_dbus_router()
        self.router = await self.router_context.__aenter__()
        await self.open()
        self.player = DBusAddress(PATH, BUS_NAME, PLAYER)

    async def asyncTearDown(self):
        await super().asyncTearDown()
        try:
            await self.router_context.__aexit__(None, None, None)
        except (EOFError, OSError):
            pass  # the test stopped the bus
        self.bus.kill()
        self.bus.wait()
        self.bus.stdout.close()

    async def call(self, method, signature=None, *body):
        return await self.request(new_method_call(self.player, method, signature, body))

    async def request(self, message):
        return await asyncio.wait_for(self.router.send_and_get_reply(message), 5)

    async def get(self, name):
        return (await self.request(Properties(self.player).get(name))).body[0][1]

    async def test_keys(self):
        await self.call("Next")  # nothing opened yet: must not break anything
        self.assertEqual(await self.get("PlaybackStatus"), "Stopped")
        await self.play(PLAYLISTS[0], 1)
        self.assertEqual(await self.get("PlaybackStatus"), "Playing")
        await self.call("Next")
        await self.playing(2)
        await self.call("Previous")
        await self.playing(1)
        await self.call("PlayPause")
        await until(lambda: self.app.paused)
        self.assertEqual(await self.get("PlaybackStatus"), "Paused")
        await self.call("Pause")  # already paused: stays that way
        await asyncio.sleep(.1)
        self.assertTrue(self.app.paused)
        await self.call("Play")
        await until(lambda: not self.app.paused)

    async def test_what_is_playing(self):
        await self.play(PLAYLISTS[0], 2)
        data = await self.get("Metadata")
        self.assertEqual((data["xesam:title"][1], data["xesam:artist"][1], data["mpris:length"][1]),
                         ("Song 2", ["Band"], 30_000_000))
        root = DBusAddress(PATH, BUS_NAME, ROOT)
        reply = await self.request(Properties(root).get_all())
        self.assertEqual(reply.body[0]["DesktopEntry"][1], "org.omarchy.yt-pplayer")

    async def test_seek_volume_shuffle(self):
        await self.play(PLAYLISTS[0], 0)
        await self.call("SetPosition", "ox", track_path("one-0"), 20_000_000)
        await until(lambda: self.app.time_pos >= 20)
        await self.call("SetPosition", "ox", track_path("one-4"), 1_000_000)  # another track: ignored
        await self.call("Seek", "x", -5_000_000)
        await until(lambda: 14 < self.app.time_pos < 18)
        await self.request(Properties(self.player).set("Volume", "d", 0.4))
        await until(lambda: self.app.volume == 40)
        await self.request(Properties(self.player).set("Shuffle", "b", True))
        self.assertTrue(self.app.shuffle)
        await self.request(Properties(self.player).set("Shuffle", "b", True))
        self.assertTrue(self.app.shuffle)

    async def test_changes_are_announced(self):
        # Other clients see signals only after asking for them, so listen with dbus-monitor.
        monitor = await asyncio.create_subprocess_exec(
            "dbus-monitor", "--session", f"sender='{BUS_NAME}'", stdout=asyncio.subprocess.PIPE)
        await asyncio.sleep(.5)
        await self.play(PLAYLISTS[0], 0)
        await self.app.mpv.command("seek", 15, "absolute")
        await until(lambda: self.app.time_pos >= 15)
        await asyncio.sleep(.2)
        monitor.terminate()
        output = (await monitor.stdout.read()).decode()
        await monitor.wait()
        self.assertIn("PropertiesChanged", output)
        self.assertIn('string "Song 0"', output)
        self.assertIn("member=Seeked", output)
        self.assertLess(output.count("PropertiesChanged"), 15)  # not one per time update

    async def test_unknown_requests_get_an_error(self):
        for message in (new_method_call(self.player, "Dance"), Properties(self.player).get("Nope"),
                        new_method_call(self.player, "Seek"), Properties(self.player).set("Metadata", "s", "x")):
            reply = await self.request(message)
            self.assertEqual(reply.header.message_type, MessageType.error)
        self.assertEqual(await self.get("PlaybackStatus"), "Stopped")

    async def test_music_plays_on_without_the_bus(self):
        await self.play(PLAYLISTS[0], 0)
        self.bus.kill()
        await asyncio.sleep(.3)
        self.app.action_next()
        await self.playing(1)

    async def test_quit(self):
        await self.request(new_method_call(DBusAddress(PATH, BUS_NAME, ROOT), "Quit"))
        await until(lambda: not self.app.mpv.running)
