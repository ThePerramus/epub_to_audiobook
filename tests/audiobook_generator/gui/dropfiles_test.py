import ctypes
import os
import time
import unittest

from audiobook_generator.gui import dropfiles


def post_drop(hwnd, paths):
    """Send WM_DROPFILES as Explorer does: a DROPFILES header followed by wide, NUL-separated paths."""
    kernel32 = ctypes.WinDLL("kernel32")
    user32 = ctypes.WinDLL("user32")
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
    header = (20).to_bytes(4, "little") + bytes(12) + (1).to_bytes(4, "little")  # pFiles, pt, fNC, fWide
    body = ("\0".join(paths) + "\0\0").encode("utf-16-le")
    handle = kernel32.GlobalAlloc(0x0042, len(header) + len(body))  # GHND
    pointer = kernel32.GlobalLock(handle)
    ctypes.memmove(pointer, header + body, len(header) + len(body))
    kernel32.GlobalUnlock(handle)
    user32.PostMessageW(hwnd, dropfiles.WM_DROPFILES, handle, 0)


@unittest.skipUnless(os.name == "nt", "Windows only")
class TestFileDrop(unittest.TestCase):
    def test_dropped_paths_reach_the_callback(self):
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"no display: {error}")
        self.addCleanup(root.destroy)
        received = []
        self.assertTrue(dropfiles.enable_file_drop(root, received.append))
        root.update()
        paths = [r"C:\Libros\Ñandú y café.epub", r"D:\otro.txt"]
        post_drop(root.winfo_id(), paths)
        deadline = time.time() + 5
        while not received and time.time() < deadline:
            root.update()
            time.sleep(0.01)
        self.assertEqual(received, [paths])


if __name__ == "__main__":
    unittest.main()
