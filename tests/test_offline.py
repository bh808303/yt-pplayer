import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from yt_pplayer import offline, youtube
from yt_pplayer.offline import INDEX, PARTIAL, Offline, file_name, safe_name
from yt_pplayer.youtube import Playlist, Track


def tid(n) -> str:
    return f"vid{n:08d}"


def tracks(*ns) -> list[Track]:
    return [Track(tid(n), f"Song {n}", "Chan", 10) for n in ns]


class FakeYouTube:
    def __init__(self):
        self.lists = {}         # playlist id -> tracks on "YouTube"
        self.cache = {}         # playlist id -> tracks fetched (None: unreadable)
        self.gone = set()       # ids of videos taken down
        self.down = False       # no network
        self.downloads = []
        self.during_download = lambda: None
        self.error = None

    def fetch_tracks(self, p):
        if self.down:
            raise OSError("no network")
        self.cache[p.id] = list(self.lists[p.id])
        return self.cache[p.id]

    def known_tracks(self, p):
        return self.cache.get(p.id)

    def cached_tracks(self, p):
        return self.cache.get(p.id) or []

    def exists(self, track_id):
        return not self.down and track_id not in self.gone

    def download(self, track_id, dest, name, fmt, progress):
        part = dest / f"{name}.webm.part"
        part.write_text("x")
        self.during_download()
        progress({})
        if self.error:
            raise self.error
        part.rename(dest / f"{name}.webm")
        self.downloads.append(track_id)
        return dest / f"{name}.webm"


