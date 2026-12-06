"""Give Cinema.exe a video player's NVIDIA driver profile — Windows only.

**Why this exists (2026-12-06).**  Ian's playback tore and juddered, and his
mouse and the whole desktop went choppy with it, while VLC.exe played the
same file perfectly — on every video output, with Cinéma's controls hidden.
A full audit found nothing Cinéma does during playback that VLC does not: it
hands libVLC a window exactly as VLC.exe does.  What differs is the *name of
the program*.  The NVIDIA driver ships a profile for ``vlc.exe`` that treats
it as a video player; ``Cinema.exe`` has none, so it gets the global 3D
settings — and on Ian's PC the global *Vertical sync* is **Off**, so every
frame libVLC presents is shown the instant it is ready, mid-scan: tearing.

So Cinéma writes its own application profile, once, through NVAPI's driver
settings (DRS) — the same thing NVIDIA Control Panel's *Program Settings*
does, and the same calls Godot makes for its own exe:

* **Vertical sync = On** (``VSYNCMODE``) — what fixes it on Ian's PC,
  whose global Vertical sync is Off
* G-SYNC = Fixed Refresh (``VRR_APP_OVERRIDE``) — only where the screen has
  variable refresh; skipped quietly elsewhere

Everything here is best-effort and silent: no NVIDIA card, an old driver, or
a write the driver refuses all leave the app exactly as it was.  The outcome
is reported by ``ensure_profile`` and written beside Cinema.exe as
``nvidia-profile.txt`` so it can be read without asking anyone.

IDs and values are NVAPI's own (``nvapi_interface.h``,
``NvApiDriverSettings.h`` from github.com/NVIDIA/nvapi).
"""

from __future__ import annotations

import ctypes
import os
import sys

PROFILE_NAME = "Cinéma"

# nvapi_QueryInterface ids
_ID = {
    "Initialize": 0x0150E828,
    "DRS_CreateSession": 0x0694D52E,
    "DRS_DestroySession": 0xDAD9CFF8,
    "DRS_LoadSettings": 0x375DBD6B,
    "DRS_SaveSettings": 0xFCBC7E14,
    "DRS_CreateProfile": 0xCC176068,
    "DRS_FindProfileByName": 0x7E4A9A0B,
    "DRS_CreateApplication": 0x4347A9DE,
    "DRS_FindApplicationByName": 0xEEE566B2,
    "DRS_SetSetting": 0x577DD202,
    "DRS_GetSetting": 0x73BF8338,
}

VRR_APP_OVERRIDE_ID = 0x10A879CF
VRR_APP_OVERRIDE_FIXED_REFRESH = 4
VSYNCMODE_ID = 0x00A879CF
VSYNCMODE_FORCEON = 0x47814940

#: The settings this profile holds, in order, and whether each is required.
#: **V-Sync is the one that matters** (2026-12-06: Ian's global *Vertical
#: sync* is Off, which the driver applies to Cinema.exe but, through its own
#: profile, not to vlc.exe).  The G-SYNC override is a no-op on a screen
#: without variable refresh and may be refused there, so it is optional.
SETTINGS = ((VSYNCMODE_ID, VSYNCMODE_FORCEON, True),
            (VRR_APP_OVERRIDE_ID, VRR_APP_OVERRIDE_FIXED_REFRESH, False))

_OK = 0
_INCOMPATIBLE_STRUCT_VERSION = -9

_UNI = ctypes.c_uint16 * 2048           # NvAPI_UnicodeString


class _Binary(ctypes.Structure):
    _fields_ = [("valueLength", ctypes.c_uint32),
                ("valueData", ctypes.c_uint8 * 4096)]


class _Value(ctypes.Union):
    _fields_ = [("u32", ctypes.c_uint32), ("binary", _Binary),
                ("wsz", _UNI), ("u64", ctypes.c_uint64)]


class _ValueNo64(ctypes.Union):
    # The pre-QWORD header (Godot's nvapi_minimal.h): 8 bytes smaller.
    _fields_ = [("u32", ctypes.c_uint32), ("binary", _Binary), ("wsz", _UNI)]


def _setting_type(value_type):
    class _Setting(ctypes.Structure):
        _fields_ = [("version", ctypes.c_uint32),
                    ("settingName", _UNI),
                    ("settingId", ctypes.c_uint32),
                    ("settingType", ctypes.c_uint32),
                    ("settingLocation", ctypes.c_uint32),
                    ("isCurrentPredefined", ctypes.c_uint32),
                    ("isPredefinedValid", ctypes.c_uint32),
                    ("predefined", value_type),
                    ("current", value_type)]
    return _Setting


_SettingV1 = _setting_type(_Value)
_SettingV1Old = _setting_type(_ValueNo64)


class _Profile(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32),
                ("profileName", _UNI),
                ("gpuSupport", ctypes.c_uint32),
                ("isPredefined", ctypes.c_uint32),
                ("numOfApps", ctypes.c_uint32),
                ("numOfSettings", ctypes.c_uint32)]


class _Application(ctypes.Structure):          # NVDRS_APPLICATION_V4
    _fields_ = [("version", ctypes.c_uint32),
                ("isPredefined", ctypes.c_uint32),
                ("appName", _UNI),
                ("userFriendlyName", _UNI),
                ("launcher", _UNI),
                ("fileInFolder", _UNI),
                ("flags", ctypes.c_uint32),     # isMetro:1 isCommandLine:1
                ("commandLine", _UNI)]


def _ver(struct, n):
    return ctypes.sizeof(struct) | (n << 16)


