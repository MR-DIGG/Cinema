"""The double-clickable Cinéma — §11.11.  The icon file the app paints for
itself, and the two shortcuts that carry it: one in the Start Menu, one on the
desktop.

**Why a shortcut and not an executable.**  The app runs from source through
``pythonw.exe``, and that is the arrangement the whole tree is built on —
``Run Cinema.cmd``, the Run entry, the child workers all start the
interpreter on ``main.py``.  A frozen build would carry Python and Qt in a
second copy of a hundred megabytes and drift from the source the moment
either was edited.  What the user wants from "an app" on Windows is a thing
to double-click, an icon on it, and a taskbar button that pins and unpins
like every other program's.  A ``.lnk`` gives all three, and it is what the
Start Menu is made of.

**Why the icon is a file the app writes, not an asset.**  Every visual in
this project is painted (§6), and the app icon is the resume hero's play
mark (``tray.app_icon``).  A ``.lnk`` cannot carry a painted icon — it names
a file — so the app paints its icon INTO a file, ``cinema.ico`` in the data
folder, beside the stills cache and on the same terms: delete it and the next
boot paints it again.  Nothing in the source tree is an image.  The file holds
every size in ``theme.APP_ICON_SIZES`` as PNG entries (``ico_bytes``), which
Windows has read since Vista, and it is rewritten only when its bytes would
differ, so a boot costs one comparison.

**Why the shortcut carries the AppUserModelID.**  ``startup.set_app_user_
model_id`` names the process ``Cinema.Cinema`` so the taskbar shows the
window under its own button and icon.  Pinning is the other half: when the
user pins that button, Windows looks for a Start Menu shortcut with the SAME
id, and pins that.  A shortcut without the id pins as ``pythonw.exe`` — a
second button beside the running one, and one that opens a bare interpreter.
So both shortcuts carry ``System.AppUserModel.ID`` = ``Cinema.Cinema``
through ``IPropertyStore``, and the Start Menu one is kept whether or not the
desktop one is wanted: it is the app's identity to Windows, not a convenience.

**Two ways to write one, in order.**  ``IShellLinkW`` + ``IPersistFile`` +
``IPropertyStore`` through ``ctypes`` — the shell's own API, no dependency,
and the only way to set the id.  If that raises, ``WScript.Shell`` through
PowerShell writes the same shortcut without the id, and the report says which
route it took (``route``): a shortcut that pins imperfectly is better than no
shortcut, and a report that names the fallback is what lets the COM path be
fixed.  Off Windows both are no-ops that say so.

**Everything reports; nothing raises** — ``window_decoration``'s rule and
``startup``'s.  ``Shortcuts.reconcile`` runs at every boot: the Start Menu
shortcut is written when missing or stale (a moved folder, a reinstalled
Python, a data folder that moved the icon), the desktop one when the switch
says On.  The switch is the state — Off deletes the desktop shortcut, On makes
it — exactly the Run entry's model one screen row up.
"""

from __future__ import annotations

import ctypes
import os
import struct
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QBuffer, QIODevice, QSize

from . import theme
from .startup import APP_USER_MODEL_ID, FROZEN, main_script, windowed_python

#: Whether this platform has a shell to write shortcuts into.
SUPPORTED = sys.platform.startswith("win")

#: The icon file, in the data folder.
ICON_FILE = "cinema.ico"
#: The shortcut's file name — Windows shows it without the extension.
SHORTCUT_FILE = "%s.lnk" % theme.APP_NAME

#: Known folders (``SHGetKnownFolderPath``): the desktop as the user sees it —
#: which may be redirected into OneDrive — and the per-user Start Menu
#: programs folder.  ``%USERPROFILE%\Desktop`` is wrong on a redirected
#: desktop, which is why the shell is asked rather than the environment.
FOLDERID_DESKTOP = "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"
FOLDERID_PROGRAMS = "{A77F5D77-2E2B-44C3-A6A2-ABA601054A51}"