def wait_for(condition, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


class OfflineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.dir = self.tmp / "offline"
        self.state = self.tmp / "state" / "offline.json"
        for name, value in dict(STATE_FILE=self.state, PAUSE_BETWEEN=0.01, RETRY_DISK=0.1, RETRY_OTHER=0.1,
                                offline_dir=lambda: self.dir, sponsorblock=lambda _id: []).items():
            patch = mock.patch.object(offline, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.free = 10**12
        patch = mock.patch.object(Offline, "free_space", lambda _self: self.free)
        patch.start()
        self.addCleanup(patch.stop)
        self.yt = FakeYouTube()
        self.events = []

    def start(self) -> Offline:
        off = Offline(self.yt, lambda *e: self.events.append(e))
        self.addCleanup(off.shutdown)
        return off

    def playlist(self, pid, title, *ns) -> Playlist:
        self.yt.lists[pid] = tracks(*ns)
        self.yt.cache[pid] = tracks(*ns)
        return Playlist(pid, title, "url")

    def audio(self, folder=None) -> list[str]:
        """Ids of the audio files on disk."""
        found = (self.dir / folder if folder else self.dir).rglob("*.webm")
        return sorted(p.name[-17:-6] for p in found)

    def settle(self, off):
        """Let the download thread finish a full round."""
        done = threading.Event()
        original = off._cleanup

        def cleanup():
            original()
            done.set()
        off._cleanup = cleanup
        off.refresh()
        self.assertTrue(done.wait(5))
        off._cleanup = original

    def library(self, pid="PLA", title="Rock", ns=(1, 2, 3)) -> tuple[Offline, Playlist]:
        off = self.start()
        p = self.playlist(pid, title, *ns)
        off.add_playlist(p)
        self.assertTrue(wait_for(lambda: len(self.audio(title)) == len(ns) and not off.current))
        return off, p

    def ids(self, *ns):
        return [tid(n) for n in ns]

    # -- never delete without being sure ---------------------------------

    def test_removed_by_user_is_deleted(self):
        off, _ = self.library()
        self.yt.lists["PLA"] = self.yt.cache["PLA"] = tracks(1, 3)
        off.refresh()
        self.assertTrue(wait_for(lambda: self.audio() == self.ids(1, 3)))

    def test_video_taken_down_is_kept(self):
        off, p = self.library()
        self.yt.cache["PLA"][1].available = False   # "[Deleted video]" still listed
        self.settle(off)
        self.assertEqual(self.audio(), self.ids(1, 2, 3))
        self.assertEqual(off.playlist_progress(p), (3, 3))

    def test_video_that_vanished_from_list_is_kept(self):
        off, _ = self.library()
        self.yt.gone.add(tid(2))
        self.yt.cache["PLA"] = tracks(1, 3)
        self.settle(off)
        self.assertEqual(self.audio(), self.ids(1, 2, 3))

    def test_no_network_keeps_everything(self):
        self.library()[0].shutdown()
        self.yt.down = True
        self.yt.cache["PLA"] = tracks(1)
        self.settle(self.start())
        self.assertEqual(self.audio(), self.ids(1, 2, 3))

    def test_missing_or_broken_state_keeps_everything(self):
        self.library()[0].shutdown()
        for content in (None, "{broken", '{"playlists": [{"nope": 1}]}'):
            with self.subTest(content):
                self.state.unlink(missing_ok=True)
                if content:
                    self.state.write_text(content)
                off = self.start()
                self.settle(off)
                off.shutdown()
                self.assertEqual(self.audio(), self.ids(1, 2, 3))
                if content:
                    self.assertEqual(self.state.with_suffix(".json.bad").read_text(), content)

    def test_readding_after_lost_state_keeps_unlisted_tracks(self):
        self.library()[0].shutdown()
        self.state.unlink()
        off = self.start()
        off.add_playlist(self.playlist("PLA", "Rock", 1, 4))
        self.assertTrue(wait_for(lambda: self.audio() == self.ids(1, 2, 3, 4)))
        self.settle(off)
        off.shutdown()
        self.settle(self.start())
        self.assertEqual(self.audio(), self.ids(1, 2, 3, 4))

    def test_unreadable_track_list_keeps_everything(self):
        off, _ = self.library()
        for value in (None, []):
            self.yt.cache["PLA"] = value
            self.settle(off)
            self.assertEqual(self.audio(), self.ids(1, 2, 3))

    def test_disk_connected_after_start(self):
        self.library()[0].shutdown()
        self.dir.rename(self.tmp / "unplugged")
        self.yt.down, self.free = True, None
        off = self.start()
        (self.tmp / "unplugged").rename(self.dir)
        off.shutdown()
        self.assertEqual(self.audio(), self.ids(1, 2, 3))

    def test_disk_connected_later_is_noticed(self):
        self.library()[0].shutdown()
        self.dir.rename(self.tmp / "unplugged")
        self.free = None
        off = self.start()
        self.assertTrue(wait_for(lambda: off.paused))
        (self.tmp / "unplugged").rename(self.dir)
        self.free = 10**12
        self.yt.downloads.clear()
        self.assertTrue(wait_for(lambda: off.progress() == (3, 3)))
        self.assertEqual(self.yt.downloads, [])

    def test_second_instance_does_not_delete_new_tracks(self):
        off = self.start()
        other = self.start()
        off.add_playlist(self.playlist("PLA", "Rock", 1, 2))
        self.assertTrue(wait_for(lambda: self.audio() == self.ids(1, 2) and not off.current))
        other.shutdown()
        self.assertEqual(self.audio(), self.ids(1, 2))

    def test_own_yt_dlp_downloads_are_safe(self):
        mine = self.dir / "Mine" / "Song [dQw4w9WgXcQ].webm"
        same = self.dir / "Rock" / f"{file_name(tracks(1)[0])}.webm"   # exactly our name
        for path in (mine, same):
            path.parent.mkdir(parents=True)
            path.write_text("mine")
        off, p = self.library()
        off.remove_playlist(p, keep=False)
        self.library("PLB", "Jazz", (5,))[0].shutdown()
        self.assertEqual(mine.read_text(), "mine")

    def test_failed_download_keeps_file_that_was_there(self):
        same = self.dir / "Rock" / f"{file_name(tracks(1)[0])}.webm"
        same.parent.mkdir(parents=True)
        same.write_text("mine")
        self.yt.error = Exception("Video unavailable")
        off = self.start()
        off.add_playlist(self.playlist("PLA", "Rock", 1))
        self.assertTrue(wait_for(lambda: off.failed and not off.current))
        self.assertTrue(same.exists())

    def test_same_title_does_not_replace_kept_tracks(self):
        off, p = self.library()
        off.remove_playlist(p, keep=True)
        other = self.playlist("PLOTHER", "Rock", 7)
        off.add_playlist(other)
        self.assertTrue(wait_for(lambda: tid(7) in self.audio()))
        self.settle(off)
        self.assertEqual(self.audio("Rock"), self.ids(1, 2, 3))
        self.assertEqual(off.folders["PLOTHER"], "Rock (LOTHER)")

    def test_same_playlist_continues_in_its_kept_folder(self):
        off, p = self.library()
        off.remove_playlist(p, keep=True)
        off.shutdown()
        off = self.start()
        self.yt.downloads.clear()
        off.add_playlist(p)
        self.settle(off)
        self.assertEqual((off.folders["PLA"], self.yt.downloads), ("Rock", []))
        off.remove_playlist(p, keep=False)
        self.assertEqual(self.audio(), [])

    def test_index_from_older_version(self):
        self.library()[0].shutdown()
        path = self.dir / "Rock" / INDEX
        index = json.loads(path.read_text())
        for e in index.values():
            del e["playlist"]
        path.write_text(json.dumps(index))
        self.yt.lists["PLA"] = tracks(1, 2)
        off = self.start()
        self.assertTrue(wait_for(lambda: self.audio() == self.ids(1, 2)))
        self.yt.downloads.clear()
        off.remove_playlist(off.playlists["PLA"], keep=False)
        self.assertEqual(self.audio(), [])

    # -- partial downloads -----------------------------------------------

    def test_quit_and_crash_remove_the_partial_download(self):
        started, go = threading.Event(), threading.Event()
        self.yt.during_download = lambda: (started.set(), go.wait(5))
        off = self.start()
        off.add_playlist(self.playlist("PLA", "Rock", 1))
        self.assertTrue(started.wait(5))
        snapshot = self.tmp / "crashed"
        shutil.copytree(self.dir, snapshot)
        threading.Timer(0.1, go.set).start()
        off.shutdown()
        self.assertEqual(list(self.dir.rglob("*.part")), [])
        # As a crash would have left it: cleaned up by the next start.
        shutil.rmtree(self.dir)
        snapshot.rename(self.dir)
        self.assertEqual(len(list(self.dir.rglob("*.part"))), 1)
        self.yt.down, self.free = True, None
        self.start()
        self.assertEqual(list(self.dir.rglob("*.part")) + list(self.dir.rglob(PARTIAL)), [])

    def test_removed_while_downloading(self):
        started, go = threading.Event(), threading.Event()
        self.yt.during_download = lambda: (started.set(), go.wait(5))
        off = self.start()
        p = self.playlist("PLA", "Rock", 1)
        off.add_playlist(p)
        self.assertTrue(started.wait(5))
        off.remove_playlist(p, keep=False)
        go.set()
        self.assertTrue(wait_for(lambda: not off.current))
        self.assertEqual([p for p in self.dir.rglob("*") if p.is_file()], [])

    # -- robustness ------------------------------------------------------

    def test_long_names_fit(self):
        for char in ("a", "é", "音", "🎵"):
            name = file_name(Track("a" * 11, char * 150))
            self.assertLessEqual(len(f"{name}.temp.webm.part-Frag1234".encode()), 255)
        self.assertEqual(safe_name("a" * 200), "a" * 150)

    def test_file_deleted_by_hand(self):
        off, p = self.library()
        next((self.dir / "Rock").glob("*[[]vid00000002].webm")).unlink()
        off.size_in(p)
        off.add_playlist(self.playlist("PLB", "Jazz", 2, 3))
        self.assertTrue(wait_for(lambda: self.audio("Jazz") == self.ids(2, 3)
                                 and self.audio("Rock") == self.ids(1, 2, 3)))
        self.assertTrue(off._thread.is_alive())

    def test_folder_deleted_by_hand(self):
        off, p = self.library()
        shutil.rmtree(self.dir / "Rock")
        off.size_in(p)
        off.remove_playlist(p, keep=False)
        self.settle(off)
        self.assertTrue(off._thread.is_alive())

    def test_link_shares_space(self):
        off, _ = self.library()
        self.yt.downloads.clear()
        self.assertEqual(off.missing(tracks(1, 2)), [])
        off.add_playlist(self.playlist("PLB", "Jazz", 1, 2))
        self.assertTrue(wait_for(lambda: self.audio("Jazz") == self.ids(1, 2)))
        self.assertEqual(self.yt.downloads, [])
        self.assertEqual({p.stat().st_nlink for p in (self.dir / "Jazz").glob("*.webm")}, {2})

    def test_copies_respect_the_reserve(self):
        off, _ = self.library()
        with mock.patch.object(os, "link", side_effect=PermissionError):
            self.assertEqual(len(off.missing(tracks(1, 2, 9))), 3)
            self.free = offline.RESERVE_BYTES
            off.add_playlist(self.playlist("PLB", "Jazz", 1, 2))
            self.assertTrue(wait_for(lambda: off.paused == offline.DISK_FULL))
            self.assertEqual(self.audio("Jazz"), [])
            self.free = 10**12
            self.assertTrue(wait_for(lambda: self.audio("Jazz") == self.ids(1, 2)))

    def test_resumes_when_space_is_back_and_reports_once(self):
        self.free = 0
        off = self.start()
        off.add_playlist(self.playlist("PLA", "Rock", 1, 2))
        self.assertTrue(wait_for(lambda: off.paused))
        time.sleep(0.5)   # several retries
        self.assertEqual([k for k, _ in self.events], ["paused"])
        self.free = 10**12
        self.assertTrue(wait_for(lambda: self.audio() == self.ids(1, 2)))

    def test_retries_after_errors_but_not_unavailable(self):
        self.yt.error = Exception("connection reset")
        off = self.start()
        off.add_playlist(self.playlist("PLA", "Rock", 1, 2, 3))
        self.assertTrue(wait_for(lambda: off.paused == "repeated errors"))
        self.yt.error = None
        self.assertTrue(wait_for(lambda: self.audio() == self.ids(1, 2, 3)))

    def test_resume_by_hand(self):
        with mock.patch.object(offline, "RETRY_DISK", 60):
            self.free = 0
            off = self.start()
            off.add_playlist(self.playlist("PLA", "Rock", 1))
            self.assertTrue(wait_for(lambda: off.paused))
            self.free = 10**12
            off.resume()
            self.assertTrue(wait_for(lambda: self.audio() == self.ids(1)))

    def test_rename_during_download(self):
        started, go = threading.Event(), threading.Event()
        self.yt.during_download = lambda: (started.set(), go.wait(5))
        off = self.start()
        off.add_playlist(self.playlist("PLA", "Rock", 1, 2))
        self.assertTrue(started.wait(5))
        off.rename([Playlist("PLA", "Hard Rock", "url")])
        self.assertTrue((self.dir / "Rock").is_dir())
        go.set()
        self.assertTrue(wait_for(lambda: self.audio("Hard Rock") == self.ids(1, 2)
                                 if (self.dir / "Hard Rock").is_dir() else False))
        self.assertFalse((self.dir / "Rock").exists())
        self.assertEqual(off.failed, {})


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.yt = youtube.YouTube()
        self.addCleanup(self.yt.shutdown)
        self.p = Playlist("PL" + self._testMethodName, "P", "url")

    def fetch(self, *entries):
        ydl = mock.Mock(extract_info=lambda *_a, **_k: {"entries": list(entries)})
        with mock.patch.object(self.yt, "_ydl", lambda flat: ydl):
            return self.yt.fetch_tracks(self.p)

    def test_gone_video_keeps_its_title(self):
        self.fetch({"id": "a", "title": "A"}, {"id": "b", "title": "B"})
        got = self.fetch({"id": "a", "title": "A"}, {"id": "b", "title": "[Deleted video]"})
        self.assertEqual([(t.title, t.available) for t in got], [("A", True), ("B", False)])
        self.assertEqual(self.yt.known_tracks(self.p), got)

    def test_empty_fetch_keeps_known_list(self):
        self.fetch({"id": "a", "title": "A"})
        self.assertEqual(self.fetch(), [])
        self.assertEqual(len(self.yt.known_tracks(self.p)), 1)

    def test_broken_cache_is_unknown(self):
        (youtube.CACHE_DIR / f"pl_{self.p.id}.json").write_text('[{"id"')
        self.assertIsNone(self.yt.known_tracks(self.p))
        self.assertFalse(self.yt.has_cached_tracks(self.p))

    def test_concurrent_writes(self):
        path, bad = youtube.CACHE_DIR / "race.json", []
        data = list(range(2000))
        youtube._write_json(path, data)

        def write():
            for _ in range(200):
                try:
                    youtube._write_json(path, data)
                    if youtube._read_json(path, None) != data:
                        bad.append("read")
                except OSError as e:
                    bad.append(e)
        threads = [threading.Thread(target=write) for _ in range(3)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(bad, [])
        self.assertEqual(list(youtube.CACHE_DIR.glob("race*.tmp")), [])

    def test_js_runtimes_are_enabled(self):
        # Without one, YouTube offers no formats to a logged-in user.
        seen = []

        class YDL:
            def __init__(self, opts): seen.append(opts)
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def extract_info(self, *_a, **_k): return {"requested_downloads": [{"filepath": "x"}]}
        with mock.patch.object(youtube.yt_dlp, "YoutubeDL", YDL), \
                mock.patch.object(self.yt, "_cookiejar", lambda: None):
            self.yt._ydl(flat=False)
            self.yt.download("a", Path("."), "n", "original", None)
        self.assertEqual(len(seen), 2)
        for opts in seen:
            self.assertIn("node", opts["js_runtimes"])

    def test_cancelled_stream_is_resolved_again(self):
        gate = threading.Event()
        with mock.patch.object(self.yt, "_resolve", lambda i: gate.wait(5) and youtube.Stream(i, {}, 9e12)):
            futures = {i: self.yt.stream(i) for i in "abcde"}   # three run, two are queued
            self.yt.cancel_queued(keep="e")
            self.assertTrue(futures["d"].cancelled())
            futures["e"].cancel()
            again = [self.yt.stream("d"), self.yt.stream("e")]
            gate.set()
            self.assertEqual([f.result(5).url for f in again], ["d", "e"])


if __name__ == "__main__":
    unittest.main()
