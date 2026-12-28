# Cinéma

A personal media player for Windows. Point it at the folders where your films
and shows live, and Cinéma turns them into a browsable library with pictures,
credits and genres, then plays them with VLC.

![The Cinéma home page](docs/images/home.png)

## What it does

- **Home** shows what you were watching, your watchlist and your Top 4 films.
- **Explore** sorts the whole library into rows by genre, decade and director,
  with filters, search and an "I can't choose" button that picks for you.
- **Log** keeps a diary of what you watched and when.
- **Library matching** scans your folders, works out what each file is, and
  fills in details from Wikidata and IMDb's public datasets.
- **Runs quietly** from the system tray and starts with Windows.
- **Truly** (Ian's offline assistant) can use Cinéma in the background:
  see [Truly](#truly) below.
- **Remote** lets another screen on your home network browse and play your
  library.

![The Explore page](docs/images/explore.png)

*Screenshots are from the automated test, so the titles are placeholders.*

## Download

Get **[Cinema-windows.zip](https://github.com/MR-DIGG/Cinema/releases/download/latest/Cinema-windows.zip)**
from the [latest release](https://github.com/MR-DIGG/Cinema/releases/tag/latest).
Unzip it anywhere, keeping `Cinema.exe` next to its `_internal` folder, and run
`Cinema.exe`.

You also need:

- **[VLC](https://www.videolan.org/vlc/)** (64-bit) for playback.
- **[FFmpeg](https://ffmpeg.org/download.html)**, with `ffprobe` on your PATH,
  for reading resolution, HDR and running time from your files.

A fresh build is made automatically every time the code changes.

## Truly

Cinéma opens a small door for **Truly**, Ian's assistant, on this PC only
(`127.0.0.1:49770`, with a secret made on first run). On first run the built
app writes `truly-connection.toml` into
`Documents\Claude\Projects\Truly\connections\cinema\`, and Truly asks Ian to
approve it.

What Truly may do, and nothing else:

| Command | What it does | Kind |
|---|---|---|
| `read_watch_log` | Reads the film and TV diaries (Log page), listed separately. Never writes them. | looks |
| `list_watchlist` | Lists the watchlist. | looks |
| `add_to_watchlist` | Adds a title from the library to the watchlist. | adds |
| `remove_from_watchlist` | Takes a title off the watchlist. | removes |
| `scan_library` / `probe_library` / `match_library` | Presses Scan, Probe or Match in Manage Data. | changes |

When Truly changes something while Cinéma is open, a line along the bottom of
the window says what she did. After a Scan, Probe or Match she ran, it asks
you to **Refresh** rather than reloading the library under you. Truly can
start Cinéma with `--truly-background` (tray icon only, no window) and close
it again, but never closes a Cinéma you opened yourself. The code is in
`app/truly.py`.

## For developers

Cinéma is written in Python with PySide6 (Qt 6) and python-vlc.

```bash
pip install -r requirements.txt
python main.py
```

Run the headless test, which also saves screenshots of every window to
`smoke_shots/`:

```bash
QT_QPA_PLATFORM=offscreen python tests/smoke_test.py
```

Build `Cinema.exe` locally:

```bash
pip install -r requirements.txt pyinstaller
python tools/make_icon.py build/cinema.ico
pyinstaller --noconfirm cinema.spec
```

### What's where

| Folder | Contents |
|---|---|
| `app/` | The application |
| `app/local_data/` | Scanning and matching your media folders |
| `app/online_data/` | Building the film and TV catalogue |
| `docs/` | [`LAYOUT.md`](docs/LAYOUT.md), the full design reference, plus screenshots and archived design notes |
| `scripts/` | Windows launchers: run from source with a console, or open the data folder |
| `tests/` | The headless smoke test |
| `tools/` | Build helpers: the icon painter and the start check |
