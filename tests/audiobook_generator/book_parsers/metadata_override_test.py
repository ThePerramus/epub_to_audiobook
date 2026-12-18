import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from audiobook_generator.book_parsers.base_book_parser import get_book_parser
from audiobook_generator.book_parsers.metadata_override import (
    MetadataOverride,
    OverridingBookParser,
    parser_factory_with,
)
from audiobook_generator.core.cover_image import CoverImage


class FakeParser:
    config = SimpleNamespace()

    def get_book_title(self):
        return "Título del EPUB"

    def get_book_author(self):
        return "Autor del EPUB"

    def get_book_language(self):
        return "es"

    def get_book_cover(self):
        return CoverImage(data=b"epub", mime="image/png")

    def get_parsed_chapters(self, break_string):
        return ["capítulo"]


class TestOverride(unittest.TestCase):
    def test_given_fields_replace_the_books_own(self):
        with TemporaryDirectory() as directory:
            cover = Path(directory) / "cover.jpg"
            cover.write_bytes(b"calibre")
            parser = OverridingBookParser(FakeParser(), MetadataOverride(
                title="Título de Calibre", cover_path=str(cover)))
            self.assertEqual(parser.get_book_title(), "Título de Calibre")
            self.assertEqual(parser.get_book_author(), "Autor del EPUB")
            self.assertEqual(parser.get_book_cover(), CoverImage(data=b"calibre", mime="image/jpeg"))

    def test_everything_else_is_the_wrapped_parsers(self):
        parser = OverridingBookParser(FakeParser(), MetadataOverride(author="Otro"))
        self.assertEqual(parser.get_book_language(), "es")
        self.assertEqual(parser.get_parsed_chapters(" "), ["capítulo"])
        self.assertIs(parser.config, FakeParser.config)

    def test_missing_cover_file_falls_back_to_the_books(self):
        parser = OverridingBookParser(FakeParser(), MetadataOverride(cover_path="no-existe.jpg"))
        self.assertEqual(parser.get_book_cover().data, b"epub")

    def test_override_without_parser_fields_keeps_the_default_factory(self):
        self.assertIs(parser_factory_with(None), get_book_parser)
        self.assertIs(parser_factory_with(MetadataOverride()), get_book_parser)
        # Year, description and genre go to the audiobook tags, not through the parser.
        self.assertIs(parser_factory_with(MetadataOverride(year="2001", genre="Cuentos")), get_book_parser)
        self.assertIsNot(parser_factory_with(MetadataOverride(title="x")), get_book_parser)


if __name__ == "__main__":
    unittest.main()
