"""``preferences.json`` — the app-wide choices that are not data.

Four things live here and nowhere else: **how libVLC is started** (§11.9),
**where the backup goes** (§11.8), **the Remote** (§11.10) — whether this
Cinéma listens for a second screen, on which port, and which screens it has
let in — and **whether Cinéma starts with Windows** (§11.11).  None belongs
in ``config.json``, which
is the pipeline's file — ``app/local_data`` is self-contained and a video
output module is not a root folder — and none is per account, so
``profiles.json`` is wrong too: the soundbar is the house's, not the viewer's,
and a sign-in start is the machine's before any account has been chosen.

One file, not two, for ``profiles.json``'s reason: every write rewrites the
whole file from the object, and two small files are two places for that to
go wrong.  Hand-editable on purpose, like everything else in the data folder;
every value is coerced on the way in and an unknown choice falls back to the
default rather than reaching libVLC.

**The playback choices become libVLC arguments once, at boot** (``vlc_args``),
and again when the window rebuilds the instance after a change (§11.9).  The
option strings are libVLC 3's own, so nothing here has to be updated when a
row is added — the table IS the documentation of what each row does.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .local_data import paths as local_paths

PREFERENCES_VERSION = 1

#: Each playback setting: its key, the label the screen prints, and the
#: choices as ``(value, label, libVLC arguments)``.  The FIRST choice is the
#: default, and its arguments are what the app ran with before this existed —
#: so a fresh file changes nothing.  Order is the order of the flyout.
PLAYBACK_SETTINGS = (
    ("hw_decode", "Hardware decoding", (
        ("auto", "Automatic", ()),
        ("d3d11va", "Direct3D 11", ("--avcodec-hw=d3d11va",)),
        ("dxva2", "DXVA 2", ("--avcodec-hw=dxva2",)),
        ("off", "Off — software", ("--avcodec-hw=none",)),
    )),
    ("video_output", "Video output", (
        ("auto", "Automatic", ()),
        ("d3d11", "Direct3D 11", ("--vout=direct3d11",)),
        ("d3d9", "Direct3D 9", ("--vout=direct3d9",)),
        ("opengl", "OpenGL", ("--vout=gl",)),
    )),
    ("audio_output", "Audio output", (
        ("auto", "Automatic", ()),
        ("wasapi", "WASAPI", ("--aout=mmdevice",)),
        ("directsound", "DirectSound", ("--aout=directsound",)),
    )),
    ("passthrough", "Bitstream to the receiver", (
        ("off", "Off — decode here", ()),
        ("basic", "Dolby Digital · DTS", ("--mmdevice-passthrough=1",)),
        ("hd", "Dolby Digital · DTS · TrueHD · DTS-HD",
         ("--mmdevice-passthrough=2",)),
    )),
    ("subtitle_scale", "Subtitle size", (
        ("100", "100 %", ()),
        ("75", "75 %", ("--sub-text-scale=75",)),
        ("125", "125 %", ("--sub-text-scale=125",)),
        ("150", "150 %", ("--sub-text-scale=150",)),
        ("200", "200 %", ("--sub-text-scale=200",)),
    )),
    ("file_caching", "Read-ahead", (
        ("default", "VLC's default (300 ms)", ()),
        ("1000", "1 second", ("--file-caching=1000",)),
        ("3000", "3 seconds", ("--file-caching=3000",)),
        ("10000", "10 seconds", ("--file-caching=10000",)),
    )),
)

#: What every libVLC instance is started with, whatever the choices — the
#: two arguments the app has always passed (``loader._probe_vlc``), and the
#: two the end roll added the same day (§18.16): ``--no-osd``, because the
#: watch asks for a snapshot once a second and libVLC announces every
#: snapshot with its filename as an OSD message over the film, and
#: ``--no-snapshot-preview``, the same call's thumbnail.
#:
#: **``--no-ignore-config`` leads, 2026-12-06.**  VLC.exe passes it to itself
#: (``bin/winvlc.c``) and so reads the user's own ``%APPDATA%\\vlc\\vlcrc``;
#: libVLC on its own defaults to ``--ignore-config`` and reads nothing.  Ian
#: saw tearing in Cinéma that the same file did not show in VLC, on every
#: output and with the chrome hidden — the one setting-shaped difference left
#: between the two is that VLC was playing with his settings and Cinéma with
#: none (deinterlacing, decoder, output).  First, so that everything after it
#: — the rows below, the share override — still wins over the file.
#: ``--no-fullscreen`` and ``--no-video-title-show`` follow it because those
#: are vlcrc keys that would fight the page (§18) if a user's file had them.
BASE_VLC_ARGS = ("--no-ignore-config", "--no-xlib", "--quiet", "--no-osd",
                 "--no-snapshot-preview", "--no-fullscreen",
                 "--no-video-title-show")

#: §18.18 — the player's **Share screen** row.  What the player is
#: re-started with while a video is being shared over Discord (anything
#: that captures the desktop): software decode and the OpenGL output.  The
#: default path hands a D3D11 flip-model swapchain its decoder texture
#: straight from the GPU, and a capture taken mid-blit sees a dark or
#: partial frame; this pair makes every frame finish in system memory and
#: cross to the screen in one upload, which is the known-good path for
#: capture hooks.  The user proved both on VLC itself and then on this
#: app's Playback rows before this existed (2026-10-01).  It costs HDR10
#: passthrough and hardware HEVC decode — which is exactly why it is a
#: per-video switch in the player and NOT a row in ``PLAYBACK_SETTINGS``:
#: it is never written to this file, and the rows underneath it keep saying
#: what they said.
SCREEN_SHARE_ARGS = ("--avcodec-hw=none", "--vout=gl")
#: The two options above REPLACE — a row's own ``--avcodec-hw`` or ``--vout``
#: is dropped rather than doubled, because libVLC takes the last one it sees
#: and an argument list that says two things is a list nobody can read.
SCREEN_SHARE_REPLACES = ("--avcodec-hw=", "--vout=")

#: How many backups the app keeps in the chosen folder before the oldest is
#: removed.  Ten launches deep is a week or two of ordinary use.
BACKUP_KEEP_DEFAULT = 10

#: §11.10 — the Remote.  The port is 49760 for the reason ``remote_server``
#: gives (beside the Bridge's 49750); the name is what the beacon answers with
#: and the Remote screen prints; the encoder is the one hand-edited key in
#: this file, because the hardware encoders are named by vendor and a screen
#: that listed them would offer three that do nothing on most machines.
REMOTE_PORT_DEFAULT = 49760
REMOTE_ENCODER_DEFAULT = "libx264"

#: §11.11 — start with Windows.  **On by default** (the user's call,
#: 2026-09-20): the app is a background one now — a tray icon and the Remote
#: server — and a background app that has to be started by hand is not
#: running when the second screen asks for it.  The Startup screen's switch
#: is the way off, and Windows' own Startup apps page is the second.
STARTUP_ENABLED_DEFAULT = True
#: And the desktop shortcut (``app/shortcut.py``), on by default for the
#: same reason: the user asked for a thing to double-click, and a shortcut
#: that has to be switched on first is not that.  Off deletes it.
DESKTOP_SHORTCUT_DEFAULT = True


def _choices(key: str):
    for k, _label, choices in PLAYBACK_SETTINGS:
        if k == key:
            return choices
    return ()


def playback_default(key: str) -> str:
    choices = _choices(key)
    return choices[0][0] if choices else ""


def playback_label(key: str, value: str) -> str:
    """The label a screen prints for a stored value — the default's when the
    value is one this build does not know."""
    for v, label, _args in _choices(key):
        if v == value:
            return label
    for v, label, _args in _choices(key):
        if v == playback_default(key):
            return label
    return ""


def preferences_json(create_parent: bool = False) -> Path:
    """Beside ``config.json`` and ``profiles.json``, for their reasons."""
    return local_paths.data_dir(create=create_parent) / "preferences.json"


class Preferences:
    """The object behind the file.  ``load`` once at boot; every setter writes."""

    def __init__(self, path=None):
        self._path = Path(path) if path is not None else None
        self.playback: dict[str, str] = {
            key: playback_default(key) for key, _l, _c in PLAYBACK_SETTINGS}
        self.backup_folder: str = ""
        self.backup_keep: int = BACKUP_KEEP_DEFAULT
        #: ISO stamp of the last backup this app made, for the row to print.
        self.backup_last: str = ""
        #: §11.10.  ``remote_devices`` holds ``{"name", "token_hash",
        #: "paired_at"}`` — the SHA-256 of a token, never the token, so the
        #: file is not itself a key (the Bridge's rule).
        self.remote_enabled: bool = False
        self.remote_port: int = REMOTE_PORT_DEFAULT
        self.remote_name: str = ""
        self.remote_encoder: str = REMOTE_ENCODER_DEFAULT
        self.remote_devices: list[dict] = []
        #: §11.11.  Whether the boot re-writes the Run entry (``startup``).
        self.startup_enabled: bool = STARTUP_ENABLED_DEFAULT
        #: §11.11.  Whether the boot keeps a shortcut on the desktop.
        self.desktop_shortcut_enabled: bool = DESKTOP_SHORTCUT_DEFAULT
        #: §9.7d.  Titles whose cropped and uncropped labels the household says
        #: are the wrong way round.  Here and not in the profile because it is
        #: a fact about the files, not about who is watching.
        self.crop_swapped: list[str] = []
        self._damaged = False

    # ------------------------------------------------------------- paths
    def path(self) -> Path:
        if self._path is None:
            self._path = preferences_json()
        return self._path

    # -------------------------------------------------------------- load
    def load(self) -> None:
        """Read the file.  A file that is not there is a first run; a file
        that will not parse is damage, and a damaged store refuses every
        write rather than replacing it — ``UserProfile``'s rule."""
        self._damaged = False
        path = self.path()
        if not path.exists():
            return
        try:
            raw = json.loads(path.read_text("utf-8-sig"))
        except Exception:
            self._damaged = True
            return
        if not isinstance(raw, dict):
            self._damaged = True
            return
        playback = raw.get("playback")
        if isinstance(playback, dict):
            for key, _label, choices in PLAYBACK_SETTINGS:
                value = str(playback.get(key, "") or "")
                if any(v == value for v, _l, _a in choices):
                    self.playback[key] = value
        backup = raw.get("backup")
        if isinstance(backup, dict):
            self.backup_folder = str(backup.get("folder") or "")
            try:
                self.backup_keep = max(1, int(backup.get("keep",
                                                         BACKUP_KEEP_DEFAULT)))
            except (TypeError, ValueError):
                self.backup_keep = BACKUP_KEEP_DEFAULT
            self.backup_last = str(backup.get("last") or "")
        remote = raw.get("remote")
        if isinstance(remote, dict):
            self.remote_enabled = bool(remote.get("enabled", False))
            try:
                port = int(remote.get("port", REMOTE_PORT_DEFAULT))
                self.remote_port = (port if 1024 <= port <= 65535
                                    else REMOTE_PORT_DEFAULT)
            except (TypeError, ValueError):
                self.remote_port = REMOTE_PORT_DEFAULT
            self.remote_name = str(remote.get("name") or "")[:40]
            self.remote_encoder = (str(remote.get("encoder") or "")
                                   or REMOTE_ENCODER_DEFAULT)
            devices = remote.get("devices")
            self.remote_devices = []
            if isinstance(devices, list):
                for dev in devices:
                    if not isinstance(dev, dict):
                        continue
                    digest = str(dev.get("token_hash") or "").lower()
                    # 64 hex characters — a SHA-256 — or the row is not a
                    # device this file ever wrote.
                    if len(digest) != 64 or any(
                            c not in "0123456789abcdef" for c in digest):
                        continue
                    self.remote_devices.append({
                        "name": str(dev.get("name") or "Remote")[:40],
                        "token_hash": digest,
                        "paired_at": str(dev.get("paired_at") or ""),
                    })
        startup = raw.get("startup")
        if isinstance(startup, dict):
            self.startup_enabled = bool(startup.get("enabled",
                                                    STARTUP_ENABLED_DEFAULT))
            self.desktop_shortcut_enabled = bool(
                startup.get("desktop_shortcut", DESKTOP_SHORTCUT_DEFAULT))
        swapped = raw.get("crop_swapped")
        if isinstance(swapped, list):
            self.crop_swapped = sorted({str(m) for m in swapped if m})

    def is_damaged(self) -> bool:
        return self._damaged

    def to_json(self) -> dict[str, Any]:
        return {
            "version": PREFERENCES_VERSION,
            "playback": dict(self.playback),
            "backup": {"folder": self.backup_folder,
                       "keep": int(self.backup_keep),
                       "last": self.backup_last},
            "remote": {"enabled": bool(self.remote_enabled),
                       "port": int(self.remote_port),
                       "name": self.remote_name,
                       "encoder": self.remote_encoder,
                       "devices": [dict(d) for d in self.remote_devices]},
            "startup": {"enabled": bool(self.startup_enabled),
                        "desktop_shortcut": bool(self.desktop_shortcut_enabled)},
            "crop_swapped": list(self.crop_swapped),
        }

    def _write(self) -> bool:
        if self._damaged:
            return False
        path = self.path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.to_json(), indent=2,
                                      ensure_ascii=False), "utf-8")
            tmp.replace(path)
        except OSError:
            return False
        return True

    # ---------------------------------------------------------- playback
    def playback_value(self, key: str) -> str:
        return self.playback.get(key, playback_default(key))

    def set_playback(self, key: str, value: str) -> bool:
        """One choice.  A value this build does not offer is refused at the
        door — it would otherwise become a libVLC argument nobody chose."""
        choices = _choices(key)
        if not any(v == value for v, _l, _a in choices):
            return False
        if self.playback.get(key) == value:
            return False
        before = self.playback.get(key)
        self.playback[key] = value
        if not self._write():
            self.playback[key] = before
            return False
        return True

    def vlc_args(self, screen_share: bool = False) -> list[str]:
        """What ``vlc.Instance`` is started with — the base pair, then one
        block per choice, in table order, so two runs with one file start
        two identical players.

        ``screen_share`` is the player's row (§18.18), never the file's: the
        decode and output choices give way to ``SCREEN_SHARE_ARGS`` and
        every other row stands.  ``False`` returns exactly what it always
        did.
        """
        args = list(BASE_VLC_ARGS)
        for key, _label, choices in PLAYBACK_SETTINGS:
            value = self.playback_value(key)
            for v, _l, extra in choices:
                if v == value:
                    args.extend(extra)
                    break
        if screen_share:
            args = [a for a in args
                    if not a.startswith(SCREEN_SHARE_REPLACES)]
            args.extend(SCREEN_SHARE_ARGS)
        return args

    # ---------------------------------------------------------- versions
    def is_crop_swapped(self, media_id: str) -> bool:
        return str(media_id) in self.crop_swapped

    def toggle_crop_swapped(self, media_id: str) -> bool:
        """The band's *Swap crop labels*.  Pressing it twice is undo."""
        if not media_id:
            return False
        before = self.crop_swapped
        self.crop_swapped = sorted(set(before) ^ {str(media_id)})
        if not self._write():
            self.crop_swapped = before
            return False
        return True

    # ------------------------------------------------------------ backup
    def set_backup_folder(self, folder: str) -> bool:
        folder = str(folder or "")
        if folder == self.backup_folder:
            return False
        before = self.backup_folder
        self.backup_folder = folder
        if not self._write():
            self.backup_folder = before
            return False
        return True

    def note_backup(self, stamp: str) -> bool:
        before = self.backup_last
        self.backup_last = str(stamp or "")
        if not self._write():
            self.backup_last = before
            return False
        return True

    # ------------------------------------------------------------ remote
    def set_remote_enabled(self, enabled: bool) -> bool:
        """Whether the server comes up at boot.  The Remote screen's switch
        writes this and raises or lowers the live server itself; the two are
        separate so a port that will not bind does not un-tick the switch."""
        enabled = bool(enabled)
        if enabled == self.remote_enabled:
            return False
        self.remote_enabled = enabled
        if not self._write():
            self.remote_enabled = not enabled
            return False
        return True

    def add_remote_device(self, name: str, digest: str,
                          paired_at: str) -> bool:
        """A pairing succeeded.  The hash, never the token."""
        digest = str(digest or "").lower()
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            return False
        before = [dict(d) for d in self.remote_devices]
        self.remote_devices.append({"name": str(name or "Remote")[:40],
                                    "token_hash": str(digest),
                                    "paired_at": str(paired_at or "")})
        if not self._write():
            self.remote_devices = before
            return False
        return True

    def remove_remote_device(self, index: int) -> bool:
        """Revoke — the device's token stops opening anything at the next
        request.  By index, because two phones can share a name."""
        try:
            index = int(index)
        except (TypeError, ValueError):
            return False
        if not 0 <= index < len(self.remote_devices):
            return False
        before = [dict(d) for d in self.remote_devices]
        del self.remote_devices[index]
        if not self._write():
            self.remote_devices = before
            return False
        return True

    # ----------------------------------------------------------- startup
    def set_startup_enabled(self, enabled: bool) -> bool:
        """Whether the boot re-writes the Run entry (§11.11).  The Startup
        screen's switch writes this and the window then writes the registry
        itself — ``set_remote_enabled``'s split, for its reason: a registry
        that refuses the write keeps the switch On with a sentence under it,
        so the next boot's ``reconcile`` tries again rather than forgetting."""
        enabled = bool(enabled)
        if enabled == self.startup_enabled:
            return False
        self.startup_enabled = enabled
        if not self._write():
            self.startup_enabled = not enabled
            return False
        return True

    def set_desktop_shortcut_enabled(self, enabled: bool) -> bool:
        """Whether the boot keeps a shortcut on the desktop (§11.11).  The
        Startup screen's second row writes this and the window then writes or
        removes the shortcut itself — ``set_startup_enabled``'s split."""
        enabled = bool(enabled)
        if enabled == self.desktop_shortcut_enabled:
            return False
        self.desktop_shortcut_enabled = enabled
        if not self._write():
            self.desktop_shortcut_enabled = not enabled
            return False
        return True


def platform_note() -> str:
    """The one sentence the screen prints under the rows, because three of
    the six rows are Windows modules and the other three are not."""
    if sys.platform.startswith("win"):
        return ("Direct3D 11 hands HDR10 to a display that is in HDR mode. "
                "Dolby Vision is not decoded by libVLC 3.")
    return ("The Direct3D, WASAPI and DirectSound choices are Windows "
            "modules and do nothing on this system.")
