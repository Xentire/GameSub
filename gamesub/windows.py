from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TRANSPARENT = 0x00000020
GA_ROOT = 2
DWMWA_CLOAKED = 14
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

_VK_FKEYS = {f"F{index}": 0x6F + index for index in range(1, 13)}

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


@dataclass(frozen=True, slots=True)
class WindowInfo:
    hwnd: int
    title: str
    left: int
    top: int
    width: int
    height: int


def set_dpi_awareness() -> None:
    """在创建 QApplication 之前调用，避免高分屏下坐标错位。"""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def _get_window_text(hwnd: int) -> str:
    length = _user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value.strip()


def _is_cloaked(hwnd: int) -> bool:
    cloaked = wintypes.DWORD(0)
    try:
        result = _dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd), wintypes.DWORD(DWMWA_CLOAKED), ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
    except Exception:
        return False
    return result == 0 and cloaked.value != 0


def get_client_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """返回窗口客户区在屏幕上的 (left, top, width, height)。"""
    rect = wintypes.RECT()
    if not _user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return None
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    point = wintypes.POINT(0, 0)
    if not _user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(point)):
        return None
    return point.x, point.y, width, height


def list_windows(exclude_hwnds: set[int] | None = None, exclude_pid: int | None = None) -> list[WindowInfo]:
    exclude_hwnds = exclude_hwnds or set()
    exclude_pid = exclude_pid if exclude_pid is not None else 0
    result: list[WindowInfo] = []

    def callback(hwnd: int, _lparam: int) -> bool:
        try:
            if hwnd in exclude_hwnds:
                return True
            if not _user32.IsWindowVisible(hwnd):
                return True
            if _is_cloaked(hwnd):
                return True
            if exclude_pid:
                pid = wintypes.DWORD(0)
                _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
                if pid.value == exclude_pid:
                    return True
            title = _get_window_text(hwnd)
            if not title:
                return True
            exstyle = _user32.GetWindowLongW(wintypes.HWND(hwnd), GWL_EXSTYLE)
            if exstyle & WS_EX_TOOLWINDOW:
                return True
            if _user32.IsIconic(hwnd):
                return True
            rect = get_client_rect(hwnd)
            if rect is None:
                return True
            left, top, width, height = rect
            if width < 160 or height < 120:
                return True
            result.append(WindowInfo(hwnd=int(hwnd), title=title, left=left, top=top, width=width, height=height))
        except Exception:
            pass
        return True

    _user32.EnumWindows(_EnumWindowsProc(callback), 0)
    return result


def is_window(hwnd: int) -> bool:
    return bool(hwnd) and bool(_user32.IsWindow(wintypes.HWND(hwnd)))


def is_minimized(hwnd: int) -> bool:
    return bool(_user32.IsIconic(wintypes.HWND(hwnd)))


def is_foreground(hwnd: int) -> bool:
    if not hwnd:
        return False
    foreground = _user32.GetForegroundWindow()
    if not foreground:
        return False
    if foreground == hwnd:
        return True
    return _user32.GetAncestor(wintypes.HWND(foreground), GA_ROOT) == _user32.GetAncestor(wintypes.HWND(hwnd), GA_ROOT)


def parse_hotkey(spec: str) -> tuple[int, int] | None:
    """把 'F8' / 'Ctrl+Shift+F9' 解析成 (modifiers, vk)。"""
    modifiers = 0
    key = ""
    for part in str(spec or "").replace(" ", "").split("+"):
        token = part.upper()
        if token in {"CTRL", "CONTROL"}:
            modifiers |= MOD_CONTROL
        elif token == "ALT":
            modifiers |= MOD_ALT
        elif token == "SHIFT":
            modifiers |= MOD_SHIFT
        elif token:
            key = token
    vk = _VK_FKEYS.get(key)
    if vk is None and len(key) == 1 and key.isalnum():
        vk = ord(key)
    if vk is None:
        return None
    return modifiers, vk


def register_hotkey(hwnd: int, hotkey_id: int, modifiers: int, vk: int) -> bool:
    try:
        return bool(_user32.RegisterHotKey(wintypes.HWND(hwnd), hotkey_id, modifiers | MOD_NOREPEAT, vk))
    except Exception:
        return False


def unregister_hotkey(hotkey_id: int) -> None:
    try:
        _user32.UnregisterHotKey(None, hotkey_id)
    except Exception:
        pass


def make_overlay_window(hwnd: int) -> None:
    """给覆盖层加上不抢焦点、不进任务栏、鼠标穿透的扩展样式。"""
    if not hwnd or sys.platform != "win32":
        return
    try:
        get_long = _user32.GetWindowLongPtrW
        set_long = _user32.SetWindowLongPtrW
        get_long.restype = ctypes.c_longlong
        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        set_long.restype = ctypes.c_longlong
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_longlong]
        style = get_long(wintypes.HWND(hwnd), GWL_EXSTYLE)
        style |= WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT
        set_long(wintypes.HWND(hwnd), GWL_EXSTYLE, style)
    except Exception:
        pass
