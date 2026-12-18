"""Convert one book without a window, for other programs (such as the Calibre plugin).

    epub-to-audiobook-batch BOOK.epub [--output-dir DIR] [--metadata META.json]

Voice and text options are the desktop app's saved preferences. Progress is written to
stdout as one JSON object per line; logs go to stderr. Writing "cancel" to stdin stops the
conversion at the next chunk (chapters already made are kept and reused on the next run).

META.json may hold: title, authors (list), year, comments (HTML or text), tags (list),
cover (path of an image file). Given fields replace the book's own metadata.

Exit codes: 0 done, 1 failed, 2 cancelled, 3 bad arguments or unreadable book.
"""

import argparse
import json
import logging
import re
import sys
import threading
from pathlib import Path

from audiobook_generator.book_parsers.metadata_override import (
    MetadataOverride,
    parser_factory_with,
)
from audiobook_generator.book_parsers.toc_epub_parser import get_toc_book_parser
from audiobook_generator.core.conversion_service import ConversionService
from audiobook_generator.gui.book_info import BookDetails, html_to_text
from audiobook_generator.gui.jobs import (
    ConversionJob,
    JobRequest,
    build_config,
    check_writable,
    estimate_seconds,
)
from audiobook_generator.gui.settings import default_output_dir, load_settings
from audiobook_generator.utils.ffmpeg_tools import (
    hide_subprocess_windows,
    use_bundled_ffmpeg,
)

EXIT_DONE, EXIT_FAILED, EXIT_CANCELLED, EXIT_BAD_INPUT = 0, 1, 2, 3

logger = logging.getLogger("epub_to_audiobook.batch")


def emit(event: str, **fields) -> None:
    """One progress message: a JSON object on its own line (ASCII, so any console encoding works)."""
    sys.stdout.write(json.dumps({"event": event, **fields}) + "\n")
    sys.stdout.flush()


def read_metadata(path: str | None) -> MetadataOverride:
    if not path:
        return MetadataOverride()
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)

    def text(key) -> str | None:
        value = data.get(key)
        return str(value).strip() or None if value not in (None, "") else None

    authors = data.get("authors") or []
    tags = data.get("tags") or []
    comments = text("comments")
    year = text("year")
    return MetadataOverride(
        title=text("title"),
        author=" & ".join(str(author).strip() for author in authors if str(author).strip()) or None,
        year=year[:4] if year and year[:4].isdigit() else None,
        description=html_to_text(comments) if comments else None,
        genre=", ".join(str(tag).strip() for tag in tags if str(tag).strip()) or None,
        cover_path=text("cover"),
    )


class ChunkProgress(logging.Handler):
    """Progress inside a chapter. The Edge provider logs each text chunk as it starts it
    ("Edge chunk=2/5 chars=2987", with the chapter in the record's chapter_idx); this turns those
    records into ("chunk", (chapter, part, parts, characters done in the chapter)) messages on the
    job's queue, so long chapters do not leave the progress standing still for minutes."""

    LOGGER = "audiobook_generator.synthesis"
    PATTERN = re.compile(r"^Edge chunk=(\d+)/(\d+) chars=(\d+)$")

    def __init__(self, messages):
        super().__init__(logging.INFO)
        self.messages = messages
        self.position = {}  # chapter -> (characters before the current chunk, current chunk length)

    def emit(self, record):
        try:
            match = self.PATTERN.match(record.getMessage())
        except Exception:
            return
        chapter = getattr(record, "chapter_idx", None)
        if not match or not isinstance(chapter, int):
            return
        part, parts, length = (int(value) for value in match.groups())
        before, previous = self.position.get(chapter, (0, 0))
        done = before + previous if part > 1 else 0
        self.position[chapter] = (done, length)
        self.messages.put(("chunk", (chapter, part, parts, done)))


def _listen_for_cancel(job: ConversionJob) -> None:
    def listen():
        try:
            for line in sys.stdin:
                if line.strip().lower() == "cancel":
                    job.cancel()
                    return
        except (OSError, ValueError):
            pass  # no usable stdin: cancelling is then only possible by ending the process

    threading.Thread(target=listen, daemon=True, name="cancel-listener").start()


