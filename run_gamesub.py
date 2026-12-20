from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from gamesub.config import log_dir
from gamesub.version import APP_NAME


def setup_logging() -> None:
    directory = log_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(directory / "gamesub.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    except OSError:
        handler = logging.StreamHandler()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[handler],
    )


def main() -> int:
    setup_logging()
    from gamesub.windows import set_dpi_awareness

    set_dpi_awareness()

    from PySide6.QtWidgets import QApplication

    from gamesub.theme import STYLESHEET
    from gamesub.ui import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setStyleSheet(STYLESHEET)

    window = MainWindow()
    window.show()

    if os.environ.get("GAMESUB_SMOKE_TEST") == "1":
        from PySide6.QtCore import QTimer

        QTimer.singleShot(1500, window.close)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