#: The sentences the Startup screen prints for the shortcuts, in one place.
NOT_SUPPORTED_TEXT = "Windows only — no shortcut to make on this system."
NONE_TEXT = "No shortcut yet."
MENU_ONLY_TEXT = "Shortcut in the Start Menu; the desktop one is off."
BOTH_TEXT = "Shortcuts in the Start Menu and on the desktop."
STALE_SUFFIX = "  One points at an older folder — the next start repairs it."
FALLBACK_SUFFIX = "  Written without the taskbar identity (PowerShell fallback)."
FAILED_TEXT = "Could not write the shortcut: %s"


# ---------------------------------------------------------------- the icon

def ico_bytes(icon) -> bytes:
    """An ``.ico`` holding ``icon`` at every size in ``theme.APP_ICON_SIZES``.

    PNG entries rather than the BMP-with-mask form: Windows reads them since
    Vista, Qt writes PNG, and a hand-rolled mask for eight sizes is the
    kind of code that is wrong at one of them.  The directory is the ICO
    format's own: a 6-byte header, one 16-byte entry per image (width and
    height as bytes, where 0 means 256), then the images.  Deterministic for
    one icon, which is what makes ``write_icon``'s comparison meaningful.
    """
    entries = []
    for side in theme.APP_ICON_SIZES:
        image = icon.pixmap(QSize(side, side)).toImage()
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        image.save(buf, "PNG")
        entries.append((side, bytes(buf.data())))
        buf.close()
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    directory = b""
    for side, png in entries:
        directory += struct.pack("<BBBBHHII", side % 256, side % 256, 0, 0,
                                 1, 32, len(png), offset)
        offset += len(png)
    return header + directory + b"".join(png for _side, png in entries)


@dataclass
class IconReport:
    path: str
    written: bool = False
    error: str = ""

    @property
    def failed(self) -> bool:
        return bool(self.error)


def write_icon(icon, path) -> IconReport:
    """Paint ``icon`` into ``path`` unless the file already holds exactly
    those bytes.  A failure is reported, never raised: a shortcut without an
    icon is a blemish, and no blemish is worth stopping a boot for."""
    path = Path(path)
    report = IconReport(path=str(path))
    try:
        data = ico_bytes(icon)
        if path.is_file() and path.read_bytes() == data:
            return report
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".ico.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        report.written = True
    except Exception as exc:
        report.error = repr(exc)
    return report


# ------------------------------------------------------------- the spec

@dataclass(frozen=True)
class ShortcutSpec:
    """What one ``.lnk`` holds.  ``arguments`` is the quoted ``main.py``
    alone — a double-click is the VISIBLE way in, so no ``--hidden``."""

    target: str
    arguments: str
    working_dir: str
    icon: str
    description: str
    app_id: str

    def same_as(self, other) -> bool:
        """Equal as Windows reads paths — case-insensitively — so a shortcut
        read back with a different drive-letter case is not called stale."""
        if other is None:
            return False
        norm = os.path.normcase
        return (norm(self.target) == norm(other.target)
                and norm(self.arguments) == norm(other.arguments)
                and norm(self.working_dir) == norm(other.working_dir)
                and norm(self.icon) == norm(other.icon)
                and self.app_id == other.app_id)


def wanted_shortcut(icon_path, executable: Optional[str] = None) -> ShortcutSpec:
    """The shortcut both places should hold: ``pythonw.exe`` on ``main.py``,
    from the project root, wearing ``icon_path``, named to the shell."""
    if FROZEN and executable is None:
        # The built app: the shortcut opens ``Cinema.exe`` itself.
        exe = Path(sys.executable)
        return ShortcutSpec(target=str(exe), arguments="",
                            working_dir=str(exe.parent),
                            icon=str(icon_path),
                            description=theme.APP_NAME,
                            app_id=APP_USER_MODEL_ID)
    return ShortcutSpec(target=str(windowed_python(executable)),
                        arguments='"%s"' % main_script(),
                        working_dir=str(main_script().parent),
                        icon=str(icon_path),
                        description=theme.APP_NAME,
                        app_id=APP_USER_MODEL_ID)


