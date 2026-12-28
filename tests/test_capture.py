from __future__ import annotations

import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gamesub import capture  # noqa: E402


class _FakeCapture:
    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.frame_handler = None
        self.closed_handler = None
        self.control = _FakeControl()

    def event(self, handler):
        if handler.__name__ == "on_frame_arrived":
            self.frame_handler = handler
        elif handler.__name__ == "on_closed":
            self.closed_handler = handler
        return handler

    def start_free_threaded(self):
        return self.control


class _FakeControl:
    def __init__(self) -> None:
        self.stopped = False
        self._finished = False

    def stop(self) -> None:
        self.stopped = True
        self._finished = True

    def is_finished(self) -> bool:
        return self._finished


def _bare_wgc(min_update_interval_ms=None):
    wgc = object.__new__(capture.WGCCapture)
    wgc.hwnd = 123
    wgc.title = "Test Game"
    wgc._min_update_interval_ms = min_update_interval_ms
    wgc._lock = threading.Lock()
    wgc._latest = None
    wgc._latest_ts = 0.0
    wgc._closed = False
    wgc._control = None
    wgc._thread = None
    return wgc


class CaptureTests(unittest.TestCase):
    def test_build_capture_requests_minimum_update_interval(self):
        seen: list[dict] = []

        def factory(**kwargs):
            seen.append(kwargs)
            return _FakeCapture(**kwargs)

        wgc = _bare_wgc(60)
        wgc._build_capture(factory)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].get("window_hwnd"), 123)
        self.assertEqual(seen[0].get("minimum_update_interval"), 60)

    def test_build_capture_falls_back_when_interval_unsupported(self):
        seen: list[dict] = []

        def factory(**kwargs):
            seen.append(kwargs)
            if "minimum_update_interval" in kwargs:
                raise TypeError("unsupported")
            return _FakeCapture(**kwargs)

        wgc = _bare_wgc(60)
        built = wgc._build_capture(factory)
        self.assertIsInstance(built, _FakeCapture)
        self.assertNotIn("minimum_update_interval", seen[-1])

    def test_start_stores_control_and_close_stops_session(self):
        wgc = _bare_wgc(60)
        fake = _FakeCapture(window_hwnd=123)
        wgc._capture = fake
        wgc.start()
        self.assertIs(wgc._control, fake.control)
        wgc.close()
        self.assertTrue(fake.control.stopped)
        self.assertIsNone(wgc._control)

    def test_env_forces_printwindow_backend(self):
        old = os.environ.get("GAMESUB_CAPTURE")
        os.environ["GAMESUB_CAPTURE"] = "printwindow"
        try:
            cap = capture.create_capture(123, "Test Game")
            self.assertIsInstance(cap, capture.PrintWindowCapture)
        finally:
            if old is None:
                os.environ.pop("GAMESUB_CAPTURE", None)
            else:
                os.environ["GAMESUB_CAPTURE"] = old

    def test_create_capture_passes_interval_to_wgc(self):
        fake = mock.MagicMock()
        with mock.patch.object(capture, "WGCCapture", return_value=fake) as patched:
            result = capture.create_capture(123, "Test Game", min_update_interval_ms=60)
        self.assertIs(result, fake)
        patched.assert_called_once_with(123, "Test Game", min_update_interval_ms=60)


if __name__ == "__main__":
    unittest.main()
