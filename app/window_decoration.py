"""The decoration Windows draws AROUND a top-level window, and how to take it
off — §18.11.

**Windows 11 decorates every top-level window from outside the window's own
painting**, so nothing in a ``paintEvent`` can remove it and no Qt window flag
turns it off.  On a normal window that decoration is the entire point.  On the
player it is a white hairline traced around the film — once on the chrome
overlay (2026-08-31) and once on the main window in fullscreen (2026-09-02),
two HWNDs, the same line.  To the viewer neither is a window at all: one is a
rectangle of glass that has to be exactly the video, the other IS the video.

**There are TWO independent sources, and the first fix only addressed one**,
which is why the line survived it:

1. **DWM's border colour and corner rounding** (build 22000+) — two
   ``DwmSetWindowAttribute`` calls, ``set_dwm_decoration`` below.  The corner
   attribute rides with the border one on purpose: Win 11 rounds and borders
   top-level windows together, and a rounded corner on an overlay that must
   align pixel-for-pixel with a rectangle of film is the same bug wearing a
   different shape.
2. **``WS_THICKFRAME``** in the window's style word, which Qt leaves on
   frameless windows so they keep snapping and resizing, and which makes the
   window manager draw a resize border whatever DWM was told —
   ``strip_frame_styles`` below.  Only ``GWL_STYLE`` is touched: the
   *extended* style carries ``WS_EX_LAYERED``, ``WS_EX_TOOLWINDOW`` and
   ``WS_EX_NOACTIVATE``, and losing any of those costs transparency, the
   taskbar entry or §18.7's keymap.

The chrome takes both halves (``strip_overlay_decoration``).  The main window
takes the DWM half only: Qt manages that window's style word across
``showFullScreen``/``showNormal`` and it must not be edited underneath it.

**Every call returns a ``DecorationReport`` rather than raising.**  The first
version wrapped everything in ``except: pass``, so when the line survived it
nothing could say whether the call had failed, been refused by an older
Windows, or worked and been beside the point — and the only move left was
another guess.  A best-effort fix that cannot say whether it took effect is
not best-effort, it is unfalsifiable.  It is still non-fatal: a hairline is a
blemish and no blemish is worth taking the player down for.  A failure prints
one line to stderr per message per process (``warn_once``), so the console
the launcher keeps open says so rather than staying silent.

**And it is applied twice** (``now_and_once_mapped``): ``showEvent`` fires
BEFORE Windows has mapped the window, and DWM ignores these attributes on a
window it has not composited yet.  Two fixes in a row failed on that timing,
not on their content — the corners staying *rounded* was the tell that the
call was not reaching the HWND at all.

Off Windows every call is a no-op that says so in the report.
"""

import sys
from dataclasses import dataclass
from typing import Callable, Optional

from PySide6.QtCore import QTimer

# https://learn.microsoft.com/windows/win32/api/dwmapi/ne-dwmapi-dwmwindowattribute
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWA_BORDER_COLOR = 34
_DWMWA_COLOR_DEFAULT = 0xFFFFFFFF          # let DWM pick the border again
_DWMWA_COLOR_NONE = 0xFFFFFFFE             # suppress the border entirely
_DWMWCP_DEFAULT = 0                        # Windows decides the corners
_DWMWCP_DONOTROUND = 1                     # square corners, like the video

# https://learn.microsoft.com/windows/win32/winmsg/window-styles
_GWL_STYLE = -16
_WS_BORDER = 0x00800000
_WS_DLGFRAME = 0x00400000
_WS_THICKFRAME = 0x00040000
_FRAME_STYLES = _WS_BORDER | _WS_DLGFRAME | _WS_THICKFRAME
# SetWindowPos: change nothing but the frame.  Without SWP_FRAMECHANGED the
# style change is stored and the frame is never recalculated, so the border
# stays on screen and the fix looks like it did nothing.
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOZORDER = 0x0001, 0x0002, 0x0004
_SWP_NOACTIVATE, _SWP_FRAMECHANGED = 0x0010, 0x0020
_SWP_RECALCULATE_FRAME = (_SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOZORDER
                          | _SWP_NOACTIVATE | _SWP_FRAMECHANGED)

#: Whether this platform has a decoration to strip at all.
SUPPORTED = sys.platform.startswith("win")


