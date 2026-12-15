"""Package chapter audio and book metadata into a single M4B file."""

import logging
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Event
from typing import Mapping, Optional, Sequence

import mutagen
from mutagen.mp4 import MP4, Atoms, MP4StreamInfoError

from audiobook_generator.utils.ffmpeg_tools import ffmpeg_path, ffprobe_path


logger = logging.getLogger(__name__)

# AAC bitrate for M4B audio (plenty for speech).
M4B_AAC_BITRATE = "64k"


def escape_ffmetadata(value: str) -> str:
    """Escape a value for FFmpeg's FFMETADATA1 format."""
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    return value.translate({ord(char): "\\" + char for char in "\\=;#\n"})


def probe_audio_duration_ms(file_path: str) -> int:
    """Read an audio file's duration in milliseconds: exactly with mutagen when it can,
    otherwise with ffprobe if available, otherwise mutagen's estimate (0 if unreadable)."""
    audio = _read_audio(file_path)
    length = getattr(getattr(audio, "info", None), "length", 0) or 0
    if length and _duration_is_exact(audio, str(file_path)):
        return max(1, int(round(length * 1000)))
    probe = ffprobe_path()
    if probe:
        result = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
             "-i", str(Path(file_path).absolute())],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=60,
        )
        return max(1, int(round(float(result.stdout.strip()) * 1000)))
    return max(1, int(round(length * 1000))) if length else 0


def _codec_name(audio) -> str:
    if isinstance(audio, MP4):
        codec = getattr(audio.info, "codec", "") or ""
        return "aac" if codec.startswith("mp4a.40") else codec
    return _MUTAGEN_CODECS.get(type(audio).__name__, type(audio).__name__.lower())


_MUTAGEN_CODECS = {"MP3": "mp3", "FLAC": "flac", "WAVE": "pcm", "OggOpus": "opus", "OggVorbis": "vorbis"}


def _has_edit_list(path: str) -> bool:
    try:
        with open(path, "rb") as fileobj:
            atoms = Atoms(fileobj)
            for trak in atoms.path(b"moov")[-1].findall(b"trak"):
                if any(True for _ in trak.findall(b"edts")):
                    return True
    except (KeyError, MP4StreamInfoError, OSError, ValueError, mutagen.MutagenError):
        return True
    return False


def _duration_is_exact(audio, path: str) -> bool:
    """mutagen's length is sample-exact for FLAC, WAV and MP4 without an edit list. For MP3
    (encoder delay and padding) and edited MP4 it is off by tens of milliseconds."""
    if type(audio).__name__ in ("FLAC", "WAVE"):
        return True
    if isinstance(audio, MP4):
        return _codec_name(audio) == "aac" and not _has_edit_list(path)
    return False


def _read_audio(file_path: str):
    try:
        return mutagen.File(str(Path(file_path).absolute()))
    except (mutagen.MutagenError, OSError, ValueError):
        return None


def _probe_audio_stream(file_path: str) -> tuple[int, str, str, str]:
    """Read the duration (ms) and concat parameters (codec, sample rate, channels) with
    mutagen, so no ffprobe is needed. When the duration is not sample-exact (or the file is
    unreadable) the parameters are empty, so the packager decodes the file with FFmpeg and
    measures the decoded copy instead: chapter marks stay exact."""
    audio = _read_audio(file_path)
    info = getattr(audio, "info", None)
    length = getattr(info, "length", 0) or 0
    if not length:
        return 0, "", "", ""
    duration = max(1, int(round(length * 1000)))
    if not _duration_is_exact(audio, str(file_path)):
        return duration, "", "", ""
    rate = getattr(info, "sample_rate", 0) or ""
    channels = getattr(info, "channels", 0) or ""
    return duration, _codec_name(audio), str(rate), str(channels)


def build_ffmetadata(
    chapter_durations: Sequence[tuple[str, int]], book_title: str, book_author: str,
    extra_tags: Optional[Mapping[str, str]] = None,
) -> str:
    """Format book tags and a chapter timeline in milliseconds."""
    title = escape_ffmetadata(book_title)
    lines = [";FFMETADATA1", f"title={title}", f"artist={escape_ffmetadata(book_author)}", f"album={title}"]
    for key, value in (extra_tags or {}).items():
        if value:
            lines.append(f"{key}={escape_ffmetadata(value)}")
    start = 0
    for chapter_title, duration in chapter_durations:
        end = start + duration
        lines.extend(("[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}",
                      f"title={escape_ffmetadata(chapter_title)}"))
        start = end
    return "\n".join(lines) + "\n"


def build_concat_list(file_paths: Sequence[str]) -> str:
    """Quote absolute paths for FFmpeg's line-based concat demuxer."""
    lines = []
    for file_path in file_paths:
        path = Path(file_path).absolute().as_posix()
        if "\n" in path or "\r" in path:
            raise ValueError(f"FFmpeg concat cannot use a path containing a line break: {path!r}")
        escaped = path.replace("'", "'\\''")
        lines.append(f"file '{escaped}'\n")
    return "".join(lines)


