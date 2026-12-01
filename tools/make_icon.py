"""Write the app icon to an .ico file for the exe build.

The app paints its own icon (``app.tray.app_icon``); the exe needs it as a
file, so this paints it once at build time.

    python tools/make_icon.py build/cinema.ico
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "build/cinema.ico")
    app = QApplication([])  # noqa: F841 - painting needs one
    from app.shortcut import ico_bytes
    from app.tray import app_icon
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(ico_bytes(app_icon()))
    print("wrote", out, out.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
