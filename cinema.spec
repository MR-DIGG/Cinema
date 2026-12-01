# PyInstaller recipe for Cinema.exe.  Run:  pyinstaller --noconfirm cinema.spec
# (build/cinema.ico is painted first by tools/make_icon.py)
from PyInstaller.utils.hooks import collect_submodules

hidden = collect_submodules("app") + ["vlc"]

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
