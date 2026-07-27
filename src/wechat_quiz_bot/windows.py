from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass

from PIL import Image, ImageGrab

from .models import Point


if not hasattr(ctypes, "windll"):
    raise RuntimeError("界面自动化只支持 Windows")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.mouse_event.argtypes = [
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_size_t,
]
user32.keybd_event.argtypes = [
    wintypes.BYTE,
    wintypes.BYTE,
    wintypes.DWORD,
    ctypes.c_size_t,
]
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.EmptyClipboard.argtypes = []
user32.CloseClipboard.argtypes = []
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]

SW_RESTORE = 9
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_WHEEL = 0x0800
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_A = 0x41
VK_V = 0x56
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


@dataclass(frozen=True)
class WindowInfo:
    handle: int
    title: str
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


class WindowError(RuntimeError):
    pass


def list_visible_windows() -> list[WindowInfo]:
    found: list[WindowInfo] = []
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @callback_type
    def callback(handle: int, _: int) -> bool:
        if not user32.IsWindowVisible(handle):
            return True
        length = user32.GetWindowTextLengthW(handle)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(handle, buffer, length + 1)
        rect = wintypes.RECT()
        if not user32.GetWindowRect(handle, ctypes.byref(rect)):
            return True
        if rect.right - rect.left >= 200 and rect.bottom - rect.top >= 200:
            found.append(
                WindowInfo(
                    handle=int(handle),
                    title=buffer.value,
                    left=rect.left,
                    top=rect.top,
                    right=rect.right,
                    bottom=rect.bottom,
                )
            )
        return True

    user32.EnumWindows(callback, 0)
    return sorted(found, key=lambda item: item.title.casefold())


class WindowController:
    def __init__(self, title_keyword: str, dry_run: bool = False):
        self.title_keyword = title_keyword
        self.dry_run = dry_run

    def find(self) -> WindowInfo:
        keyword = self.title_keyword.casefold()
        matches = [
            window
            for window in list_visible_windows()
            if keyword in window.title.casefold()
        ]
        if not matches:
            raise WindowError(
                f"没有找到标题包含“{self.title_keyword}”的可见窗口；"
                "请先打开微信小程序，并运行 list-windows 查看标题。"
            )
        if len(matches) > 1:
            titles = "、".join(f"“{item.title}”" for item in matches)
            raise WindowError(
                f"标题关键字“{self.title_keyword}”匹配到多个窗口：{titles}。"
                "请填写更具体的 title_keyword。"
            )
        return matches[0]

    def focus(self, window: WindowInfo | None = None) -> WindowInfo:
        window = window or self.find()
        if user32.IsIconic(window.handle):
            user32.ShowWindow(window.handle, SW_RESTORE)
            time.sleep(0.4)
        user32.SetForegroundWindow(window.handle)
        time.sleep(0.2)
        return self.find()

    def capture(self) -> tuple[WindowInfo, Image.Image]:
        window = self.focus()
        image = ImageGrab.grab(
            bbox=(window.left, window.top, window.right, window.bottom),
            all_screens=True,
        )
        return window, image

    def click(self, window: WindowInfo, point: Point) -> None:
        self._validate_point(window, point)
        if self.dry_run:
            return
        user32.SetCursorPos(window.left + point.x, window.top + point.y)
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

    def replace_text(self, window: WindowInfo, point: Point, text: str) -> None:
        self.click(window, point)
        if self.dry_run:
            return
        time.sleep(0.15)
        old_clipboard = _read_clipboard_text()
        _write_clipboard_text(text)
        try:
            _press_shortcut(VK_CONTROL, VK_A)
            _press_shortcut(VK_CONTROL, VK_V)
        finally:
            time.sleep(0.15)
            if old_clipboard is not None:
                _write_clipboard_text(old_clipboard)

    def scroll_down(self, window: WindowInfo, notches: int = 4) -> None:
        if self.dry_run:
            return
        user32.SetCursorPos(
            window.left + window.width // 2, window.top + window.height // 2
        )
        user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, -120 * abs(notches), 0)

    @staticmethod
    def _validate_point(window: WindowInfo, point: Point) -> None:
        if not (0 <= point.x < window.width and 0 <= point.y < window.height):
            raise WindowError(
                f"模型返回的坐标 ({point.x}, {point.y}) 超出窗口 "
                f"{window.width}x{window.height}"
            )


def _press_shortcut(modifier: int, key: int) -> None:
    user32.keybd_event(modifier, 0, 0, 0)
    user32.keybd_event(key, 0, 0, 0)
    user32.keybd_event(key, 0, KEYEVENTF_KEYUP, 0)
    user32.keybd_event(modifier, 0, KEYEVENTF_KEYUP, 0)


def _read_clipboard_text() -> str | None:
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _write_clipboard_text(text: str) -> None:
    encoded = text.encode("utf-16-le") + b"\x00\x00"
    if not user32.OpenClipboard(None):
        raise WindowError("无法打开 Windows 剪贴板")
    handle = None
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not handle:
            raise WindowError("无法分配剪贴板内存")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            raise WindowError("无法锁定剪贴板内存")
        try:
            ctypes.memmove(pointer, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            raise WindowError("无法写入 Windows 剪贴板")
        handle = None
    finally:
        user32.CloseClipboard()
        if handle:
            kernel32.GlobalFree(handle)
