import io
import os
import shutil
import subprocess
import sys
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audiobook_generator.utils import ffmpeg_tools


def make_tool(directory, name):
    path = Path(directory) / (name + (".exe" if os.name == "nt" else ""))
    path.write_bytes(b"")
    return str(path.resolve())


class TestFindTool(unittest.TestCase):
    def setUp(self):
        ffmpeg_tools.find_tool.cache_clear()
        self.addCleanup(ffmpeg_tools.find_tool.cache_clear)

    def test_configured_directory_comes_first(self):
        with TemporaryDirectory() as directory:
            expected = make_tool(directory, "ffmpeg")
            with patch.dict(os.environ, {ffmpeg_tools.FFMPEG_DIR_ENV: directory}):
                self.assertEqual(ffmpeg_tools.find_tool("ffmpeg"), expected)

    def test_frozen_executable_finds_bundled_tools(self):
        with TemporaryDirectory() as directory:
            bundled = Path(directory) / "ffmpeg"
            bundled.mkdir()
            expected = make_tool(bundled, "ffprobe")
            with patch.dict(os.environ, {}, clear=False), \
                 patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "executable", str(Path(directory) / "app.exe")), \
                 patch.object(sys, "_MEIPASS", None, create=True):
                os.environ.pop(ffmpeg_tools.FFMPEG_DIR_ENV, None)
                self.assertEqual(ffmpeg_tools.find_tool("ffprobe"), expected)

    def test_missing_tool_falls_back_to_path_lookup(self):
        with patch.dict(os.environ, {}, clear=False), \
             patch.object(ffmpeg_tools.shutil, "which", return_value=None) as which:
            os.environ.pop(ffmpeg_tools.FFMPEG_DIR_ENV, None)
            self.assertIsNone(ffmpeg_tools.find_tool("ffprobe"))
            self.assertEqual(ffmpeg_tools.ffmpeg_path(), "ffmpeg")
            with self.assertRaises(FileNotFoundError):
                ffmpeg_tools.require_ffprobe()
        which.assert_called()


@unittest.skipUnless(os.name == "nt", "Windows only")
class TestHideSubprocessWindows(unittest.TestCase):
    def test_adds_no_window_flag_unless_given(self):
        original = subprocess.Popen.__init__
        self.addCleanup(setattr, subprocess.Popen, "__init__", original)
        self.addCleanup(setattr, ffmpeg_tools, "_original_popen_init", None)
        seen = []

        def record(self, *args, **kwargs):
            seen.append(kwargs.get("creationflags"))
            raise OSError("not started")

        subprocess.Popen.__init__ = record
        ffmpeg_tools._original_popen_init = None
        ffmpeg_tools.hide_subprocess_windows()
        ffmpeg_tools.hide_subprocess_windows()  # idempotent
        for kwargs in ({}, {"creationflags": subprocess.CREATE_NEW_CONSOLE}):
            with self.assertRaises(OSError):
                subprocess.Popen(["x"], **kwargs)
        self.assertEqual(seen, [subprocess.CREATE_NO_WINDOW, subprocess.CREATE_NEW_CONSOLE])


@unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg")
class TestDecodeAudio(unittest.TestCase):
    def test_decodes_without_ffprobe_and_trims_mp3_padding(self):
        source = io.BytesIO()
        with wave.open(source, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(24000)
            wav.writeframes(b"\x10\x00" * 24000)
        # Written to a file (not a pipe) so the LAME header with the gapless info is present.
        with TemporaryDirectory() as directory:
            path = Path(directory) / "tone.mp3"
            subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-c:a", "libmp3lame", str(path)],
                           input=source.getvalue(), capture_output=True, check=True)
            mp3 = path.read_bytes()
        with patch.object(ffmpeg_tools, "ffprobe_path", side_effect=AssertionError("ffprobe used")):
            segment = ffmpeg_tools.decode_audio(mp3)
        self.assertEqual(segment.frame_rate, 24000)
        self.assertEqual(segment.channels, 1)
        self.assertEqual(int(segment.frame_count()), 24000)

    @unittest.skipUnless(os.name == "nt", "uses a Windows folder that users cannot write to")
    def test_works_from_a_read_only_working_directory(self):
        # An app installed under Program Files starts there; FFmpeg must not need to write to it.
        silence = io.BytesIO()
        with wave.open(silence, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(bytes(1600))
        mp3 = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-f", "mp3", "pipe:1"],
                             input=silence.getvalue(), capture_output=True, check=True).stdout
        previous = os.getcwd()
        os.chdir(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"))
        try:
            segment = ffmpeg_tools.decode_audio(mp3, "mp3")
        finally:
            os.chdir(previous)
        self.assertGreater(len(segment), 0)


if __name__ == "__main__":
    unittest.main()
