import json
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from audiobook_generator.core.conversion_service import ConversionResult
from audiobook_generator.gui import jobs
from audiobook_generator.gui.jobs import (
    ConversionJob,
    JobRequest,
    TextSettings,
    VoiceSettings,
)


def make_result(folder, status="succeeded", cancelled=False, m4b_path=None):
    return ConversionResult(
        output_folder=str(folder), book_title="El Libro", book_author="La Autora", total_chapters=2,
        completed_chapters=[1, 2], skipped_chapters=[], failed_chapters=[], cancelled=cancelled,
        output_files=[], m4b_path=m4b_path, status=status,
    )


class TestHelpers(unittest.TestCase):
    def test_build_config_maps_voice_settings(self):
        voice = VoiceSettings(language="es-ES", voice="es-ES-AlvaroNeural", rate=-10, pitch=5, volume=20,
                              break_ms=800)
        config = jobs.build_config("libro.epub", "salida", voice, chapter_mode="toc", output_m4b=True,
                                   skip_existing=True)
        self.assertEqual(config.input_file, "libro.epub")
        self.assertEqual(config.output_folder, "salida")
        self.assertEqual(config.tts, "edge")
        self.assertEqual(config.language, "es-ES")
        self.assertEqual(config.voice_name, "es-ES-AlvaroNeural")
        self.assertEqual(config.voice_rate, "-10%")
        self.assertEqual(config.voice_pitch, "+5Hz")
        self.assertEqual(config.voice_volume, "+20%")
        self.assertEqual(config.break_duration, 800)
        self.assertEqual(config.chapter_mode, "toc")
        self.assertTrue(config.output_m4b)
        self.assertTrue(config.skip_existing)
        self.assertTrue(config.no_prompt)

    def test_build_config_maps_text_settings(self):
        text = TextSettings(footnote_mode="inline", remove_endnotes=True, remove_reference_numbers=True,
                            remove_urls=True, search_and_replace_file="reemplazos.txt")
        config = jobs.build_config("libro.epub", text=text, worker_count=3)
        self.assertEqual(config.footnote_mode, "inline")
        self.assertTrue(config.remove_endnotes)
        self.assertTrue(config.remove_reference_numbers)
        self.assertTrue(config.remove_urls)
        self.assertEqual(config.search_and_replace_file, "reemplazos.txt")
        self.assertEqual(config.worker_count, 3)
        default = jobs.build_config("libro.epub")
        self.assertEqual(default.footnote_mode, "keep")
        self.assertFalse(default.remove_urls)

    def test_preview_text(self):
        self.assertEqual(jobs.preview_text("  PRÓLOGO. @BRK#   Hola  mundo.  "), "PRÓLOGO.\nHola mundo.")
        sentence = "Primera frase con varias palabras. " * 10
        sample = jobs.preview_text(sentence)
        self.assertTrue(sample.endswith("palabras."))
        self.assertLessEqual(len(sample), jobs.PREVIEW_MAX_CHARS)
        words = jobs.preview_text("palabra " * 60)
        self.assertTrue(words.endswith("palabra…"))
        self.assertLessEqual(len(words), jobs.PREVIEW_MAX_CHARS + 1)

    def test_voice_label(self):
        self.assertEqual(jobs.voice_label("es-AR-ElenaNeural"), "Elena")
        self.assertEqual(jobs.voice_label("en-US-AvaMultilingualNeural"), "Ava (multilingüe)")
        self.assertEqual(jobs.voice_label("zh-CN-liaoning-XiaobeiNeural"), "liaoning-Xiaobei")

    def test_estimate_and_format_duration(self):
        self.assertAlmostEqual(jobs.estimate_seconds(1500), 100.0)
        self.assertAlmostEqual(jobs.estimate_seconds(1500, rate=100), 50.0)
        self.assertEqual(jobs.format_duration(42), "42 s")
        self.assertEqual(jobs.format_duration(125), "2 min")
        self.assertEqual(jobs.format_duration(3 * 3600 + 5 * 60), "3 h 05 min")

    def test_final_and_work_paths(self):
        m4b = JobRequest("libro.epub", "D:/Audio")
        mp3 = JobRequest("libro.epub", "D:/Audio", output_m4b=False)
        self.assertEqual(jobs.final_path(m4b, "El: Libro", "La Autora"), Path("D:/Audio/La Autora - El_ Libro.m4b"))
        self.assertEqual(jobs.work_folder(m4b, "El Libro", "La Autora"), Path("D:/Audio/.La Autora - El Libro.partes"))
        self.assertEqual(jobs.final_path(mp3, "El Libro", "La Autora"), Path("D:/Audio/La Autora - El Libro"))
        self.assertEqual(jobs.work_folder(mp3, "El Libro", "La Autora"), Path("D:/Audio/La Autora - El Libro"))
        self.assertEqual(jobs.final_path(m4b, "El Libro", "Unknown"), Path("D:/Audio/El Libro.m4b"))