@dataclass
class DecorationReport:
    """What one decoration call did — the evidence, kept rather than swallowed.

    ``skipped`` names the platform when there was nothing to ask.  On Windows
    the two HRESULTs land (``0`` is success), with the build number that says
    whether the attributes could have been honoured at all, and — for the
    overlay — the style word before and after.  ``error`` is the ``repr`` of
    anything that raised.
    """

    stripped: bool
    skipped: str = ""
    build: Optional[int] = None
    border_hr: Optional[int] = None
    corner_hr: Optional[int] = None
    style_before: str = ""
    style_after: str = ""
    error: str = ""

    @property
    def failed(self) -> bool:
        """Anything the caller should say out loud: a raise, or a DWM call
        that answered with a non-zero HRESULT.  A skipped platform is not a
        failure — there was nothing to do."""
        return bool(self.error or self.border_hr or self.corner_hr)


def set_dwm_decoration(hwnd: int, stripped: bool) -> DecorationReport:
    """Ask DWM to stop (``stripped``) or resume bordering and rounding ``hwnd``.

    ``stripped=False`` RESTORES the defaults (``DWMWA_COLOR_DEFAULT``,
    ``DWMWCP_DEFAULT``) rather than merely not stripping: the attributes are
    held per HWND and would otherwise survive the window's return to the
    desktop.
    """
    report = DecorationReport(stripped=stripped)
    if not SUPPORTED:
        report.skipped = sys.platform
        return report
    try:
        import ctypes
        report.build = getattr(sys.getwindowsversion(), "build", None)
        dwm = ctypes.windll.dwmapi
        colour = ctypes.c_uint(_DWMWA_COLOR_NONE if stripped
                               else _DWMWA_COLOR_DEFAULT)
        report.border_hr = dwm.DwmSetWindowAttribute(
            hwnd, _DWMWA_BORDER_COLOR, ctypes.byref(colour),
            ctypes.sizeof(colour))
        corner = ctypes.c_int(_DWMWCP_DONOTROUND if stripped
                              else _DWMWCP_DEFAULT)
        report.corner_hr = dwm.DwmSetWindowAttribute(
            hwnd, _DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(corner),
            ctypes.sizeof(corner))
    except Exception as exc:                    # pragma: no cover
        report.error = repr(exc)
    return report


def strip_frame_styles(hwnd: int, report: DecorationReport) -> DecorationReport:
    """Clear the frame bits of ``hwnd``'s style word — the second source.

    Recorded into ``report`` (the style word before and after) so one report
    tells the whole story of one window.  Never called on the main window:
    see the module docstring.
    """
    if not SUPPORTED:                           # pragma: no cover
        report.skipped = sys.platform
        return report
    try:
        import ctypes
        user32 = ctypes.windll.user32
        before = user32.GetWindowLongW(hwnd, _GWL_STYLE) & 0xFFFFFFFF
        after = before & ~_FRAME_STYLES
        report.style_before = "0x%08X" % before
        report.style_after = "0x%08X" % after
        if after != before:
            user32.SetWindowLongW(hwnd, _GWL_STYLE, after)
            user32.SetWindowPos(hwnd, 0, 0, 0, 0, 0, _SWP_RECALCULATE_FRAME)
    except Exception as exc:                    # pragma: no cover
        report.error = repr(exc)
    return report


def strip_overlay_decoration(hwnd: int) -> DecorationReport:
    """Both sources, for a window that is never meant to look like one.

    The style half is skipped when the DWM half already raised: the report
    then carries the first error rather than one wrapped in another.
    """
    report = set_dwm_decoration(hwnd, stripped=True)
    if report.skipped or report.error:
        return report
    return strip_frame_styles(hwnd, report)


_warned = set()


def warn_once(message: str, report: DecorationReport) -> bool:
    """One stderr line per ``message`` per process when ``report.failed``.

    Returns whether it printed.  Once, because the calls are re-issued on
    every show, and a console that repeats the same line four times a minute
    is a console nobody reads.
    """
    if not report.failed or message in _warned:
        return False
    _warned.add(message)
    print("cinema: %s — %r" % (message, report), file=sys.stderr, flush=True)
    return True


def now_and_once_mapped(apply: Callable[[], object]):
    """Call ``apply`` immediately and again on the next turn of the event loop.

    **The second call is the one that works on a first show**: ``showEvent``
    fires before Windows has mapped the window, and DWM ignores these
    attributes on a window it has not composited yet.  The immediate call is
    kept because it costs nothing and wins whenever the window is already
    mapped — every show after the first.
    """
    apply()
    QTimer.singleShot(0, apply)
