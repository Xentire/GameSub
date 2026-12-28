from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from ctypes import wintypes

import numpy as np

from . import windows

_logger = logging.getLogger("gamesub.capture")

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

PRIORITY = 0


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_user32.PrintWindow.restype = wintypes.BOOL
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.POINTER(_BitmapInfoHeader),
    wintypes.UINT,
]
_gdi32.GetDIBits.restype = ctypes.c_int


class PrintWindowCapture:
    """GDI PrintWindow 兜底抓帧：对普通窗口/部分 D3D 窗口有效，速度较慢。"""

    def __init__(self, hwnd: int) -> None:
        self.hwnd = int(hwnd)

    def start(self) -> None:
        pass

    def close(self) -> None:
        pass

    def grab(self) -> np.ndarray | None:
        rect = windows.get_client_rect(self.hwnd)
        if rect is None:
            return None
        _, _, width, height = rect
        hdc = _user32.GetDC(wintypes.HWND(self.hwnd))
        if not hdc:
            return None
        mem_dc = _gdi32.CreateCompatibleDC(hdc)
        bitmap = _gdi32.CreateCompatibleBitmap(hdc, width, height)
        old = _gdi32.SelectObject(mem_dc, bitmap)
        try:
            # PW_CLIENTONLY (1) | PW_RENDERFULLCONTENT (2)
            if not _user32.PrintWindow(wintypes.HWND(self.hwnd), mem_dc, 3):
                return None
            header = _BitmapInfoHeader()
            header.biSize = ctypes.sizeof(_BitmapInfoHeader)
            header.biWidth = width
            header.biHeight = -height  # top-down
            header.biPlanes = 1
            header.biBitCount = 32
            header.biCompression = 0
            buffer = ctypes.create_string_buffer(width * height * 4)
            lines = _gdi32.GetDIBits(mem_dc, bitmap, 0, height, buffer, ctypes.byref(header), 0)
            if lines == 0:
                return None
            frame = np.frombuffer(buffer, dtype=np.uint8).reshape(height, width, 4)
            return frame[:, :, :3].copy()
        finally:
            _gdi32.SelectObject(mem_dc, old)
            _gdi32.DeleteObject(bitmap)
            _gdi32.DeleteDC(mem_dc)
            _user32.ReleaseDC(wintypes.HWND(self.hwnd), hdc)


class WGCCapture:
    """Windows Graphics Capture 抓帧，游戏窗口首选（需 windows-capture 库）。"""

    def __init__(self, hwnd: int, title: str = "", min_update_interval_ms: int | None = None) -> None:
        from windows_capture import WindowsCapture  # 延迟导入，便于兜底

        self.hwnd = int(hwnd)
        self.title = title
        self._min_update_interval_ms = min_update_interval_ms
        self._lock = threading.Lock()
        self._latest: np.ndarray | None = None
        self._latest_ts = 0.0
        self._closed = False
        self._control = None
        self._thread: threading.Thread | None = None
        self._capture = self._build_capture(WindowsCapture)

    def _build_capture(self, WindowsCapture):
        errors: list[str] = []
        # windows-capture 2.x 用 window_hwnd 精确匹配；保留 window_name 兜底旧版本
        base_kwargs = (
            {"window_hwnd": self.hwnd, "cursor_capture": False, "draw_border": False},
            {"window_name": self.title, "cursor_capture": False, "draw_border": False},
        )
        candidates = []
        interval = self._min_update_interval_ms
        if interval and int(interval) > 0:
            # 字幕 OCR 每 interval_ms 才取一帧，不需要按显示器刷新率逐帧回调复制整屏
            for kwargs in base_kwargs:
                candidates.append(dict(kwargs, minimum_update_interval=int(interval)))
        candidates.extend(base_kwargs)
        for kwargs in candidates:
            try:
                return WindowsCapture(**kwargs)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{list(kwargs)[0]}: {exc}")
        raise RuntimeError("无法创建 Windows Graphics Capture：" + "；".join(errors))

    def start(self) -> None:
        capture = self._capture

        @capture.event
        def on_frame_arrived(frame, capture_control) -> None:  # noqa: ANN001
            try:
                buffer = frame.frame_buffer  # BGRA ndarray
                array = np.asarray(buffer)
                if array.ndim == 3 and array.shape[2] >= 3:
                    if array.shape[2] == 4:
                        array = array[:, :, :3]
                    with self._lock:
                        self._latest = array.copy()
                        self._latest_ts = time.perf_counter()
            except Exception:  # noqa: BLE001
                _logger.exception("WGC 帧处理失败")

        @capture.event
        def on_closed() -> None:
            self._closed = True

        # 优先非阻塞启动（新版库）；没有则退回阻塞 start 并放到后台线程
        starter = getattr(capture, "start_free_threaded", None)
        if callable(starter):
            self._thread = None
            # 保存控制句柄，close() 才能让 WGC 会话真正停止
            self._control = starter()
        else:
            self._thread = threading.Thread(target=capture.start, name="gamesub-wgc", daemon=True)
            self._thread.start()

    def grab(self) -> np.ndarray | None:
        with self._lock:
            frame = self._latest
            age = time.perf_counter() - self._latest_ts
        if frame is None or age > 2.0:
            return None
        return frame

    def close(self) -> None:
        control = self._control
        self._control = None
        if control is not None:
            try:
                control.stop()
            except Exception:  # noqa: BLE001
                _logger.exception("停止 WGC 失败")
            deadline = time.perf_counter() + 1.5
            while time.perf_counter() < deadline:
                try:
                    if control.is_finished():
                        break
                except Exception:  # noqa: BLE001
                    break
                time.sleep(0.02)
            return
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None


def create_capture(
    hwnd: int,
    title: str = "",
    prefer_wgc: bool = True,
    min_update_interval_ms: int | None = None,
):
    """优先使用 WGC 抓帧，失败时回退 PrintWindow。

    设置环境变量 ``GAMESUB_CAPTURE=printwindow`` 可强制改用 GDI PrintWindow（排查抓帧相关闪烁时用）。
    """
    mode = (os.environ.get("GAMESUB_CAPTURE") or "").strip().lower()
    if mode in {"printwindow", "gdi"}:
        prefer_wgc = False
    elif mode in {"wgc", "windows_capture"}:
        prefer_wgc = True
    if prefer_wgc:
        try:
            capture = WGCCapture(hwnd, title, min_update_interval_ms=min_update_interval_ms)
            return capture
        except Exception as exc:  # noqa: BLE001
            _logger.warning("WGC 不可用，回退 PrintWindow：%s", exc)
    return PrintWindowCapture(hwnd)
