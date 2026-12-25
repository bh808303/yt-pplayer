"""Textual terminal driver that survives its terminal disappearing."""

from __future__ import annotations

from typing import IO, Any

from textual.drivers.linux_driver import LinuxDriver


class _HangupSafeFile:
    """The terminal, but once it is gone output is dropped instead of raising."""

    def __init__(self, file: IO[str]) -> None:
        self._file = file
        self._gone = False

    def write(self, text: str) -> int:
        if not self._gone:
            try:
                return self._file.write(text)
            except OSError:
                self._gone = True
        return len(text)

    def flush(self) -> None:
        if not self._gone:
            try:
                self._file.flush()
            except OSError:
                self._gone = True

    def __getattr__(self, name: str) -> Any:
        return getattr(self._file, name)


class HangupSafeDriver(LinuxDriver):
    """Textual writes from a thread fed by a bounded queue. When the terminal window is
    closed, a failed write kills that thread; the next redraws then fill the queue and
    block the app forever, before it has finished quitting."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._file = _HangupSafeFile(self._file)
