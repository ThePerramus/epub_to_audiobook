import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from audiobook_generator.gui.settings import GuiSettings, load_settings, save_settings


class TestSettings(unittest.TestCase):
    def test_round_trip(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sub" / "gui.json"
            settings = GuiSettings(output_dir="D:/Audiolibros", output_m4b=False, geometry="800x700+10+10")
            settings.voice.voice = "es-AR-TomasNeural"
            settings.voice.rate = 15
            settings.text.footnote_mode = "remove"
            settings.text.remove_urls = True
            settings.worker_count = 3
            settings.show_advanced = True
            save_settings(settings, path)
            self.assertEqual(load_settings(path), settings)

    def test_missing_or_corrupt_file_gives_defaults(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gui.json"
            self.assertEqual(load_settings(path), GuiSettings())
            path.write_text("{roto", encoding="utf-8")
            self.assertEqual(load_settings(path), GuiSettings())

    def test_wrong_types_and_unknown_keys_are_ignored(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gui.json"
            path.write_text(json.dumps({
                "output_dir": 5, "output_m4b": "sí", "extra": 1, "geometry": "900x700",
                "voice": {"rate": "rápido", "voice": "es-MX-DaliaNeural", "otro": 1},
            }), encoding="utf-8")
            settings = load_settings(path)
            self.assertEqual(settings.output_dir, "")
            self.assertTrue(settings.output_m4b)
            self.assertEqual(settings.geometry, "900x700")
            self.assertEqual(settings.voice.rate, 0)
            self.assertEqual(settings.voice.voice, "es-MX-DaliaNeural")

    def test_bool_and_int_are_not_mixed(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gui.json"
            path.write_text(json.dumps({"worker_count": True, "output_m4b": 0, "text": {"remove_urls": 1},
                                        "voice": {"pitch": False}}), encoding="utf-8")
            settings = load_settings(path)
            self.assertEqual(settings.worker_count, 1)
            self.assertTrue(settings.output_m4b)
            self.assertFalse(settings.text.remove_urls)
            self.assertEqual(settings.voice.pitch, 0)

    def test_non_object_file_gives_defaults(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "gui.json"
            path.write_text("[1, 2]", encoding="utf-8")
            self.assertEqual(load_settings(path), GuiSettings())


if __name__ == "__main__":
    unittest.main()
