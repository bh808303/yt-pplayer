import asyncio
import json
import os
import signal
import subprocess
import sys
import time
import unittest
import wave
from concurrent.futures import Future
from pathlib import Path
from unittest import mock

from yt_pplayer import app as app_module
from yt_pplayer.app import YtPPlayer, single_instance
from yt_pplayer.player import Mpv
from yt_pplayer.youtube import Playlist, Stream, Track

HOME = Path(os.environ["HOME"])


def sound(name: str, seconds: float) -> str:
    path = HOME / f"{name}.wav"
    if path.exists():
        return str(path)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * int(8000 * seconds))
    return str(path)


async def until(condition, timeout=8):
    for _ in range(int(timeout / 0.02)):
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


class MpvTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events, self.exits = [], []
        self.mpv = Mpv(self.events.append, lambda: self.exits.append(1))
        await self.mpv.start()

    async def asyncTearDown(self):
        await self.mpv.stop()

    def ended(self):
        return [(e["reason"], e["playlist_entry_id"]) for e in self.events if e["event"] == "end-file"]

    async def test_end_of_track_despite_keep_open(self):
        self.assertTrue(await self.mpv.play(sound("short", .3), {}, "t"))
        await until(self.ended)
        self.assertEqual(self.ended(), [("eof", self.mpv.entry)])

    async def test_error_event_names_the_entry(self):
        await self.mpv.play("/nonexistent.wav", {}, "t")
        await until(self.ended)
        self.assertEqual(self.ended(), [("error", self.mpv.entry)])

    async def test_cancelled_commands_do_not_break_the_reader(self):
        for _ in range(50):
            task = asyncio.create_task(self.mpv.command("get_property", "volume"))
            await asyncio.sleep(0)
            task.cancel()
        self.assertIsNotNone(await self.mpv.command("get_property", "volume"))
        self.assertEqual(self.mpv._pending, {})

    async def test_mpv_killed_and_restarted(self):
        self.mpv._proc.send_signal(signal.SIGKILL)
        await until(lambda: self.exits)
        self.assertFalse(self.mpv.running)
        self.assertIsNone(await self.mpv.command("cycle", "pause"))
        self.assertFalse(await self.mpv.play("x", {}, "t"))
        await self.mpv.start()
        self.assertTrue(await self.mpv.play(sound("long", 5), {}, "t"))

    async def test_stop_is_not_an_unexpected_exit(self):
        await self.mpv.stop()
        await asyncio.sleep(.1)
        self.assertEqual(self.exits, [])


class FakeYouTube:
    browser = "chrome"

    def __init__(self):
        self.urls, self.slow, self.forgotten = {}, {}, []

    def stream(self, track_id):
        if track_id in self.slow:
            return self.slow[track_id]
        f = Future()
        f.set_result(Stream(self.urls.get(track_id) or sound("long", 30), {}, 9e12))
        return f

    def forget_stream(self, track_id): self.forgotten.append(track_id)
    def cancel_queued(self, keep): pass
    def cached_playlists(self): return []
    def fetch_playlists(self): return []
    def cached_tracks(self, p): return []
    def known_tracks(self, p): return None
    def fetch_tracks(self, p): return []
    def cookie_stamp(self): return 0.0
    def shutdown(self): pass


class AppTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app_module.SESSION_FILE.unlink(missing_ok=True)
        app_module.SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        self.yt = FakeYouTube()
        with mock.patch.object(app_module, "YouTube", lambda: self.yt):
            self.app = YtPPlayer()
        self.context = self.app.run_test()
        self.pilot = await self.context.__aenter__()
        await until(lambda: self.app.mpv.running and self.app.offline)

    async def asyncTearDown(self):
        await self.app.action_quit()
        await self.context.__aexit__(None, None, None)

    def show(self, name, count, title=None):
        self.app.shown = Playlist(name, title or name, "url")
        self.app.show_tracks([Track(f"{name}{i}", f"{name} {i}") for i in range(count)])

    async def playing(self, index):
        await until(lambda: self.app.current == index and self.app.mpv.entry and not self.app.loading)

    async def test_previous_after_switching_playlists(self):
        self.show("big", 50)
        self.app.start_queue(40)
        await self.playing(40)
        self.show("small", 5)
        self.app.start_queue(0)
        await self.playing(0)
        self.assertEqual(self.app.history, [])
        self.app.time_pos = 0
        await self.app.action_prev()
        await self.playing(4)

    async def test_unplayable_stream_is_skipped(self):
        self.yt.urls["p0"] = "http://127.0.0.1:9/x"
        self.show("p", 3)
        self.app.start_queue(0)
        await self.playing(1)
        self.assertEqual(self.yt.forgotten, ["p0"])
        self.assertEqual(self.app.errors_in_row, 0)

    async def test_gives_up_and_space_retries(self):
        self.yt.urls = {f"p{i}": "/nonexistent" for i in range(9)}
        self.show("p", 9)
        self.app.start_queue(0)
        await until(lambda: self.app.stopped)
        self.assertEqual(self.app.current, 4)
        self.yt.urls = {}
        await self.app.action_pause()
        await self.playing(4)

    async def test_track_ending_while_next_is_resolved(self):
        self.yt.slow["p5"] = slow = Future()
        self.show("p", 9)
        self.app.start_queue(0)
        await self.playing(0)
        old = self.app.mpv.entry
        self.app.start_queue(5)
        await asyncio.sleep(.05)
        self.app.on_mpv_event({"event": "end-file", "reason": "eof", "playlist_entry_id": old})
        self.assertEqual(self.app.current, 5)
        slow.set_result(Stream(sound("long", 30), {}, 9e12))
        await self.playing(5)

    async def test_advances_at_the_end(self):
        self.yt.urls["p0"] = sound("half", .5)
        self.show("p", 3)
        self.app.start_queue(0)
        await self.playing(1)

    async def test_skipping_quickly(self):
        self.show("p", 30)
        self.app.start_queue(0)
        for _ in range(12):
            self.app.action_next()
            await asyncio.sleep(0.005)
        await self.playing(12)
        await self.app.action_volume(-10)
        await until(lambda: self.app.volume == 90)

    async def test_waits_until_the_stream_is_available(self):
        self.yt.slow["p0"] = ready = Future()
        ready.set_result(Stream(sound("long", 30), {}, 9e12, available_at=time.time() + 1))
        self.show("p", 3)
        self.app.start_queue(0)
        await asyncio.sleep(.6)
        self.assertIsNone(self.app.mpv.entry)
        await self.playing(0)

    async def test_same_track_twice_while_resolving(self):
        self.yt.slow["p2"] = slow = Future()
        self.show("p", 5)
        self.app.start_queue(2)
        await asyncio.sleep(.05)
        self.app.start_queue(2)
        await asyncio.sleep(.05)
        self.assertFalse(slow.cancelled())
        slow.set_result(Stream(sound("long", 30), {}, 9e12))
        await self.playing(2)

    async def test_mpv_killed(self):
        self.show("p", 3)
        self.app.start_queue(1)
        await self.playing(1)
        await self.app.action_volume(-30)
        await until(lambda: self.app.volume == 70)
        self.app.mpv._proc.kill()
        await until(lambda: self.app.stopped)
        await self.app.action_mute()
        await self.app.action_seek(10)
        await self.app.action_normalize()
        await self.pilot.press("space")
        await self.playing(1)
        await until(lambda: self.app.volume == 70)

    async def test_brackets_in_titles(self):
        for title in ("a [/b] c", "Mix [Official]", "[bold]x", "back\\slash [b]", "[red", "50% [x=1]"):
            with self.subTest(title):
                self.show("p", 1, title)
                await self.pilot.pause()
                table = self.app.query_one("#tracks")
                self.assertEqual(table._border_title.plain if hasattr(table._border_title, "plain")
                                 else str(table._border_title), title)
        self.yt.urls["p0"] = "/nonexistent"
        self.app.tracks[0].title = "x [/b] y"
        self.app.start_queue(0)
        await until(lambda: self.app.stopped)
        await self.pilot.pause()

    async def test_gone_tracks_are_hidden_without_a_copy(self):
        gone = Track("g", "Gone", available=False)
        self.assertEqual(self.app.playable([gone]), [])
        with mock.patch.object(self.app.offline, "local", lambda _id: (Path("x"), [])):
            self.assertEqual(self.app.playable([gone]), [gone])


