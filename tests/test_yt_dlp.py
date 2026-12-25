"""Finding yt-dlp when it's packaged as a single-file program."""

import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).parent.parent

# Runs in a Python without site-packages, so no installed yt_dlp gets in the way.
SCRIPT = """
import sys
sys.path[:0] = sys.argv[2:]
from unittest import mock
with mock.patch("zipfile.is_zipfile", return_value=False):
    import yt_pplayer
before = list(sys.path)
yt_pplayer._find_yt_dlp([None, "/nonexistent", *sys.argv[1].split(":")])
try:
    import yt_dlp
    print(yt_dlp.WHERE)
except ModuleNotFoundError:
    print("missing", sys.path == before)
"""


class FindYtDlpTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.script = self.dir / "script"
        self.script.write_text("#!/usr/bin/python\nimport yt_dlp\n")
        self.program = self.zipapp("yt-dlp", "yt_dlp/__init__.py")
        self.other = self.zipapp("other", "something_else.py")

    def zipapp(self, name, member):
        path = self.dir / name
        with open(path, "wb") as f:
            f.write(b"#!/usr/bin/env python3\n")
            with zipfile.ZipFile(f, "w") as z:
                z.writestr(member, "WHERE = 'program'\n")
        return path

    def find(self, *programs, path=()):
        return subprocess.run(
            [sys.executable, "-I", "-S", "-c", SCRIPT, ":".join(map(str, programs)), *map(str, path), str(REPO)],
            capture_output=True, text=True, check=True).stdout.strip()

    def test_single_file_program(self):
        self.assertEqual(self.find(self.script, self.other, self.program), "program")

    def test_installed_module_wins(self):
        (self.dir / "lib/yt_dlp").mkdir(parents=True)
        (self.dir / "lib/yt_dlp/__init__.py").write_text("WHERE = 'module'\n")
        self.assertEqual(self.find(self.program, path=[self.dir / "lib"]), "module")

    def test_nothing_usable_leaves_path_alone(self):
        self.assertEqual(self.find(self.script, self.other), "missing True")