class TestWorkFolder(unittest.TestCase):
    def test_check_writable_creates_folder_and_leaves_nothing(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "nueva" / "carpeta"
            jobs.check_writable(target)
            self.assertTrue(target.is_dir())
            self.assertEqual(list(target.iterdir()), [])

    def test_check_writable_reports_blocked_folders(self):
        with TemporaryDirectory() as directory:
            blocked = FileNotFoundError(2, "El sistema no puede encontrar el archivo especificado")
            with patch.object(jobs.tempfile, "mkdtemp", side_effect=blocked):
                with self.assertRaises(OSError):
                    jobs.check_writable(Path(directory))

    def test_resume_only_with_same_settings(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory) / ".partes"
            request = JobRequest("libro.epub", directory)
            self.assertFalse(jobs.prepare_work_folder(folder, request))
            self.assertTrue(jobs.prepare_work_folder(folder, request))
            request.voice.rate = 10
            self.assertFalse(jobs.prepare_work_folder(folder, request))
            self.assertTrue(jobs.prepare_work_folder(folder, request))
            request.chapter_mode = "spine"
            self.assertFalse(jobs.prepare_work_folder(folder, request))

    def test_text_options_and_replacements_invalidate_resume(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory) / ".partes"
            rules = Path(directory) / "reglas.txt"
            rules.write_text("Sr\\.==Señor", encoding="utf-8")
            request = JobRequest("libro.epub", directory)
            jobs.prepare_work_folder(folder, request)
            request.text.remove_urls = True
            self.assertFalse(jobs.prepare_work_folder(folder, request))
            request.text.search_and_replace_file = str(rules)
            self.assertFalse(jobs.prepare_work_folder(folder, request))
            self.assertTrue(jobs.prepare_work_folder(folder, request))
            rules.write_text("Dr\\.==Doctor", encoding="utf-8")
            self.assertFalse(jobs.prepare_work_folder(folder, request))

    def test_corrupt_marker_is_not_resumable(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / jobs.JOB_MARKER).write_text("{no es json", encoding="utf-8")
            self.assertFalse(jobs.prepare_work_folder(folder, JobRequest("libro.epub", directory)))
            json.loads((folder / jobs.JOB_MARKER).read_text(encoding="utf-8"))

    def test_finish_m4b_moves_file_and_removes_only_job_files(self):
        with TemporaryDirectory() as directory:
            request = JobRequest("libro.epub", directory)
            folder = jobs.work_folder(request, "El Libro", "La Autora")
            jobs.prepare_work_folder(folder, request)
            for name in ("0001_Uno.m4a", "0002_Dos.m4a", "cover.jpg", ".eta_manifest.json", ".eta.lock"):
                (folder / name).write_bytes(b"x")
            m4b = folder / "El Libro.m4b"
            m4b.write_bytes(b"audio")
            delivered = jobs.finish_job(request, make_result(folder, m4b_path=str(m4b)), folder)
            self.assertEqual(delivered, Path(directory) / "La Autora - El Libro.m4b")
            self.assertEqual(delivered.read_bytes(), b"audio")
            self.assertFalse(folder.exists())

    def test_finish_keeps_unknown_files(self):
        with TemporaryDirectory() as directory:
            request = JobRequest("libro.epub", directory)
            folder = jobs.work_folder(request, "El Libro", "La Autora")
            jobs.prepare_work_folder(folder, request)
            (folder / "notas.txt").write_text("mío", encoding="utf-8")
            m4b = folder / "x.m4b"
            m4b.write_bytes(b"audio")
            jobs.finish_job(request, make_result(folder, m4b_path=str(m4b)), folder)
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["notas.txt"])

    def test_finish_mp3_keeps_folder_without_marker(self):
        with TemporaryDirectory() as directory:
            request = JobRequest("libro.epub", directory, output_m4b=False)
            folder = jobs.work_folder(request, "El Libro", "La Autora")
            jobs.prepare_work_folder(folder, request)
            (folder / "0001_Uno.mp3").write_bytes(b"x")
            self.assertEqual(jobs.finish_job(request, make_result(folder), folder), folder)
            self.assertEqual([p.name for p in folder.iterdir()], ["0001_Uno.mp3"])

    def test_unsuccessful_jobs_keep_their_parts(self):
        with TemporaryDirectory() as directory:
            request = JobRequest("libro.epub", directory)
            folder = jobs.work_folder(request, "El Libro", "La Autora")
            jobs.prepare_work_folder(folder, request)
            self.assertIsNone(jobs.finish_job(request, make_result(folder, cancelled=True), folder))
            self.assertIsNone(jobs.finish_job(request, make_result(folder, status="failed"), folder))
            self.assertTrue((folder / jobs.JOB_MARKER).exists())


class FakeService:
    calls = []

    def convert(self, config, chapter_indices=None, on_event=None, cancel_event=None):
        FakeService.calls.append((config, chapter_indices, cancel_event))
        on_event("started")
        folder = Path(config.output_folder)
        m4b = folder / "out.m4b"
        m4b.write_bytes(b"audio")
        return make_result(folder, m4b_path=str(m4b))


class TestConversionJob(unittest.TestCase):
    def test_job_reports_events_and_delivers(self):
        FakeService.calls = []
        with TemporaryDirectory() as directory:
            request = JobRequest("libro.epub", directory, chapter_indices=[2, 3])
            job = ConversionJob(request, "El Libro", "La Autora", service_factory=FakeService)
            job.start()
            job.join(10)
            messages = []
            while not job.messages.empty():
                messages.append(job.messages.get_nowait())
            self.assertEqual(messages[0], ("event", "started"))
            kind, (result, delivered) = messages[-1]
            self.assertEqual(kind, "done")
            self.assertEqual(delivered, Path(directory) / "La Autora - El Libro.m4b")
            config, indices, cancel_event = FakeService.calls[0]
            self.assertEqual(indices, [2, 3])
            self.assertEqual(config.footnote_mode, "keep")
            self.assertFalse(config.skip_existing)
            self.assertIsInstance(cancel_event, threading.Event)

    def test_job_reports_errors(self):
        class Broken:
            def convert(self, *args, **kwargs):
                raise RuntimeError("sin red")

        with TemporaryDirectory() as directory:
            job = ConversionJob(JobRequest("libro.epub", directory), "El Libro", "La Autora",
                                service_factory=Broken)
            job.run()
            kind, error = job.messages.get_nowait()
            self.assertEqual(kind, "error")
            self.assertEqual(str(error), "sin red")


if __name__ == "__main__":
    unittest.main()
