"""Entry point: python main.py"""

from __future__ import annotations

import sys
from pathlib import Path

# Importing the WebEngine module before QApplication is created is required.
from PySide6.QtWebEngineCore import QWebEngineProfile  # noqa: F401
from PySide6.QtGui import QPalette, QColor
from PySide6.QtWidgets import QApplication

from app import WATERMARK
from app.main_window import MainWindow

PROJECT_DIR = Path(__file__).resolve().parent


def main() -> int:
    three = PROJECT_DIR / "frontend" / "vendor" / "three.min.js"
    if not three.exists():
        print(
            f"Missing {three}.\n"
            "Download it once with:\n"
            "  curl -L https://unpkg.com/three@0.160.0/build/three.min.js "
            f'-o "{three}"',
            file=sys.stderr,
        )
        return 1

    print(WATERMARK)

    app = QApplication(sys.argv)
    app.setApplicationName("3d-notes")

    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#18181b"))
    palette.setColor(QPalette.ColorRole.Base, QColor("#18181b"))
    palette.setColor(QPalette.ColorRole.Text, QColor("#c4c4cc"))
    palette.setColor(QPalette.ColorRole.WindowText, QColor("#c4c4cc"))
    app.setPalette(palette)

    window = MainWindow(PROJECT_DIR)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
