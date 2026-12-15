import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from audiobook_generator.book_parsers.base_book_parser import BaseBookParser, get_book_parser
from audiobook_generator.book_parsers.metadata_override import (
    MetadataOverride,
    OverridingBookParser,
    parser_factory_with,
)
from audiobook_generator.core.conversion_service import m4b_extra_tags
from audiobook_generator.core.cover_image import CoverImage


class FakeParser(BaseBookParser):
    def __init__(self):
        self.config = SimpleNamespace()

    def validate_config(self):
        pass

    def get_book_title(self):
        return "Título del EPUB"

    def get_book_author(self):
        return "Autor del EPUB"

    def get_book_year(self):
        return "2001"

    def get_book_description(self):
        return "Descripción del EPUB"

    def get_book_cover(self):
        return CoverImage(data=b"epub", mime="image/png")

    def get_chapters(self, break_string):
        return [("Uno", "texto")]


class TestOverride(unittest.TestCase):
    def test_given_fields_replace_the_books_own(self):
        with TemporaryDirectory() as directory:
            cover = Path(directory) / "cover.jpg"
            cover.write_bytes(b"calibre")
            parser = OverridingBookParser(FakeParser(), MetadataOverride(
                title="Título de Calibre", genre="Cuentos", cover_path=str(cover)))
            self.assertEqual(parser.get_book_title(), "Título de Calibre")
            self.assertEqual(parser.get_book_author(), "Autor del EPUB")
            self.assertEqual(parser.get_book_year(), "2001")
            self.assertEqual(parser.get_book_description(), "Descripción del EPUB")
            self.assertEqual(parser.get_book_genre(), "Cuentos")
            self.assertEqual(parser.get_book_cover(), CoverImage(data=b"calibre", mime="image/jpeg"))
            self.assertEqual(parser.get_chapters(" "), [("Uno", "texto")])

    def test_missing_cover_file_falls_back_to_the_books(self):
        parser = OverridingBookParser(FakeParser(), MetadataOverride(cover_path="no-existe.jpg"))
        self.assertEqual(parser.get_book_cover().data, b"epub")

    def test_empty_override_keeps_the_default_factory(self):
        self.assertIs(parser_factory_with(None), get_book_parser)
        self.assertIs(parser_factory_with(MetadataOverride()), get_book_parser)
        self.assertIsNot(parser_factory_with(MetadataOverride(title="x")), get_book_parser)

    def test_genre_tag(self):
        config = SimpleNamespace(tts="edge", voice_name="es-AR-ElenaNeural", model_name=None)
        inspection = SimpleNamespace(book_author="A", book_year=None, book_description=None, book_genre=None)
        self.assertEqual(m4b_extra_tags(config, inspection)["genre"], "Audiobook")
        inspection.book_genre = "Cuentos, Ficción"
        self.assertEqual(m4b_extra_tags(config, inspection)["genre"], "Cuentos, Ficción")


if __name__ == "__main__":
    unittest.main()