class SingleInstanceTest(unittest.TestCase):
    def test_lock(self):
        lock = single_instance(0)
        self.assertIsNone(single_instance(0.2))
        lock.close()
        again = single_instance(0)
        self.assertIsNotNone(again)
        again.close()


class ToggleTest(unittest.TestCase):
    """The launcher script, with stand-ins for hyprctl and the terminal launcher."""

    def setUp(self):
        self.dir = HOME / self._testMethodName
        self.bin = self.dir / "bin"
        self.bin.mkdir(parents=True)
        self.script = Path(__file__).parent.parent / "omarchy/yt-pplayer-toggle"
        for tool in ("bash", "flock", "sleep", "jq", "cat", "cp"):
            os.symlink(f"/usr/bin/{tool}", self.bin / tool)
        self.stub("hyprctl", f'[ "$1" = clients ] && {{ cat {self.dir}/clients; exit; }}; '
                  f'[ "$1" = activeworkspace ] && {{ cat {self.dir}/active; exit; }}; echo "$2" >>{self.dir}/log')
        self.stub("omarchy-launch-tui", f'echo launch >>{self.dir}/log; sleep .5; '
                  f"cp {self.dir}/opened {self.dir}/clients")
        (self.dir / "clients").write_text("[]")
        self.window("2", "opened")
        (self.dir / "active").write_text('{"id": 2, "name": "2"}')

    def window(self, workspace, file="clients"):
        (self.dir / file).write_text(json.dumps(
            [{"class": "org.omarchy.yt-pplayer", "address": "0xabc", "workspace": {"name": workspace}}]))

    def stub(self, name, body):
        (self.bin / name).write_text(f"#!/usr/bin/bash\n{body}\n")
        (self.bin / name).chmod(0o755)

    def press(self):
        return subprocess.Popen([str(self.script)], stderr=subprocess.PIPE,
                                env={"PATH": str(self.bin), "XDG_RUNTIME_DIR": str(self.dir)})

    def log(self):
        path = self.dir / "log"
        return path.read_text() if path.exists() else ""

    def test_pressed_twice(self):
        presses = [self.press(), self.press(), self.press()]
        for p in presses:
            p.communicate(timeout=10)
        self.assertEqual(self.log(), "launch\n")
        self.press().communicate(timeout=10)
        self.assertIn('workspace = "special:music", follow = false, window = "address:0xabc"', self.log())

    def test_shows_on_the_current_workspace(self):
        # Hidden, minimized to the dock, or left on another workspace.
        for workspace in ("special:music", "special:minimized", "5"):
            (self.dir / "log").unlink(missing_ok=True)
            self.window(workspace)
            self.press().communicate(timeout=10)
            move, focus = self.log().splitlines()
            self.assertIn('workspace = "2"', move)
            self.assertIn('hl.dsp.focus({ window = "address:0xabc" })', focus)

    def test_named_workspace(self):
        (self.dir / "active").write_text('{"id": -1337, "name": "my mail"}')
        self.window("special:music")
        self.press().communicate(timeout=10)
        self.assertIn('workspace = "name:my mail"', self.log())
        (self.dir / "log").unlink()
        self.window("my mail")
        self.press().communicate(timeout=10)
        self.assertIn('workspace = "special:music"', self.log())

    def test_old_window_rule(self):
        self.window("special:music", "opened")
        self.press().communicate(timeout=10)
        self.assertIn('workspace = "2"', self.log())

    def test_without_jq_or_hyprctl(self):
        (self.bin / "jq").unlink()
        p = self.press()
        self.assertIn(b"jq is not installed", p.communicate(timeout=10)[1])
        self.assertEqual((p.returncode, self.log()), (1, ""))
        os.symlink("/usr/bin/jq", self.bin / "jq")
        self.stub("hyprctl", "exit 1")
        p = self.press()
        p.communicate(timeout=10)
        self.assertEqual((p.returncode, self.log()), (1, ""))


if __name__ == "__main__":
    unittest.main()