# ---------------------------------------------------------- the folders

def known_folder(folder_id: str) -> Optional[Path]:
    """``SHGetKnownFolderPath`` for one ``FOLDERID_*``, or ``None`` off
    Windows or when the shell cannot say."""
    if not SUPPORTED:
        return None
    try:
        guid = _guid(folder_id)
        out = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(guid), 0, None, ctypes.byref(out))
        if hr != 0 or not out.value:
            return None
        path = Path(out.value)
        ctypes.windll.ole32.CoTaskMemFree(out)
        return path
    except Exception:
        return None


def desktop_shortcut_path() -> Optional[Path]:
    folder = known_folder(FOLDERID_DESKTOP)
    if folder is None and not SUPPORTED:
        home = Path.home() / "Desktop"
        folder = home if home.is_dir() else None
    return folder / SHORTCUT_FILE if folder is not None else None


def start_menu_shortcut_path() -> Optional[Path]:
    folder = known_folder(FOLDERID_PROGRAMS)
    if folder is None:
        appdata = os.environ.get("APPDATA")
        if appdata:
            folder = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    return folder / SHORTCUT_FILE if folder is not None else None


# ----------------------------------------------------------- the stores

class DictShortcutStore:
    """``WinShortcutStore``'s three methods over a dict — the seam the smoke
    test drives the reconcile logic through, and the only way it runs off
    Windows.  ``route`` says which writer a report would name."""

    route = "dict"

    def __init__(self):
        self.entries: dict = {}

    def read(self, path) -> Optional[ShortcutSpec]:
        return self.entries.get(str(path))

    def write(self, path, spec: ShortcutSpec) -> str:
        self.entries[str(path)] = spec
        return self.route

    def delete(self, path) -> None:
        self.entries.pop(str(path), None)


# --- the COM half: IShellLinkW, IPersistFile, IPropertyStore ---------------
# https://learn.microsoft.com/windows/win32/api/shobjidl_core/nn-shobjidl_core-ishelllinkw
_CLSID_SHELL_LINK = "{00021401-0000-0000-C000-000000000046}"
_IID_ISHELL_LINK_W = "{000214F9-0000-0000-C000-000000000046}"
_IID_IPERSIST_FILE = "{0000010B-0000-0000-C000-000000000046}"
_IID_IPROPERTY_STORE = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
_PKEY_APP_USER_MODEL_ID = ("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}", 5)
_CLSCTX_INPROC_SERVER = 1
_VT_LPWSTR = 31
_STGM_READ = 0
_BUFFER = 32768
# Vtable slots, after IUnknown's three.
_SL_SET_DESCRIPTION, _SL_SET_WORKING_DIR, _SL_SET_ARGUMENTS = 7, 9, 11
_SL_SET_ICON, _SL_SET_PATH = 17, 20
_SL_GET_PATH, _SL_GET_DESCRIPTION, _SL_GET_WORKING_DIR = 3, 6, 8
_SL_GET_ARGUMENTS, _SL_GET_ICON = 10, 16
_PF_LOAD, _PF_SAVE = 5, 6
_PS_GET_VALUE, _PS_SET_VALUE, _PS_COMMIT = 5, 6, 7
_IU_QUERY_INTERFACE, _IU_RELEASE = 0, 2


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_uint8 * 8)]


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_uint32)]


class _PROPVARIANT(ctypes.Structure):
    """``tagPROPVARIANT``: the four words, then a 16-byte union of which only
    the ``VT_LPWSTR`` member is read or written here."""
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort),
                ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("pwszVal", ctypes.c_wchar_p), ("pad", ctypes.c_void_p)]