def _uni(text: str):
    buf = _UNI()
    data = text.encode("utf-16-le")
    for i in range(0, min(len(data), 4094), 2):
        buf[i // 2] = data[i] | (data[i + 1] << 8)
    return buf


class _Api:
    def __init__(self):
        dll = ctypes.CDLL("nvapi64.dll" if sys.maxsize > 2**32
                          else "nvapi.dll")
        query = dll.nvapi_QueryInterface
        query.restype = ctypes.c_void_p
        query.argtypes = [ctypes.c_uint32]
        self._fns = {}
        for name, fid in _ID.items():
            ptr = query(fid)
            if not ptr:
                raise OSError("NVAPI has no %s" % name)
            self._fns[name] = ptr

    def __call__(self, name, *args):
        # NVAPI entry points are cdecl and every argument is a handle or a
        # pointer; ``argtypes = None`` lets ctypes pass ``byref`` objects,
        # arrays and handles as they are.
        fn = ctypes.CFUNCTYPE(ctypes.c_int)(self._fns[name])
        fn.argtypes = None
        return fn(*args)


def _set(api, session, profile, setting_id, value):
    """Write one DWORD setting unless it already holds ``value``.
    Returns (status, changed)."""
    for cls in (_SettingV1, _SettingV1Old):
        got = cls()
        got.version = _ver(cls, 1)
        status = api("DRS_GetSetting", session, profile,
                     ctypes.c_uint32(setting_id), ctypes.byref(got))
        if status == _INCOMPATIBLE_STRUCT_VERSION:
            continue
        if status == _OK and got.current.u32 == value \
                and got.settingLocation == 0:     # on THIS profile already
            return _OK, False
        new = cls()
        new.version = _ver(cls, 1)
        new.settingId = setting_id
        new.settingType = 0                       # NVDRS_DWORD_TYPE
        new.settingLocation = 0                   # current profile
        new.current.u32 = value
        new.predefined.u32 = value
        status = api("DRS_SetSetting", session, profile, ctypes.byref(new))
        if status == _INCOMPATIBLE_STRUCT_VERSION:
            continue
        return status, status == _OK
    return _INCOMPATIBLE_STRUCT_VERSION, False


def ensure_profile(exe_path: str | None = None) -> str:
    """Make sure the driver has the video-player profile for this exe.
    Never raises; returns one line saying what happened."""
    if not sys.platform.startswith("win"):
        return "not Windows"
    exe = os.path.basename(exe_path or sys.executable)
    try:
        api = _Api()
    except Exception as exc:
        return "no NVIDIA driver API (%s)" % exc
    try:
        status = api("Initialize")
        if status != _OK:
            return "NvAPI_Initialize failed (%d)" % status
        session = ctypes.c_void_p()
        status = api("DRS_CreateSession", ctypes.byref(session))
        if status != _OK:
            return "CreateSession failed (%d)" % status
        try:
            status = api("DRS_LoadSettings", session)
            if status != _OK:
                return "LoadSettings failed (%d)" % status
            profile = ctypes.c_void_p()
            app = _Application()
            app.version = _ver(_Application, 4)
            found = api("DRS_FindApplicationByName", session, _uni(exe),
                        ctypes.byref(profile), ctypes.byref(app))
            if found != _OK:
                status = api("DRS_FindProfileByName", session,
                             _uni(PROFILE_NAME), ctypes.byref(profile))
                if status != _OK:
                    info = _Profile()
                    info.version = _ver(_Profile, 1)
                    info.profileName = _uni(PROFILE_NAME)
                    status = api("DRS_CreateProfile", session,
                                 ctypes.byref(info), ctypes.byref(profile))
                    if status != _OK:
                        return "CreateProfile failed (%d)" % status
                new_app = _Application()
                new_app.version = _ver(_Application, 4)
                new_app.appName = _uni(exe)
                new_app.userFriendlyName = _uni(PROFILE_NAME)
                status = api("DRS_CreateApplication", session, profile,
                             ctypes.byref(new_app))
                if status != _OK:
                    return "CreateApplication failed (%d)" % status
            changed = found != _OK
            skipped = []
            for setting_id, value, required in SETTINGS:
                status, did = _set(api, session, profile, setting_id, value)
                if status != _OK:
                    if required:
                        return "SetSetting 0x%08X failed (%d)" % (setting_id,
                                                                  status)
                    skipped.append("0x%08X (%d)" % (setting_id, status))
                    continue
                changed = changed or did
            note = (" (skipped %s)" % ", ".join(skipped)) if skipped else ""
            if not changed:
                return "profile already in place for %s%s" % (exe, note)
            status = api("DRS_SaveSettings", session)
            if status != _OK:
                return "SaveSettings failed (%d)" % status
            return "profile written for %s (V-Sync on)%s" % (exe, note)
        finally:
            api("DRS_DestroySession", session)
    except Exception as exc:                            # pragma: no cover
        return "error: %s" % exc


def ensure_profile_in_background() -> None:
    """Run ``ensure_profile`` off the GUI thread (loading the driver's
    settings database takes a moment) and, in the built app, note the result
    beside Cinema.exe."""
    if not sys.platform.startswith("win"):
        return
    import threading

    def run():
        result = ensure_profile()
        if getattr(sys, "frozen", False):
            try:
                folder = os.path.dirname(os.path.abspath(sys.executable))
                with open(os.path.join(folder, "nvidia-profile.txt"), "w",
                          encoding="utf-8") as f:
                    f.write(result + "\n")
            except OSError:
                pass

    threading.Thread(target=run, name="nvidia-profile", daemon=True).start()
