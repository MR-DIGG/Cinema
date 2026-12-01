# Cinéma

A personal desktop media player for Windows (PySide6 + libVLC).

## Getting the app

Every change pushed to `main` is built into a ready-to-run Windows app by
GitHub Actions (`.github/workflows/build.yml`), checked that it starts, and
published as the **latest** release: `Cinema-windows.zip`, holding
`Cinema.exe` and its `_internal` folder. Unzip both side by side and run
`Cinema.exe`.

Needs VLC installed (for playback) and, for media details, `ffprobe`/`ffmpeg`
as before.

## Running from source

    pip install -r requirements.txt
    python main.py

## Building locally

    pip install -r requirements.txt pyinstaller
    python tools/make_icon.py build/cinema.ico
    pyinstaller --noconfirm cinema.spec
