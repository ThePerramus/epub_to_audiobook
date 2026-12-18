"""Conversion jobs for the desktop GUI, independent of the toolkit (and testable)."""

import hashlib
import json
import logging
import os
import shutil
import tempfile
import queue
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.conversion_service import ConversionResult, ConversionService
from audiobook_generator.utils.filename_sanitizer import audiobook_filename_base, make_safe_filename

logger = logging.getLogger(__name__)

# Typical Edge TTS speaking speed at rate +0 % (Spanish and English voices), for estimates.
SPEECH_CHARS_PER_SECOND = 15.0

EDGE_OUTPUT_FORMAT = "audio-24khz-48kbitrate-mono-mp3"
JOB_MARKER = ".eta-job.json"
_CHAPTER_FILE = re.compile(r"^\d{4}_.*\.(mp3|m4a)$", re.IGNORECASE)
_COVER_FILE = re.compile(r"^cover\.(jpg|jpeg|png|gif|webp)$", re.IGNORECASE)

# Same defaults as the command line.
_DEFAULTS = dict(
    preview=False, output_text=False, output_m4b=False, keep_chapter_files=False, log="INFO",
    no_prompt=True, skip_existing=False, worker_count=1, use_pydub_merge=False,
    title_mode="auto", chapter_mode="auto", newline_mode="structure", chapter_start=1, chapter_end=-1,
    remove_endnotes=False, remove_reference_numbers=False, remove_urls=False, footnote_mode="keep",
    zh_convert="none", search_and_replace_file="", tts="edge", language="es-AR",
    voice_name="es-AR-ElenaNeural", output_format=EDGE_OUTPUT_FORMAT, model_name=None,
    instructions=None, speed=1.0, break_duration="1250", voice_rate="+0%", voice_volume="+0%",
    voice_pitch="+0Hz", proxy=None,
)


@dataclass
class VoiceSettings:
    language: str = "es-AR"
    voice: str = "es-AR-ElenaNeural"
    rate: int = 0      # percent, -50..+100
    pitch: int = 0     # Hz
    volume: int = 0    # percent
    break_ms: int = 1250


@dataclass
class GeminiSettings:
    api_key: str = ""
    model: str = ""      # empty: the best text-to-speech model the key can use
    voice: str = "Sulafat"
    notes: str = ""      # empty: gemini_tts.DEFAULT_NOTES


@dataclass
class TextSettings:
    footnote_mode: str = "keep"          # keep | remove | inline
    remove_endnotes: bool = False
    remove_reference_numbers: bool = False
    remove_urls: bool = False
    search_and_replace_file: str = ""


@dataclass
class JobRequest:
    epub_path: str
    output_dir: str
    voice: VoiceSettings = field(default_factory=VoiceSettings)
    text: TextSettings = field(default_factory=TextSettings)
    output_m4b: bool = True
    chapter_indices: Optional[list[int]] = None
    chapter_mode: str = "auto"
    worker_count: int = 1


def build_config(input_file: str, output_folder: Optional[str] = None, voice: Optional[VoiceSettings] = None,
                 chapter_mode: str = "auto", output_m4b: bool = False, worker_count: int = 1,
                 skip_existing: bool = False, text: Optional[TextSettings] = None) -> GeneralConfig:
    voice = voice or VoiceSettings()
    text = text or TextSettings()
    args = SimpleNamespace(**_DEFAULTS)
    args.footnote_mode = text.footnote_mode
    args.remove_endnotes = text.remove_endnotes
    args.remove_reference_numbers = text.remove_reference_numbers
    args.remove_urls = text.remove_urls
    args.search_and_replace_file = text.search_and_replace_file
    args.input_file = input_file
    args.output_folder = output_folder
    args.language = voice.language
    args.voice_name = voice.voice
    args.voice_rate = f"{int(voice.rate):+d}%"
    args.voice_pitch = f"{int(voice.pitch):+d}Hz"
    args.voice_volume = f"{int(voice.volume):+d}%"
    args.break_duration = str(int(voice.break_ms))
    args.chapter_mode = chapter_mode
    args.output_m4b = output_m4b
    args.worker_count = worker_count
    args.skip_existing = skip_existing
    return GeneralConfig(args)


def voice_label(voice_name: str) -> str:
    """'es-AR-ElenaNeural' -> 'Elena', 'en-US-AvaMultilingualNeural' -> 'Ava (multilingüe)'."""
    name = voice_name.split("-", 2)[-1]
    if name.endswith("MultilingualNeural"):
        return name[: -len("MultilingualNeural")] + " (multilingüe)"
    return name[: -len("Neural")] if name.endswith("Neural") else name


def estimate_seconds(chars: int, rate: int = 0) -> float:
    return chars / (SPEECH_CHARS_PER_SECOND * max(0.1, 1 + rate / 100))