def run(epub: str, output_dir: str | None, metadata: MetadataOverride) -> int:
    settings = load_settings()
    output = Path(output_dir or settings.output_dir or default_output_dir())
    factory = parser_factory_with(metadata, get_toc_book_parser)

    def make_service():
        return ConversionService(book_parser_factory=factory)

    try:
        inspection = make_service().inspect_book(build_config(
            epub, voice=settings.voice, chapter_mode=settings.chapter_mode, text=settings.text))
    except Exception as error:
        logger.exception("Could not read %s", epub)
        emit("error", message=f"No se pudo leer el libro: {error}")
        return EXIT_BAD_INPUT
    chars = {chapter.idx: chapter.char_count for chapter in inspection.chapters}
    titles = {chapter.idx: chapter.title for chapter in inspection.chapters}
    total = max(1, sum(chars.values()))
    emit("inspected", title=inspection.book_title, author=inspection.book_author,
         chapters=len(inspection.chapters), characters=total,
         audio_seconds=round(estimate_seconds(total, settings.voice.rate)))

    try:
        check_writable(output)
    except OSError as error:
        emit("error", message=f"No se puede guardar en {output}: {error.strerror or error}",
             folder_blocked=True)
        return EXIT_FAILED

    request = JobRequest(
        epub_path=epub, output_dir=str(output), voice=settings.voice, text=settings.text,
        output_m4b=settings.output_m4b, chapter_mode=settings.chapter_mode,
        worker_count=settings.worker_count,
        details=BookDetails(year=metadata.year, description=metadata.description, genre=metadata.genre),
    )
    job = ConversionJob(request, inspection.book_title, inspection.book_author, service_factory=make_service)
    _listen_for_cancel(job)
    chunks = ChunkProgress(job.messages)
    providers_log = logging.getLogger(ChunkProgress.LOGGER)
    providers_log.addHandler(chunks)
    try:
        return _report(job, request, chars, total, titles)
    finally:
        providers_log.removeHandler(chunks)


def _report(job: ConversionJob, request: JobRequest, chars: dict, total: int, titles: dict) -> int:
    """Relay the job's progress as JSON lines until it ends; returns the exit code."""
    job.start()
    done_chars = finished = 0
    in_chapter = {}  # chapter -> characters done so far inside it (chapters being made now)

    def progress():
        return round(min(1.0, (done_chars + sum(in_chapter.values())) / total), 4)

    while True:
        kind, payload = job.messages.get()
        if kind == "chunk":
            chapter, part, parts, done = payload
            if chapter in in_chapter:
                in_chapter[chapter] = min(done, chars.get(chapter, done))
                emit("chunk", index=chapter, title=titles.get(chapter), part=part, parts=parts,
                     finished=finished, count=len(chars), progress=progress())
        elif kind == "event":
            event = payload
            if event.event_type == "chapter_started":
                in_chapter[event.chapter_idx] = 0
                emit("chapter_started", index=event.chapter_idx, title=event.chapter_title,
                     finished=finished, count=len(chars), progress=progress())
            elif event.event_type in ("chapter_completed", "chapter_skipped", "chapter_failed"):
                in_chapter.pop(event.chapter_idx, None)
                done_chars += chars.get(event.chapter_idx, 0)
                finished += 1
                emit(event.event_type, index=event.chapter_idx, title=event.chapter_title,
                     finished=finished, count=len(chars), progress=progress(), error=event.error)
                if finished == len(chars) and request.output_m4b:
                    emit("packaging")
        elif kind == "error":
            emit("error", message=str(payload))
            return EXIT_FAILED
        elif kind == "done":
            result, delivered = payload
            if result.cancelled:
                emit("cancelled")
                return EXIT_CANCELLED
            if delivered is None:
                failed = [idx for idx, _ in result.failed_chapters]
                message = (f"Fallaron los capítulos {', '.join(map(str, failed))}" if failed
                           else result.error or "La conversión no terminó")
                emit("error", message=message, failed_chapters=failed)
                return EXIT_FAILED
            emit("done", path=str(delivered))
            return EXIT_DONE


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="epub-to-audiobook-batch", description=__doc__.split("\n\n")[0])
    parser.add_argument("epub")
    parser.add_argument("--output-dir")
    parser.add_argument("--metadata", help="JSON file with metadata that replaces the book's own")
    args = parser.parse_args(argv)

    use_bundled_ffmpeg()
    hide_subprocess_windows()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    if not Path(args.epub).is_file():
        emit("error", message=f"No existe el archivo: {args.epub}")
        return EXIT_BAD_INPUT
    try:
        metadata = read_metadata(args.metadata)
    except (OSError, ValueError) as error:
        emit("error", message=f"Metadatos inválidos: {error}")
        return EXIT_BAD_INPUT
    return run(args.epub, args.output_dir, metadata)


if __name__ == "__main__":
    sys.exit(main())