def _guid(text: str) -> _GUID:
    """A ``{...}`` string as the shell's ``GUID`` — ``bytes_le`` is exactly
    the struct's memory order."""
    guid = _GUID()
    ctypes.memmove(ctypes.byref(guid), uuid.UUID(text).bytes_le, 16)
    return guid


def _app_id_key() -> _PROPERTYKEY:
    key = _PROPERTYKEY()
    key.fmtid = _guid(_PKEY_APP_USER_MODEL_ID[0])
    key.pid = _PKEY_APP_USER_MODEL_ID[1]
    return key


def _com_method(ptr, index: int, *argtypes):
    """The ``index``th slot of ``ptr``'s vtable as a callable that raises
    ``OSError`` on a failing HRESULT (``ctypes.HRESULT``'s own check)."""
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    slot = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *argtypes)
    fn = proto(slot)
    return lambda *args: fn(ptr, *args)


class WinShortcutStore:
    """The real thing.  Each call is one COM conversation: create the
    ``ShellLink`` object, talk to its three interfaces, release everything.
    ``CoInitialize`` is asked each time and ``S_FALSE`` (already initialised
    — Qt does it on the GUI thread) is not an error."""

    route = "com"

    def _link(self):
        ole32 = ctypes.windll.ole32
        ole32.CoInitialize(None)
        ptr = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(_guid(_CLSID_SHELL_LINK)), None,
                                    _CLSCTX_INPROC_SERVER,
                                    ctypes.byref(_guid(_IID_ISHELL_LINK_W)),
                                    ctypes.byref(ptr))
        if hr != 0 or not ptr.value:
            raise OSError(hr, "CoCreateInstance(ShellLink) failed")
        return ptr

    @staticmethod
    def _query(ptr, iid: str):
        out = ctypes.c_void_p()
        _com_method(ptr, _IU_QUERY_INTERFACE, ctypes.c_void_p, ctypes.c_void_p)(
            ctypes.byref(_guid(iid)), ctypes.byref(out))
        return out

    @staticmethod
    def _release(ptr):
        if ptr is not None and ptr.value:
            proto = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
            vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
            slot = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))[_IU_RELEASE]
            proto(slot)(ptr)

    def read(self, path) -> Optional[ShortcutSpec]:
        path = Path(path)
        if not path.is_file():
            return None
        link = store = persist = None
        try:
            link = self._link()
            persist = self._query(link, _IID_IPERSIST_FILE)
            _com_method(persist, _PF_LOAD, ctypes.c_wchar_p, ctypes.c_uint32)(
                str(path), _STGM_READ)
            buf = ctypes.create_unicode_buffer(_BUFFER)
            _com_method(link, _SL_GET_PATH, ctypes.c_wchar_p, ctypes.c_int,
                        ctypes.c_void_p, ctypes.c_uint32)(buf, _BUFFER, None, 0)
            target = buf.value
            _com_method(link, _SL_GET_ARGUMENTS, ctypes.c_wchar_p, ctypes.c_int)(
                buf, _BUFFER)
            arguments = buf.value
            _com_method(link, _SL_GET_WORKING_DIR, ctypes.c_wchar_p, ctypes.c_int)(
                buf, _BUFFER)
            working_dir = buf.value
            index = ctypes.c_int(0)
            _com_method(link, _SL_GET_ICON, ctypes.c_wchar_p, ctypes.c_int,
                        ctypes.c_void_p)(buf, _BUFFER, ctypes.byref(index))
            icon = buf.value
            _com_method(link, _SL_GET_DESCRIPTION, ctypes.c_wchar_p, ctypes.c_int)(
                buf, _BUFFER)
            description = buf.value
            app_id = ""
            store = self._query(link, _IID_IPROPERTY_STORE)
            value = _PROPVARIANT()
            key = _app_id_key()
            _com_method(store, _PS_GET_VALUE, ctypes.c_void_p, ctypes.c_void_p)(
                ctypes.byref(key), ctypes.byref(value))
            if value.vt == _VT_LPWSTR and value.pwszVal:
                app_id = str(value.pwszVal)
            ctypes.windll.ole32.PropVariantClear(ctypes.byref(value))
            return ShortcutSpec(target, arguments, working_dir, icon,
                                description, app_id)
        finally:
            self._release(store)
            self._release(persist)
            self._release(link)

    def write(self, path, spec: ShortcutSpec) -> str:
        try:
            self._write_com(path, spec)
            return "com"
        except Exception as com_error:
            try:
                self._write_powershell(path, spec)
            except Exception as ps_error:
                raise OSError("COM: %r; PowerShell: %r" % (com_error, ps_error))
            return "powershell"

    def _write_com(self, path, spec: ShortcutSpec) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        link = store = persist = None
        try:
            link = self._link()
            _com_method(link, _SL_SET_PATH, ctypes.c_wchar_p)(spec.target)
            _com_method(link, _SL_SET_ARGUMENTS, ctypes.c_wchar_p)(spec.arguments)
            _com_method(link, _SL_SET_WORKING_DIR, ctypes.c_wchar_p)(spec.working_dir)
            _com_method(link, _SL_SET_ICON, ctypes.c_wchar_p, ctypes.c_int)(spec.icon, 0)
            _com_method(link, _SL_SET_DESCRIPTION, ctypes.c_wchar_p)(spec.description)
            store = self._query(link, _IID_IPROPERTY_STORE)
            value = _PROPVARIANT()
            value.vt = _VT_LPWSTR
            value.pwszVal = spec.app_id
            key = _app_id_key()
            _com_method(store, _PS_SET_VALUE, ctypes.c_void_p, ctypes.c_void_p)(
                ctypes.byref(key), ctypes.byref(value))
            _com_method(store, _PS_COMMIT)()
            persist = self._query(link, _IID_IPERSIST_FILE)
            _com_method(persist, _PF_SAVE, ctypes.c_wchar_p, ctypes.c_int)(
                str(path), 1)
        finally:
            self._release(store)
            self._release(persist)
            self._release(link)

    @staticmethod
    def _write_powershell(path, spec: ShortcutSpec) -> None:
        """``WScript.Shell`` through PowerShell — the same four properties,
        no ``AppUserModel.ID`` (the COM object does not expose it).  A
        hidden window, because the caller may be ``pythonw`` and a console
        flashing at boot is the thing the whole arrangement avoids."""
        def q(text: str) -> str:
            return "'" + str(text).replace("'", "''") + "'"

        script = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);"
                  "$s.TargetPath=%s;$s.Arguments=%s;$s.WorkingDirectory=%s;"
                  "$s.IconLocation=%s;$s.Description=%s;$s.Save()"
                  % (q(str(path)), q(spec.target), q(spec.arguments),
                     q(spec.working_dir), q(spec.icon + ",0"), q(spec.description)))
        create_no_window = 0x08000000
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive",
                        "-ExecutionPolicy", "Bypass", "-Command", script],
                       check=True, capture_output=True, timeout=60,
                       creationflags=create_no_window)

    def delete(self, path) -> None:
        path = Path(path)
        if path.is_file():
            path.unlink()