def _run_ffmpeg(command: list[str], cancel_event: Optional[Event]) -> bool:
    """Run FFmpeg, returning False if cancelled."""
    if cancel_event is not None and cancel_event.is_set():
        return False
    # FFmpeg can keep writing while we wait for it or poll for cancellation.
    with TemporaryFile() as stderr_file, subprocess.Popen(command, stderr=stderr_file) as process:
        try:
            while cancel_event is None or not cancel_event.is_set():
                try:
                    returncode = process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
                if cancel_event is not None and cancel_event.is_set():
                    return False
                if returncode:
                    stderr_file.seek(0)
                    stderr = stderr_file.read().decode("utf-8", errors="replace")
                    logger.error("FFmpeg exited with code %s: %s", returncode, stderr.strip())
                    raise subprocess.CalledProcessError(returncode, command, stderr=stderr)
                return True
            return False
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def package_m4b(
    chapters: Sequence[tuple[int, str, str]],
    output_path: str,
    book_title: str,
    book_author: str,
    cover_path: Optional[str] = None,
    cancel_event: Optional[Event] = None,
    extra_tags: Optional[Mapping[str, str]] = None,
) -> Optional[str]:
    """Package chapters in index order and publish atomically, or return None if cancelled.

    extra_tags are additional FFmpeg MP4 metadata keys, e.g. genre, date, composer,
    album_artist, description, synopsis, comment, media_type.
    """
    def cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    if cancelled():
        return None
    if not chapters:
        raise ValueError("At least one chapter is required to package an M4B.")
    files = []
    durations = []
    stream_parameters = set()
    for _, chapter_title, source in sorted(chapters, key=lambda chapter: chapter[0]):
        if cancelled():
            return None
        path = Path(source).absolute()
        if not path.is_file():
            raise FileNotFoundError(f"Chapter audio file not found: {path}")
        duration, codec, rate, channels = _probe_audio_stream(str(path))
        files.append(str(path))
        durations.append((chapter_title, duration))
        stream_parameters.add((codec, rate, channels))
    homogeneous = len(stream_parameters) == 1 and all(next(iter(stream_parameters)))
    metadata_options = []

    def metadata_value(value: str, *keys: str, specifier: str = "") -> str:
        # FFmpeg treats even an escaped trailing backslash as line continuation.
        # Pass these values directly so the following FFMETADATA record survives.
        if value.endswith("\\"):
            value = value.replace("\r\n", "\n").replace("\r", "\n")
            for key in keys:
                metadata_options.extend([f"-metadata{specifier}", f"{key}={value}"])
            return ""
        return value

    title = metadata_value(book_title, "title", "album")
    author = metadata_value(book_author, "artist")
    extras = {key: metadata_value(value, key) for key, value in (extra_tags or {}).items() if value}
    # Chapters already encoded as AAC with identical parameters can be joined without re-encoding.
    copy_audio = homogeneous and next(iter(stream_parameters))[0] == "aac"
    durations = [
        (metadata_value(name, "title", specifier=f":c:{idx}"), ms)
        for idx, (name, ms) in enumerate(durations)
    ]
    cover = Path(cover_path).absolute() if cover_path else None
    has_cover = cover is not None and cover.suffix.lower() in {".jpg", ".jpeg", ".png"} and cover.is_file()
    ffmpeg = [ffmpeg_path(), "-nostdin", "-y", "-xerror", "-v", "error"]

    with TemporaryDirectory(dir=Path(output_path).parent) as staging_dir:
        staging_path = Path(staging_dir).absolute()
        concat_path = staging_path / "concat.txt"
        metadata_path = staging_path / "metadata.txt"
        staged_m4b = staging_path / "audiobook.m4b"
        if not homogeneous:
            for idx, source in enumerate(files):
                if cancelled():
                    return None
                normalized = str(staging_path / f"norm_{idx:04d}.flac")
                command = ffmpeg + ["-i", source, "-map", "0:a:0", "-c:a", "flac",
                                    "-sample_fmt", "s16", "-ar", "44100", "-ac", "2", normalized]
                if not _run_ffmpeg(command, cancel_event) or cancelled():
                    return None
                files[idx] = normalized
                # Decoding can remove encoder padding from the container duration.
                chapter_title, _ = durations[idx]
                durations[idx] = (chapter_title, probe_audio_duration_ms(normalized))
        concat_path.write_text(build_concat_list(files), encoding="utf-8", newline="\n")
        metadata = build_ffmetadata(durations, title, author, extras)
        metadata_path.write_text(metadata, encoding="utf-8", newline="\n")

        def build_command(copy: bool) -> list[str]:
            command = ffmpeg + ["-f", "concat", "-safe", "0", "-i", str(concat_path),
                                "-f", "ffmetadata", "-i", str(metadata_path)]
            if has_cover:
                image_format = "png_pipe" if cover.suffix.lower() == ".png" else "jpeg_pipe"
                command.extend(["-f", image_format, "-i", str(cover)])
            command.extend(["-map", "0:a:0"])
            if has_cover:
                command.extend(["-map", "2:v"])
            command.extend(["-map_metadata", "1", "-map_chapters", "1"])
            command.extend(["-c:a", "copy"] if copy else ["-c:a", "aac", "-b:a", M4B_AAC_BITRATE])
            if has_cover:
                command.extend(["-c:v", "copy", "-disposition:v:0", "attached_pic"])
            command.extend(metadata_options)
            command.extend(["-movflags", "+faststart", "-f", "mp4", str(staged_m4b)])
            return command

        try:
            finished = _run_ffmpeg(build_command(copy_audio), cancel_event)
        except subprocess.CalledProcessError:
            if not copy_audio:
                raise
            # AAC files from other encoders may carry edit lists that the concat demuxer
            # cannot copy back to back; re-encoding always works.
            logger.warning("Joining AAC chapters without re-encoding failed; re-encoding instead.")
            finished = _run_ffmpeg(build_command(False), cancel_event)
        if not finished or cancelled():
            return None
        os.replace(staged_m4b, output_path)
    return str(output_path)
