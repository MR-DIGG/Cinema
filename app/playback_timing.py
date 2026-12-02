"""Smooth frame timing while a film plays — Windows only.

**Why this exists (2026-12-02).**  Ian saw tearing/judder in Cinéma on every
video output (Direct3D 11, Direct3D 9, OpenGL), with the controls hidden and
Share screen off — while the same file played clean in VLC itself.  libVLC is
the same DLL in both, so the difference is the *process* it runs in, and two
process-wide Windows settings fit that exactly:

1. **The system timer resolution.**  libVLC decides *when* to show each frame
   and then sleeps until that moment.  Windows' default timer ticks every
   ~15.6 ms, so a sleep can overshoot by most of a frame and frames land on
   the screen unevenly.  Media players ask for 1 ms with ``timeBeginPeriod``.
   Since Windows 10 2004 that request is **per process**: VLC.exe's own
   request does nothing for Cinema.exe, which never made one.

2. **Power throttling (EcoQoS).**  Cinéma starts with Windows and lives in
   the tray, which is exactly the kind of process Windows 11 slows down and
   whose timer requests it is allowed to ignore.  Opting out with
   ``SetProcessInformation(ProcessPowerThrottling)`` keeps both the speed and
   the 1 ms timer while a film is up.

Both are held only while a player exists (``acquire`` on play, ``release``
on halt), so the tray app costs nothing on battery when nothing is playing.
Everything here is best-effort: any failure is swallowed, and off Windows
every call is a no-op.
"""

from __future__ import annotations

import sys

_IS_WINDOWS = sys.platform.startswith("win")

#: ``PROCESS_POWER_THROTTLING_*`` from processthreadsapi.h.
_PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
_PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
_PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION = 0x4
_PROCESS_POWER_THROTTLING = 4          # PROCESS_INFORMATION_CLASS value

_held = False


def _set_power_throttling(allow: bool) -> bool:
    import ctypes
    from ctypes import wintypes

    class _State(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG),
                    ("ControlMask", wintypes.ULONG),
                    ("StateMask", wintypes.ULONG)]

    mask = (_PROCESS_POWER_THROTTLING_EXECUTION_SPEED
            | _PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION)
    # ControlMask 0 hands the decision back to Windows; ControlMask set with
    # StateMask 0 says "never throttle these".
    state = _State(_PROCESS_POWER_THROTTLING_CURRENT_VERSION,
                   0 if allow else mask, 0)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = getattr(kernel32, "SetProcessInformation", None)
    if fn is None:                                   # before Windows 8
        return False
    fn.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                   wintypes.DWORD]
    fn.restype = wintypes.BOOL
    return bool(fn(kernel32.GetCurrentProcess(), _PROCESS_POWER_THROTTLING,
                   ctypes.byref(state), ctypes.sizeof(state)))


def _set_timer_period(on: bool) -> bool:
    import ctypes
    winmm = ctypes.WinDLL("winmm")
    fn = winmm.timeBeginPeriod if on else winmm.timeEndPeriod
    return fn(1) == 0                                # TIMERR_NOERROR


def acquire() -> None:
    """Called when a player starts.  Idempotent: a second call while held
    does nothing, so episode steps cannot stack timer requests."""
    global _held
    if _held or not _IS_WINDOWS:
        return
    _held = True
    for step in (lambda: _set_power_throttling(False),
                 lambda: _set_timer_period(True)):
        try:
            step()
        except Exception:
            pass


def release() -> None:
    """Called when the player is halted.  Safe to call when not held."""
    global _held
    if not _held or not _IS_WINDOWS:
        return
    _held = False
    for step in (lambda: _set_timer_period(False),
                 lambda: _set_power_throttling(True)):
        try:
            step()
        except Exception:
            pass


def is_held() -> bool:
    return _held