def format_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes = rest // 60
    if hours:
        return f"{hours} h {minutes:02d} min"
    if minutes:
        return f"{minutes} min"
    return f"{seconds} s"


def book_basename(title: str, author: str) -> str:
    """'Author - Title', safe as a file or folder name (spaces kept)."""
    filename = make_safe_filename(audiobook_filename_base(title, author), None, ".", ".m4b",
                                  collision_check=False, keep_spaces=True)
    return filename[: -len(".m4b")]


def final_path(request: JobRequest, title: str, author: str) -> Path:
    """Where the result goes: the .m4b file, or the folder of per-chapter MP3 files."""
    base = book_basename(title, author)
    return Path(request.output_dir) / (f"{base}.m4b" if request.output_m4b else base)


def work_folder(request: JobRequest, title: str, author: str) -> Path:
    if not request.output_m4b:
        return final_path(request, title, author)
    # Chapter files for an M4B are intermediates: keep them out of sight in a hidden folder.
    return Path(request.output_dir) / f".{book_basename(title, author)}.partes"


def _file_digest(path: str) -> Optional[str]:
    try:
        return hashlib.sha1(Path(path).read_bytes()).hexdigest() if path else None
    except OSError:
        return None


def _job_signature(request: JobRequest) -> dict:
    """Settings that change the chapter audio; resuming is only safe when they match."""
    return {"voice": asdict(request.voice), "text": asdict(request.text),
            "paragraphs": _DEFAULTS["newline_mode"],
            "replacements": _file_digest(request.text.search_and_replace_file),
            "chapter_mode": request.chapter_mode, "m4b": request.output_m4b}


PREVIEW_MAX_CHARS = 220


PREVIEW_PAUSE = "\n"  # where the sample pauses, as the audiobook does (titles, sections)


def preview_text(text: str, limit: int = PREVIEW_MAX_CHARS) -> str:
    """A short, clean sample of book text to try a voice: whole sentences when possible.
    Pauses of the book text are kept as line breaks."""
    text = re.sub(r"[^\S\n]+", " ", text.replace("@BRK#", PREVIEW_PAUSE))
    text = re.sub(r"\s*\n\s*", PREVIEW_PAUSE, text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(mark) for mark in (". ", "? ", "! ", "; ", ".\n", "?\n", "!\n"))
    if end >= limit // 3:
        return cut[: end + 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > 0 else cut) + "…"


def synthesize_preview(text: str, voice: VoiceSettings, wav_path: str) -> int:
    """Speak a short sample with Edge TTS into a WAV file, with the audiobook's pauses at its
    line breaks. Blocking (run it in a thread). Returns the duration in milliseconds."""
    import wave

    import edge_tts
    from pydub import AudioSegment

    from audiobook_generator.utils.ffmpeg_tools import decode_audio

    parts = [part.strip() for part in text.split(PREVIEW_PAUSE) if any(ch.isalnum() for ch in part)]
    audio = None
    for part in parts:
        mp3 = b"".join(
            chunk["data"] for chunk in edge_tts.Communicate(
                part, voice.voice, rate=f"{int(voice.rate):+d}%", volume=f"{int(voice.volume):+d}%",
                pitch=f"{int(voice.pitch):+d}Hz",
            ).stream_sync() if chunk["type"] == "audio")
        if not mp3:
            raise RuntimeError("Edge TTS no devolvió audio")
        spoken = decode_audio(mp3, "mp3")
        if audio is None:
            audio = spoken
        else:
            audio += AudioSegment.silent(int(voice.break_ms), frame_rate=spoken.frame_rate) + spoken
    if audio is None:
        raise ValueError("No hay texto para leer")
    with wave.open(wav_path, "wb") as output:
        output.setnchannels(audio.channels)
        output.setsampwidth(audio.sample_width)
        output.setframerate(audio.frame_rate)
        output.writeframes(audio.raw_data)
    return len(audio)


GEMINI_PREVIEW_MAX_CHARS = 600  # one request whatever the length: a longer sample shows the pace


