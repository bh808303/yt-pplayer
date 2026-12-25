"""Minimal asyncio client for a headless mpv controlled over its JSON IPC socket."""

from __future__ import annotations

import asyncio
import ctypes
import itertools
import json
import os
import signal
import tempfile
from typing import Any, Callable


PR_SET_PDEATHSIG = 1


def _die_with_parent() -> None:
    # Runs in the forked child: have the kernel stop mpv if the app dies without
    # cleaning up (e.g. its terminal window is closed), so music never plays on orphaned.
    ctypes.CDLL(None, use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


class Mpv:
    def __init__(self, on_event: Callable[[dict], None],
                 on_exit: Callable[[], None] = lambda: None) -> None:
        """on_exit is called when mpv stops by itself (crashed, killed, quit via MPRIS)."""
        self._on_event = on_event
        self._on_exit = on_exit
        self._stopping = False
        self.entry: int | None = None  # mpv's id of the file last loaded
        self._proc: asyncio.subprocess.Process | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._ids = itertools.count(1)
        self._sock = os.path.join(tempfile.gettempdir(), f"yt-pplayer-{os.getpid()}.sock")

    @property
    def running(self) -> bool:
        return self._writer is not None

    async def start(self) -> None:
        if self._stopping:
            raise RuntimeError("shutting down")
        self._unlink_socket()  # left behind if mpv crashed
        self._proc = await asyncio.create_subprocess_exec(
            "mpv", "--idle=yes", "--no-video", "--no-terminal", "--force-window=no",
            "--ytdl=no", "--cache=yes", "--demuxer-max-bytes=64MiB",
            # The user's mpv.conf applies too; these would stop tracks from advancing.
            # Its scripts don't: mpv-mpris would show up as a second player next to ours.
            "--load-scripts=no", "--keep-open=no", "--loop-file=no", "--loop-playlist=no", "--resume-playback=no",
            f"--input-ipc-server={self._sock}",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL, preexec_fn=_die_with_parent,
        )
        for _ in range(100):
            try:
                reader, self._writer = await asyncio.open_unix_connection(self._sock)
                break
            except OSError:
                await asyncio.sleep(0.05)
        else:
            raise RuntimeError("mpv did not open its IPC socket")
        asyncio.create_task(self._read(reader))
        for i, prop in enumerate(("time-pos", "duration", "pause", "volume", "core-idle", "mute"), 1):
            await self.command("observe_property", i, prop)

    async def _read(self, reader: asyncio.StreamReader) -> None:
        try:
            while line := await reader.readline():
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "event" in msg:
                    self._on_event(msg)
                    continue
                if isinstance(data := msg.get("data"), dict) and "playlist_entry_id" in data:
                    # Set here, not in play(): events about the file may follow right away.
                    self.entry = data["playlist_entry_id"]
                fut = self._pending.pop(msg.get("request_id"), None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except OSError:
            pass  # connection lost
        finally:
            self._writer.close()
            self._writer = None
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_result({"error": "mpv is not running"})
            self._pending.clear()
        if not self._stopping:
            self._on_exit()

    async def _request(self, *args: Any) -> dict:
        """Send a command and return mpv's reply; its "error" is "success" if it worked."""
        if self._writer is None:
            return {"error": "mpv is not running"}
        rid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            self._writer.write(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
            await self._writer.drain()
            return await asyncio.wait_for(fut, 5)
        except (OSError, asyncio.TimeoutError) as e:
            return {"error": str(e) or "mpv does not respond"}
        finally:
            self._pending.pop(rid, None)

    async def command(self, *args: Any) -> Any:
        """Send a command and return its result (None if it failed)."""
        return (await self._request(*args)).get("data")

    async def play(self, url: str, headers: dict[str, str], title: str, start: float = 0) -> bool:
        """Start playing url, from start seconds; False if mpv didn't take it. Whether it can really be played
        shows later, from the file-loaded or end-file event."""
        # Shown in the desktop's volume mixer instead of the raw stream URL.
        await self.command("set_property", "force-media-title", title)
        if ua := headers.get("User-Agent"):
            await self.command("set_property", "user-agent", ua)
        extra = [f"{k}: {v}" for k, v in headers.items() if k != "User-Agent"]
        await self.command("set_property", "http-header-fields", extra)
        await self.command("set_property", "start", str(start) if start else "none")
        reply = await self._request("loadfile", url, "replace")
        await self.command("set_property", "pause", False)
        return reply.get("error") == "success"

    async def set_loudness(self, target: float | None) -> None:
        """Normalize to target LUFS (EBU R128) while playing, or turn that off with None."""
        if target is None:
            await self.command("set_property", "af", "")
            return
        # LRA=20 is gentle: slow gain changes, so quiet intros and breakdowns stay quiet.
        # loudnorm works at 192 kHz internally; resample back for the audio output.
        await self.command("set_property", "af",
                           f"lavfi=[loudnorm=I={target}:TP=-1:LRA=20,aresample=48000]")

    def _unlink_socket(self) -> None:
        try:
            os.unlink(self._sock)
        except OSError:
            pass

    async def stop(self) -> None:
        self._stopping = True
        if self._proc and self._proc.returncode is None:
            try:
                await asyncio.wait_for(self.command("quit"), 1)
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._proc.wait(), 2)
            except asyncio.TimeoutError:
                self._proc.kill()
        self._unlink_socket()
