"""The Calibre plugin's runner (no Calibre needed) and the plugin package."""

import importlib.util
import json
import queue
import sys
import textwrap
import threading
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def load_runner():
    spec = importlib.util.spec_from_file_location("eta_calibre_runner", ROOT / "calibre_plugin" / "runner.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = load_runner()

FAKE_BATCH = textwrap.dedent("""
    import json, sys, time
    def emit(**fields):
        print(json.dumps(fields), flush=True)
    args = sys.argv[1:]
    mode = open(args[0], encoding="utf-8").read().strip()
    print("log line", file=sys.stderr, flush=True)
    emit(event="inspected", chapters=2)
    emit(event="chapter_started", index=1, title="Uno", finished=0, count=2, progress=0.0)
    if mode == "slow":
        for line in sys.stdin:
            if line.strip() == "cancel":
                emit(event="cancelled")
                sys.exit(2)
    if mode == "blocked":
        emit(event="error", message="No se puede guardar en D:/Música", folder_blocked=True)
        sys.exit(1)
    if mode == "fail":
        emit(event="error", message="sin conexión")
        sys.exit(1)
    emit(event="chapter_completed", index=1, finished=1, count=2, progress=0.5)
    emit(event="packaging")
    emit(event="done", path="C:/salida/Autor - Libro.m4b")
""")


class TestRunner(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.script = Path(self.directory.name) / "fake_batch.py"
        self.script.write_text(FAKE_BATCH, encoding="utf-8")

    def run_fake(self, mode, abort=None):
        book = Path(self.directory.name) / "book.epub"  # the fake reads its mode from the "book"
        book.write_text(mode, encoding="utf-8")
        notes, logs = queue.Queue(), []
        original = runner.subprocess.Popen

        def popen(command, **kwargs):  # run the fake script with this Python
            return original([sys.executable, str(self.script), *command[1:]], **kwargs)

        runner.subprocess.Popen = popen
        try:
            result = runner.run_conversion("batch.exe", str(book), "D:/out", "meta.json",
                                           abort=abort, log=logs.append, notifications=notes)
        finally:
            runner.subprocess.Popen = original
        progress = []
        while not notes.empty():
            progress.append(notes.get())
        return result, progress, logs

    def test_success_reports_progress_and_path(self):
        result, progress, logs = self.run_fake("ok")
        self.assertEqual(result, "C:/salida/Autor - Libro.m4b")
        self.assertEqual(progress[-1], (1.0, "Listo"))
        self.assertIn((0.98, "Armando el M4B…"), progress)
        fractions = [fraction for fraction, _ in progress]
        self.assertEqual(fractions, sorted(fractions))
        self.assertGreaterEqual(fractions[0], 0.01)  # Calibre shows 0 % as "Unavailable"
        self.assertTrue(any("log line" in line for line in logs))
        self.assertTrue(any("Capítulo 1 de 2: Uno" in line for line in logs))

    def test_failure_raises_with_the_converters_message(self):
        with self.assertRaisesRegex(runner.ConversionError, "sin conexión"):
            self.run_fake("fail")

    @unittest.skipUnless(sys.platform == "win32", "Windows folder protection")
    def test_blocked_folder_explains_windows_protection(self):
        with self.assertRaisesRegex(runner.ConversionError, "(?s)No se puede guardar.*acceso controlado.*batch.exe"):
            self.run_fake("blocked")

    def test_abort_asks_the_converter_to_cancel(self):
        abort = threading.Event()
        threading.Timer(1.0, abort.set).start()
        with self.assertRaisesRegex(runner.ConversionError, "cancelada"):
            self.run_fake("slow", abort=abort)

    def test_missing_converter(self):
        with self.assertRaisesRegex(runner.ConversionError, "No se pudo ejecutar"):
            runner.run_conversion(str(ROOT / "no-existe.exe"), "libro.epub")


class TestPluginPackage(unittest.TestCase):
    def test_zip_has_what_calibre_needs(self):
        spec = importlib.util.spec_from_file_location("eta_build_plugin", ROOT / "packaging" / "build_calibre_plugin.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with TemporaryDirectory() as directory:
            path = module.build(Path(directory) / "plugin.zip")
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        self.assertTrue({"__init__.py", "ui.py", "config.py", "runner.py", "images/icon.png",
                         "plugin-import-name-epub_a_audiolibro.txt"} <= names)


class TestChunkProgress(unittest.TestCase):
    def test_chunk_log_lines_become_progress_inside_the_chapter(self):
        import logging

        from audiobook_generator.core.synthesis_log import progress
        from audiobook_generator.gui.batch import ChunkProgress

        messages = queue.Queue()
        handler = ChunkProgress(messages)
        log = logging.getLogger(ChunkProgress.LOGGER)
        level = log.level
        log.setLevel(logging.INFO)
        log.addHandler(handler)
        try:
            # The very calls the Edge provider makes for each chunk.
            for part, chars in ((1, 3000), (2, 2900), (3, 500)):
                progress.info("Edge chunk=%d/%d chars=%d", part, 3, chars, chapter_idx=3)
            progress.info("Edge split chunks=%d max_chars=%d", 3, 3000, chapter_idx=3)
            progress.info("Edge chunk=%d/%d chars=%d", 1, 1, 10)  # no chapter: ignored
        finally:
            log.removeHandler(handler)
            log.setLevel(level)
        got = [messages.get_nowait() for _ in range(messages.qsize())]
        self.assertEqual(got, [("chunk", (3, 1, 3, 0)), ("chunk", (3, 2, 3, 3000)), ("chunk", (3, 3, 3, 5900))])


class TestBatchMetadata(unittest.TestCase):
    def test_calibre_style_metadata(self):
        from audiobook_generator.gui import batch

        with TemporaryDirectory() as directory:
            path = Path(directory) / "meta.json"
            path.write_text(json.dumps({
                "title": " Ficciones ", "authors": ["Jorge Luis Borges", ""], "year": "1944-05-01",
                "comments": "<p>Uno.</p><p>Dos <i>y</i> tres.</p>", "tags": ["Cuentos", "Ficción"],
                "cover": "",
            }), encoding="utf-8")
            meta = batch.read_metadata(str(path))
        self.assertEqual(meta.title, "Ficciones")
        self.assertEqual(meta.author, "Jorge Luis Borges")
        self.assertEqual(meta.year, "1944")
        self.assertEqual(meta.description, "Uno.\nDos y tres.")
        self.assertEqual(meta.genre, "Cuentos, Ficción")
        self.assertIsNone(meta.cover_path)
        self.assertTrue(batch.read_metadata(None).is_empty())


if __name__ == "__main__":
    unittest.main()