def platform_store():
    """``WinShortcutStore()`` where there is a shell, ``None`` where there is
    not — and ``None`` is a state the report knows how to describe."""
    return WinShortcutStore() if SUPPORTED else None


# ------------------------------------------------------------- the report

@dataclass
class ShortcutReport:
    """What the two shortcuts hold NOW, beside what they should.  ``route``
    names the writer the last write went through (``com``, ``powershell``,
    ``dict``), so a fallback is visible on the screen and not only in a
    log nobody opens."""

    supported: bool
    start_menu: str = ""
    desktop: str = ""
    start_menu_present: bool = False
    desktop_present: bool = False
    start_menu_stale: bool = False
    desktop_stale: bool = False
    route: str = ""
    note: str = ""
    error: str = ""

    @property
    def failed(self) -> bool:
        return bool(self.error)

    @property
    def stale(self) -> bool:
        return self.start_menu_stale or self.desktop_stale

    def describe(self) -> str:
        if self.failed:
            return FAILED_TEXT % self.error
        if not self.supported:
            return NOT_SUPPORTED_TEXT
        if self.start_menu_present and self.desktop_present:
            text = BOTH_TEXT
        elif self.start_menu_present:
            text = MENU_ONLY_TEXT
        else:
            text = NONE_TEXT
        if self.stale:
            text += STALE_SUFFIX
        if self.route == "powershell":
            text += FALLBACK_SUFFIX
        if self.note:
            text += "  (%s)" % self.note
        return text


