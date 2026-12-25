"""Media keys and desktop media widgets, through MPRIS on the D-Bus session bus.

mpv can't do this for us: it only knows the current track, so "next" would do nothing."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass
from typing import Any, Callable

from jeepney import DBusAddress, HeaderFields, MessageType, new_error, new_method_return, new_signal
from jeepney.bus_messages import message_bus
from jeepney.io.asyncio import open_dbus_connection

BUS_NAME = "org.mpris.MediaPlayer2.yt_pplayer"
PATH = "/org/mpris/MediaPlayer2"
ROOT = "org.mpris.MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"
PROPERTIES = "org.freedesktop.DBus.Properties"
NO_TRACK = "/org/mpris/MediaPlayer2/TrackList/NoTrack"

XML = f"""<!DOCTYPE node PUBLIC "-//freedesktop//DTD D-BUS Object Introspection 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/introspect.dtd">
<node>
 <interface name="{ROOT}">
  <method name="Raise"/><method name="Quit"/>
  <property name="CanQuit" type="b" access="read"/><property name="CanRaise" type="b" access="read"/>
  <property name="HasTrackList" type="b" access="read"/><property name="Identity" type="s" access="read"/>
  <property name="DesktopEntry" type="s" access="read"/>
  <property name="SupportedUriSchemes" type="as" access="read"/>
  <property name="SupportedMimeTypes" type="as" access="read"/>
 </interface>
 <interface name="{PLAYER}">
  <method name="Next"/><method name="Previous"/><method name="Pause"/><method name="PlayPause"/>
  <method name="Stop"/><method name="Play"/>
  <method name="Seek"><arg name="Offset" type="x" direction="in"/></method>
  <method name="SetPosition"><arg name="TrackId" type="o" direction="in"/><arg name="Position" type="x" direction="in"/></method>
  <signal name="Seeked"><arg name="Position" type="x"/></signal>
  <property name="PlaybackStatus" type="s" access="read"/><property name="Rate" type="d" access="readwrite"/>
  <property name="MinimumRate" type="d" access="read"/><property name="MaximumRate" type="d" access="read"/>
  <property name="Shuffle" type="b" access="readwrite"/><property name="Metadata" type="a{{sv}}" access="read"/>
  <property name="Volume" type="d" access="readwrite"/><property name="Position" type="x" access="read"/>
  <property name="CanGoNext" type="b" access="read"/><property name="CanGoPrevious" type="b" access="read"/>
  <property name="CanPlay" type="b" access="read"/><property name="CanPause" type="b" access="read"/>
  <property name="CanSeek" type="b" access="read"/><property name="CanControl" type="b" access="read"/>
 </interface>
 <interface name="{PROPERTIES}">
  <method name="Get"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="out"/></method>
  <method name="GetAll"><arg type="s" direction="in"/><arg type="a{{sv}}" direction="out"/></method>
  <method name="Set"><arg type="s" direction="in"/><arg type="s" direction="in"/><arg type="v" direction="in"/></method>
  <signal name="PropertiesChanged"><arg type="s"/><arg type="a{{sv}}"/><arg type="as"/></signal>
 </interface>
