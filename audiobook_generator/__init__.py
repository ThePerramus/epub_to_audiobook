# Locate FFmpeg (and point pydub at it) before any module imports pydub.
from audiobook_generator.utils import ffmpeg_tools as _ffmpeg_tools  # noqa: F401
