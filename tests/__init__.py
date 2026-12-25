"""Run with: python3 -m unittest   (nothing here touches the network or your own files)"""

import os
import tempfile

# Before yt_pplayer is imported: it reads these paths once.
_home = tempfile.TemporaryDirectory(prefix="yt-pplayer-test-")
os.environ.update(
    HOME=_home.name, XDG_STATE_HOME=_home.name + "/state", XDG_CACHE_HOME=_home.name + "/cache",
    XDG_CONFIG_HOME=_home.name + "/config", DBUS_SESSION_BUS_ADDRESS="unix:path=/nonexistent",
    MPV_HOME=_home.name + "/mpv", YT_PPLAYER_OFFLINE_DIR=_home.name + "/offline", YT_PPLAYER_THEME="nord",
)
for var in ("YT_PPLAYER_OFFLINE_FORMAT", "YT_PPLAYER_LOUDNESS", "YT_PPLAYER_BROWSER", "YT_PPLAYER_KEYRING"):
    os.environ.pop(var, None)
os.makedirs(os.environ["MPV_HOME"])
with open(os.environ["MPV_HOME"] + "/mpv.conf", "w") as f:
    f.write("ao=null\nkeep-open=yes\n")  # silent, and an option that used to break the player
