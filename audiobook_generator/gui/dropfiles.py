"""Accept files dropped from Explorer onto a Tk window (Windows only, plain ctypes).

Tk has no native drag and drop; this subclasses the window procedure to receive WM_DROPFILES.
The window procedure runs while Tk has released the GIL, so it must not touch Tkinter: it only
queues the paths, and a Tk timer hands them to the callback.
"""

import ctypes
import os
import queue
from collections.abc import Callable
from ctypes import wintypes

WM_DROPFILES = 0x0233
GWLP_WNDPROC = -4
POLL_MS = 100

if os.name == "nt":
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _shell32 = ctypes.WinDLL("shell32")
    _set_window_long = getattr(_user32, "SetWindowLongPtrW", None) or _user32.SetWindowLongW
    _set_window_long.restype = ctypes.c_void_p
    _set_window_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    _user32.CallWindowProcW.restype = LRESULT
    _user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                        wintypes.LPARAM]
    _shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    _shell32.DragQueryFileW.restype = wintypes.UINT
    _shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    _shell32.DragFinish.argtypes = [wintypes.HANDLE]

# Keep the callbacks alive for as long as the windows exist.
_hooks = []


def _dropped_paths(hdrop) -> list[str]:
    paths = []
    for index in range(_shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)):
        length = _shell32.DragQueryFileW(hdrop, index, None, 0)
        buffer = ctypes.create_unicode_buffer(length + 1)
        _shell32.DragQueryFileW(hdrop, index, buffer, length + 1)
        paths.append(buffer.value)
    _shell32.DragFinish(hdrop)
    return paths


def enable_file_drop(widget, on_drop: Callable[[list[str]], None]) -> bool:
    """Call on_drop(paths) when files are dropped on the widget's window. False if unsupported."""
    if os.name != "nt":
        return False
    hwnd = widget.winfo_id()
    old_proc = None
    drops: queue.SimpleQueue[list[str]] = queue.SimpleQueue()

    def window_proc(hwnd_, message, wparam, lparam):
        if message == WM_DROPFILES:
            drops.put(_dropped_paths(wparam))
            return 0
        return _user32.CallWindowProcW(old_proc, hwnd_, message, wparam, lparam)

    def deliver():
        while not drops.empty():
            on_drop(drops.get())
        widget.after(POLL_MS, deliver)

    callback = WNDPROC(window_proc)
    _shell32.DragAcceptFiles(hwnd, True)
    old_proc = _set_window_long(hwnd, GWLP_WNDPROC, ctypes.cast(callback, ctypes.c_void_p))
    if not old_proc:
        return False
    _hooks.append(callback)
    widget.after(POLL_MS, deliver)
    return True