def synthesize_gemini_preview(text: str, gemini: GeminiSettings, wav_path: str,
                              cache_dir: Optional[Path] = None) -> tuple[int, str]:
    """Speak a sample with a Gemini voice into a WAV file. Blocking (run it in a thread).

    The free tier allows a handful of requests a day, so each result is kept in cache_dir and the
    same text, voice, notes and model play from there. Returns (milliseconds, model used)."""
    import wave

    from audiobook_generator.tts_providers import gemini_tts

    key = gemini_tts.api_key(gemini.api_key)
    if not key:
        raise gemini_tts.GeminiError("Falta la clave de Gemini (se obtiene gratis en Google AI Studio).")
    model = gemini.model
    if not model:
        models = gemini_tts.list_tts_models(key)
        if not models:
            raise gemini_tts.GeminiError("Esta clave no tiene acceso a ningún modelo de voz de Gemini.")
        model = models[0]
    notes = gemini.notes.strip() or gemini_tts.DEFAULT_NOTES
    # The whole request is the key: samples asked for another way do not come back.
    body = gemini_tts.request_body(text, gemini.voice, notes, model)
    digest = hashlib.sha1(json.dumps([model, body], sort_keys=True).encode("utf-8")).hexdigest()
    cached = cache_dir / f"{digest}.wav" if cache_dir else None
    if cached and cached.is_file():
        shutil.copyfile(cached, wav_path)
    else:
        speech = gemini_tts.synthesize(text, gemini.voice, notes, model, key)
        with wave.open(wav_path, "wb") as output:
            output.setnchannels(speech.channels)
            output.setsampwidth(speech.sample_width)
            output.setframerate(speech.sample_rate)
            output.writeframes(speech.pcm)
        if cached:
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(wav_path, cached)
            except OSError:
                pass  # the cache only saves quota
    with wave.open(wav_path, "rb") as audio:
        return int(audio.getnframes() * 1000 / audio.getframerate()), model


def check_writable(folder: Path) -> None:
    """Create the output folder and check that this program may write folders and files in it.

    Raises OSError otherwise. On Windows, "Controlled folder access" (ransomware protection)
    blocks unknown programs in Documents, Music, Desktop... and the error it gives is a
    misleading "file not found", so the check is done up front, before any work."""
    folder.mkdir(parents=True, exist_ok=True)
    probe = Path(tempfile.mkdtemp(prefix=".eta-check-", dir=folder))
    try:
        (probe / "check").write_bytes(b"ok")
    finally:
        shutil.rmtree(probe, ignore_errors=True)


def _hide(path: Path) -> None:
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x2)  # FILE_ATTRIBUTE_HIDDEN


def prepare_work_folder(folder: Path, request: JobRequest) -> bool:
    """Create the work folder. Returns True when chapters from an interrupted run with the
    same settings can be reused (skip existing), False when they must be regenerated."""
    folder.mkdir(parents=True, exist_ok=True)
    if request.output_m4b and folder.name.startswith("."):
        _hide(folder)
    marker = folder / JOB_MARKER
    signature = _job_signature(request)
    try:
        resumable = json.loads(marker.read_text(encoding="utf-8")) == signature
    except (OSError, ValueError):
        resumable = False
    marker.write_text(json.dumps(signature, ensure_ascii=False), encoding="utf-8")
    return resumable


def _remove_job_files(folder: Path) -> None:
    """Delete only what a job writes (chapter audio, cover, marker), then the folder if empty."""
    for entry in folder.iterdir():
        if entry.is_file() and (entry.name == JOB_MARKER or _CHAPTER_FILE.match(entry.name)
                                or _COVER_FILE.match(entry.name)):
            entry.unlink()
    try:
        folder.rmdir()
    except OSError:
        pass


def finish_job(request: JobRequest, result: ConversionResult, folder: Path) -> Optional[Path]:
    """Deliver a successful job: move the M4B next to the books, or tidy the MP3 folder.
    Returns the final file or folder, or None if the job did not succeed."""
    if result.status != "succeeded" or result.cancelled:
        return None
    if request.output_m4b:
        if not result.m4b_path:
            return None
        target = final_path(request, result.book_title, result.book_author)
        os.replace(result.m4b_path, target)
        _remove_job_files(folder)
        return target
    (folder / JOB_MARKER).unlink(missing_ok=True)
    return folder


class ConversionJob(threading.Thread):
    """Runs one conversion in the background and reports through a queue:
    ("event", ConversionEvent), then ("done", (result, final_path)) or ("error", exception)."""

    def __init__(self, request: JobRequest, title: str, author: str,
                 service_factory=ConversionService):
        super().__init__(daemon=True, name="conversion")
        self.request = request
        self.title = title
        self.author = author
        self.messages: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.cancel_event = threading.Event()
        self._service_factory = service_factory

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        try:
            folder = work_folder(self.request, self.title, self.author)
            resumable = prepare_work_folder(folder, self.request)
            config = build_config(
                self.request.epub_path, str(folder), self.request.voice, self.request.chapter_mode,
                output_m4b=self.request.output_m4b, worker_count=self.request.worker_count,
                skip_existing=resumable, text=self.request.text,
            )
            result = self._service_factory().convert(
                config,
                chapter_indices=self.request.chapter_indices,
                on_event=lambda event: self.messages.put(("event", event)),
                cancel_event=self.cancel_event,
            )
            self.messages.put(("done", (result, finish_job(self.request, result, folder))))
        except Exception as error:  # reported to the user by the GUI
            logger.exception("Conversion failed")
            self.messages.put(("error", error))