class Shortcuts:
    """The two shortcuts, read and written through one store object.

    ``reconcile(desktop_enabled)`` runs at every boot and writes what is
    missing or stale — the Start Menu shortcut always, the desktop one when
    the switch says On — and never deletes.  ``set_desktop`` is the switch:
    On writes the desktop shortcut afresh, Off removes it.  Both return a
    second ``read``, never the intent, for ``StartupRegistration``'s reason.
    The paths are seams so the smoke test lays its own out; on Windows they
    are the shell's own answers.
    """

    def __init__(self, store=None, icon_path=None, start_menu_path=None,
                 desktop_path=None):
        self.store = store if store is not None else platform_store()
        self.icon_path = Path(icon_path) if icon_path else None
        self.start_menu_path = (Path(start_menu_path) if start_menu_path
                                else start_menu_shortcut_path())
        self.desktop_path = (Path(desktop_path) if desktop_path
                             else desktop_shortcut_path())
        self._route = ""

    def wanted(self) -> ShortcutSpec:
        return wanted_shortcut(self.icon_path or "")

    def read(self) -> ShortcutReport:
        if self.store is None or self.start_menu_path is None:
            return ShortcutReport(supported=False)
        report = ShortcutReport(supported=True, route=self._route,
                                start_menu=str(self.start_menu_path),
                                desktop=str(self.desktop_path or ""))
        wanted = self.wanted()
        report.start_menu_present, report.start_menu_stale = self._held(
            self.start_menu_path, wanted, report)
        if self.desktop_path is not None:
            report.desktop_present, report.desktop_stale = self._held(
                self.desktop_path, wanted, report)
        return report

    def _held(self, path, wanted, report):
        """``(present, stale)`` for one path.  A read that raises is not a
        failure of the shortcut — the file may be fine and the reader broken
        — so it counts as present-if-the-file-is and STALE, which makes
        ``reconcile`` write it again through whichever route works, and the
        note says what could not be read."""
        try:
            held = self.store.read(path)
        except Exception as exc:
            report.note = "could not read %s back: %r" % (Path(path).name, exc)
            return Path(path).is_file(), True
        return held is not None, held is not None and not wanted.same_as(held)

    def _write(self, path) -> str:
        error = ""
        try:
            self._route = self.store.write(path, self.wanted())
        except Exception as exc:
            error = repr(exc)
        return error

    def reconcile(self, desktop_enabled: bool) -> ShortcutReport:
        report = self.read()
        if not report.supported or report.failed:
            return report
        error = ""
        if not report.start_menu_present or report.start_menu_stale:
            error = self._write(self.start_menu_path)
        if (desktop_enabled and self.desktop_path is not None
                and (not report.desktop_present or report.desktop_stale)):
            error = self._write(self.desktop_path) or error
        report = self.read()
        if error and not report.error:
            report.error = error
        return report

    def set_desktop(self, enabled: bool) -> ShortcutReport:
        report = self.read()
        if not report.supported or self.desktop_path is None:
            return report
        error = ""
        try:
            if enabled:
                self._route = self.store.write(self.desktop_path, self.wanted())
            else:
                self.store.delete(self.desktop_path)
        except Exception as exc:
            error = repr(exc)
        report = self.read()
        if error and not report.error:
            report.error = error
        return report
