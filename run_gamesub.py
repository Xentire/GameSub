from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from gamesub.config import log_dir
from gamesub.version import APP_NAME, __version__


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


def _write_selftest_report(lines: list[str]) -> None:
    directory = log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "selftest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _selftest() -> int:
    """打包后的 exe 自检：验证 OCR 模型资源与抓帧原生库已正确打进包。"""
    from gamesub.config import project_root

    lines = [f"version={__version__}", f"root={project_root()}"]
    try:
        from windows_capture import WindowsCapture  # noqa: F401

        lines.append("windows_capture=ok")
        from gamesub.ocr import OcrService

        ocr = OcrService(threads=2)
        ocr.ensure_loaded()
        lines.append("ocr=ok")
    except Exception as exc:  # noqa: BLE001
        lines.append(f"error={exc!r}")
        try:
            _write_selftest_report(lines)
        except OSError:
            pass
        return 1
    try:
        _write_selftest_report(lines)
    except OSError:
        pass
    return 0


def main() -> int:
    setup_logging()
    if os.environ.get("GAMESUB_SELFTEST") == "1":
        return _selftest()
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
