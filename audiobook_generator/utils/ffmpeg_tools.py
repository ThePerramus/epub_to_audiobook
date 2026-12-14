"""Locate FFmpeg and run it quietly, also from a frozen (PyInstaller) executable.

Search order for ffmpeg / ffprobe:
1. The directory in the ETA_FFMPEG_DIR environment variable.
2. When frozen: the bundle directory (sys._MEIPASS), the executable's directory and
   an "ffmpeg" subdirectory of either.
3. The PATH.

ffprobe is optional: the audiobook pipeline works with ffmpeg alone.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import warnings
from functools import lru_cache
from typing import Optional

FFMPEG_DIR_ENV = "ETA_FFMPEG_DIR"


def _candidate_dirs():
    configured = os.environ.get(FFMPEG_DIR_ENV)
    if configured:
        yield configured
    if getattr(sys, "frozen", False):
        for base in (getattr(sys, "_MEIPASS", None), os.path.dirname(sys.executable)):
            if base:
                yield base
                yield os.path.join(base, "ffmpeg")


@lru_cache(maxsize=None)
def find_tool(name: str) -> Optional[str]:
    """Return the full path of an FFmpeg tool (ffmpeg, ffprobe), or None if not found."""
    executable = name + (".exe" if os.name == "nt" else "")
    for directory in _candidate_dirs():
        path = os.path.join(directory, executable)
        if os.path.isfile(path):
            return os.path.abspath(path)
    return shutil.which(name)


if find_tool("ffmpeg"):
    # pydub looks for ffmpeg only on the PATH when imported and warns if it is not there;
    # configure_pydub() below points it at the ffmpeg found here instead.
    warnings.filterwarnings("ignore", message="Couldn't find ffmpeg or avconv", category=RuntimeWarning)

from pydub import AudioSegment  # noqa: E402
from pydub.audio_segment import fix_wav_headers  # noqa: E402

def ffmpeg_path() -> str:
    """Path of ffmpeg; falls back to the bare name so a missing tool raises FileNotFoundError on use."""
    return find_tool("ffmpeg") or "ffmpeg"


def ffprobe_path() -> Optional[str]:
    return find_tool("ffprobe")


def require_ffprobe() -> str:
    path = ffprobe_path()
    if path is None:
        raise FileNotFoundError("ffprobe not found")
    return path


def configure_pydub() -> None:
    """Point pydub at the located ffmpeg (pydub only looks on the PATH at import time)."""
    AudioSegment.converter = ffmpeg_path()
    probe = ffprobe_path()
    if probe:
        AudioSegment.ffprobe = probe


def decode_audio(data: bytes, input_format: Optional[str] = None) -> AudioSegment:
    """Decode any FFmpeg-readable audio to a 16-bit PCM AudioSegment without ffprobe."""
    # The input goes through a temporary file, not a pipe: FFmpeg needs a seekable input
    # to read gapless info (encoder delay and padding) and trim it, exactly as pydub does.
    # (Its "cache:" protocol would do that for a pipe, but it writes its own temporary file
    # under /tmp or the working directory, which fails when that is not writable.)
    with tempfile.TemporaryDirectory(prefix="eta-decode-") as directory:
        source = os.path.join(directory, "input")
        with open(source, "wb") as handle:
            handle.write(data)
        command = [ffmpeg_path(), "-nostdin", "-v", "error"]
        if input_format:
            command += ["-f", input_format]
        command += ["-i", source, "-vn", "-acodec", "pcm_s16le", "-f", "wav", "pipe:1"]
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True)
    # A WAV written to a pipe has placeholder sizes in its header; fix them as pydub does.
    wav = bytearray(result.stdout)
    fix_wav_headers(wav)
    return AudioSegment(bytes(wav))


_original_popen_init = None


def hide_subprocess_windows() -> None:
    """On Windows, stop child console programs (ffmpeg, also those started by pydub) from
    opening a console window. Meant for GUI applications without a console; idempotent."""
    global _original_popen_init
    if os.name != "nt" or _original_popen_init is not None:
        return
    _original_popen_init = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):
        if not kwargs.get("creationflags"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        _original_popen_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__


configure_pydub()