</node>"""


@dataclass
class State:
    """What the player is doing; times in seconds, volume 0-100."""
    status: str = "Stopped"  # or Playing, Paused
    track_id: str = ""
    title: str = ""
    artist: str = ""
    duration: float | None = None
    position: float = 0
    volume: float = 100
    shuffle: bool = False


def track_path(track_id: str) -> str:
    # Object paths allow few characters, video ids have - and _ too.
    return f"/yt_pplayer/track/{track_id.encode().hex()}" if track_id else NO_TRACK


class Mpris:
    def __init__(self, state: Callable[[], State], actions: dict[str, Callable]) -> None:
        """actions: play_pause, next, previous, quit; and with a value: seek (relative, in
        seconds), set_position (seconds), set_volume (0-100), set_shuffle (bool)."""
        self._state = state
        self._actions = actions
        self._conn = None
        self._reader: asyncio.Task | None = None
        self._sending: set[asyncio.Task] = set()
        self._last: dict[str, Any] = {}

    async def start(self) -> None:
        """Raises if there's no session bus."""
        self._conn = await open_dbus_connection("SESSION")
        self._last = self._player_properties()
        self._reader = asyncio.create_task(self._read())
        await self._conn.send(message_bus.RequestName(BUS_NAME, 4))  # 4: don't queue for the name

    async def stop(self) -> None:
        conn, self._conn = self._conn, None
        if self._reader:
            self._reader.cancel()
        if conn:
            try:
                await asyncio.wait_for(conn.close(), 1)
            except (OSError, asyncio.TimeoutError):
                pass

    def update(self) -> None:
        """Tell the desktop what changed. Cheap when nothing did."""
        if self._conn is None:
            return
        now = self._player_properties()
        changed = {k: v for k, v in now.items() if k != "Position" and v != self._last.get(k)}
        self._last = now
        if changed:
            self._signal(PROPERTIES, "PropertiesChanged", "sa{sv}as", (PLAYER, changed, []))

    def seeked(self, position: float) -> None:
        self._signal(PLAYER, "Seeked", "x", (int(position * 1e6),))

    # -- D-Bus -----------------------------------------------------------

    def _signal(self, interface: str, name: str, signature: str, body: tuple) -> None:
        self._send(new_signal(DBusAddress(PATH, interface=interface), name, signature, body))

    def _send(self, message) -> None:
        if self._conn is None:
            return
        task = asyncio.create_task(self._conn.send(message))
        self._sending.add(task)
        task.add_done_callback(lambda t: (self._sending.discard(t), t.cancelled() or t.exception()))

    async def _read(self) -> None:
        try:
            while True:
                message = await self._conn.receive()
                if message.header.message_type == MessageType.method_call:
                    await self._answer(message)
        except (OSError, EOFError):
            self._conn = None  # the bus is gone; music plays on without it

    async def _answer(self, message) -> None:
        fields = message.header.fields
        try:
            signature, body = await self._call(fields.get(HeaderFields.interface), fields[HeaderFields.member],
                                               message.body)
            reply = new_method_return(message, signature, body)
        except (KeyError, IndexError, TypeError, ValueError) as e:
            reply = new_error(message, "org.freedesktop.DBus.Error.InvalidArgs", "s", (f"Not supported: {e}",))
        self._send(reply)

    async def _call(self, interface: str | None, member: str, args: tuple) -> tuple[str | None, tuple]:
        if member == "Introspect":
            return "s", (XML,)
        if member == "Ping":
            return None, ()
        if interface == PROPERTIES:
            if member == "Set":
                await self._set(args[1], args[2][1])
                return None, ()
            properties = {ROOT: self._root_properties, PLAYER: self._player_properties}[args[0]]()
            return ("a{sv}", (properties,)) if member == "GetAll" else ("v", (properties[args[1]],))
        state = self._state()
        if member == "PlayPause":
            await self._do("play_pause")
        elif member == "Play":
            if state.status != "Playing":
                await self._do("play_pause")
        elif member in ("Pause", "Stop"):
            if state.status == "Playing":
                await self._do("play_pause")
        elif member in ("Next", "Previous", "Quit"):
            await self._do(member.lower())
        elif member == "Seek":
            await self._do("seek", args[0] / 1e6)
        elif member == "SetPosition":
            seconds = args[1] / 1e6
            # The track may have changed since it was asked for.
            if args[0] == track_path(state.track_id) and 0 <= seconds <= (state.duration or 0):
                await self._do("set_position", seconds)
        elif member != "Raise":
            raise KeyError(member)
        return None, ()

    async def _set(self, name: str, value) -> None:
        if name == "Volume":
            await self._do("set_volume", min(1.0, max(0.0, float(value))) * 100)
        elif name == "Shuffle":
            await self._do("set_shuffle", bool(value))
        elif name != "Rate":  # only 1.0 is supported
            raise KeyError(name)

    async def _do(self, action: str, *args) -> None:
        result = self._actions[action](*args)
        if inspect.isawaitable(result):
            await result

    def _root_properties(self) -> dict[str, tuple[str, Any]]:
        return {
            "CanQuit": ("b", True), "CanRaise": ("b", False), "HasTrackList": ("b", False),
            "Identity": ("s", "yt-pplayer"), "DesktopEntry": ("s", "org.omarchy.yt-pplayer"),
            "SupportedUriSchemes": ("as", []), "SupportedMimeTypes": ("as", []),
        }

    def _player_properties(self) -> dict[str, tuple[str, Any]]:
        s = self._state()
        metadata = {"mpris:trackid": ("o", track_path(s.track_id))}
        if s.track_id:
            metadata["xesam:title"] = ("s", s.title)
            metadata["xesam:url"] = ("s", f"https://www.youtube.com/watch?v={s.track_id}")
            if s.artist:
                metadata["xesam:artist"] = ("as", [s.artist])
            if s.duration:
                metadata["mpris:length"] = ("x", int(s.duration) * 1_000_000)
        has_track = bool(s.track_id)
        return {
            "PlaybackStatus": ("s", s.status), "Metadata": ("a{sv}", metadata),
            "Position": ("x", int(s.position * 1e6)), "Volume": ("d", s.volume / 100),
            "Shuffle": ("b", s.shuffle),
            "Rate": ("d", 1.0), "MinimumRate": ("d", 1.0), "MaximumRate": ("d", 1.0),
            "CanGoNext": ("b", has_track), "CanGoPrevious": ("b", has_track),
            "CanPlay": ("b", True), "CanPause": ("b", True), "CanSeek": ("b", has_track),
            "CanControl": ("b", True),
        }
