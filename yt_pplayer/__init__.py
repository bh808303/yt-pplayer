import importlib.util
import shutil
import sys
import zipfile


def _find_yt_dlp(programs) -> None:
    """Make yt_dlp importable where yt-dlp is packaged as a single-file program, as on Omarchy:
    that file is a zip with the module in it. An installed yt_dlp module always wins."""
    if importlib.util.find_spec("yt_dlp"):
        return
    for program in programs:
        if program and zipfile.is_zipfile(program):
            sys.path.append(program)
            if importlib.util.find_spec("yt_dlp"):
                return
            sys.path.remove(program)


_find_yt_dlp(("/usr/bin/yt-dlp", shutil.which("yt-dlp")))
