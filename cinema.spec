# PyInstaller recipe for Cinema.exe.  Run:  pyinstaller --noconfirm cinema.spec
# (build/cinema.ico is painted first by tools/make_icon.py)
import sys
from PyInstaller.utils.hooks import collect_submodules

sys.path.insert(0, SPECPATH)
# The background workers are started by name, so name them (and everything
# else in the app) explicitly.
hidden = sorted(set(collect_submodules("app") + [
    "app.local_data.worker",
    "app.online_data.worker",
    "vlc",
]))

a = Analysis(
    ["main.py"],
    pathex=["."],
    hiddenimports=hidden,
    excludes=["tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Cinema",
    icon="build/cinema.ico",
    console=False,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="Cinema", upx=False)
