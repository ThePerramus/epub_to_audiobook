"""FFmpeg for the desktop app and its Windows executable.

The conversion code runs "ffmpeg" and "ffprobe" from the PATH. use_bundled_ffmpeg() puts on
the PATH the first directory that has them, in this order:
1. the directory in the ETA_FFMPEG_DIR environment variable;
2. when frozen (PyInstaller): the bundle directory, the executable's directory, and an
   "ffmpeg" subdirectory of either.
Without any of those, the PATH is left as it is.
"""

import os
import subprocess
import sys
import tempfile
from functools import cache

FFMPEG_DIR_ENV = "ETA_FFMPEG_DIR"
EXE = ".exe" if os.name == "nt" else ""


def _candidate_dirs():
    configured = os.environ.get(FFMPEG_DIR_ENV)
    if configured:
        yield configured
    if getattr(sys, "frozen", False):
        for base in (getattr(sys, "_MEIPASS", None), os.path.dirname(sys.executable)):
            if base:
                yield base
                yield os.path.join(base, "ffmpeg")


@cache
def bundled_dir() -> str | None:
    """The first candidate directory that holds ffmpeg, or None."""
    for directory in _candidate_dirs():
        if os.path.isfile(os.path.join(directory, "ffmpeg" + EXE)):
            return os.path.abspath(directory)
    return None


def use_bundled_ffmpeg() -> None:
    """Put the bundled FFmpeg first on the PATH (idempotent)."""
    directory = bundled_dir()
    if not directory:
        return
    paths = os.environ.get("PATH", "").split(os.pathsep)
    if not paths or os.path.normcase(paths[0]) != os.path.normcase(directory):
        os.environ["PATH"] = os.pathsep.join([directory, *paths])


def ffmpeg_path() -> str:
    directory = bundled_dir()
    return os.path.join(directory, "ffmpeg" + EXE) if directory else "ffmpeg"


def decode_to_pcm(data: bytes, input_format: str | None = None, rate: int = 24000) -> bytes:
    """Decode any FFmpeg-readable audio to mono 16-bit little-endian PCM at the given rate."""
    # Through a temporary file, not a pipe: FFmpeg needs a seekable input to read the encoder
    # delay and padding of MP3 and trim them.
    with tempfile.TemporaryDirectory(prefix="eta-decode-") as directory:
        source = os.path.join(directory, "input")
        with open(source, "wb") as handle:
            handle.write(data)
        command = [ffmpeg_path(), "-nostdin", "-v", "error"]
        if input_format:
            command += ["-f", input_format]
        command += ["-i", source, "-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "pipe:1"]
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True).stdout


_original_popen_init = None


def hide_subprocess_windows() -> None:
    """On Windows, stop child console programs (ffmpeg, ffprobe) from opening a console window.
    Meant for GUI applications without a console; idempotent."""
    global _original_popen_init
    if os.name != "nt" or _original_popen_init is not None:
        return
    _original_popen_init = subprocess.Popen.__init__

    def __init__(self, *args, **kwargs):
        if not kwargs.get("creationflags"):
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        _original_popen_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = __init__
