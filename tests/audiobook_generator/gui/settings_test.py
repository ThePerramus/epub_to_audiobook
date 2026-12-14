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


if __name__ == "__main__":
    unittest.main()
