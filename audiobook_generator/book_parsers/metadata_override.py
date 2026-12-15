"""Use book metadata from elsewhere (e.g. a Calibre library) instead of the EPUB's own.

The text and chapters still come from the book; only the fields that are given replace
what the book file says.
"""

import mimetypes
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

from audiobook_generator.book_parsers.base_book_parser import BaseBookParser, get_book_parser
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.cover_image import CoverImage


@dataclass
class MetadataOverride:
    title: Optional[str] = None
    author: Optional[str] = None
    year: Optional[str] = None
    description: Optional[str] = None  # plain text
    genre: Optional[str] = None
    cover_path: Optional[str] = None

    def is_empty(self) -> bool:
        return not any(vars(self).values())


class OverridingBookParser(BaseBookParser):
    """Delegates to another parser, replacing the metadata fields that are set."""

    def __init__(self, parser: BaseBookParser, override: MetadataOverride):
        # The wrapped parser has already been configured and validated.
        self.config = parser.config
        self._parser = parser
        self._override = override

    def validate_config(self):
        pass

    def get_book(self):
        return self._parser.get_book()

    def get_book_title(self) -> str:
        return self._override.title or self._parser.get_book_title()

    def get_book_author(self) -> str:
        return self._override.author or self._parser.get_book_author()

    def get_book_year(self) -> Optional[str]:
        return self._override.year or self._parser.get_book_year()

    def get_book_description(self) -> Optional[str]:
        return self._override.description or self._parser.get_book_description()

    def get_book_genre(self) -> Optional[str]:
        return self._override.genre or self._parser.get_book_genre()

    def get_book_cover(self) -> Optional[CoverImage]:
        path = self._override.cover_path
        if path:
            try:
                with open(path, "rb") as handle:
                    data = handle.read()
            except OSError:
                data = b""
            if data:
                return CoverImage(data=data, mime=mimetypes.guess_type(path)[0] or "image/jpeg")
        return self._parser.get_book_cover()

    def get_chapters(self, break_string) -> List[Tuple[str, str]]:
        return self._parser.get_chapters(break_string)


def parser_factory_with(override: Optional[MetadataOverride]) -> Callable[[GeneralConfig], BaseBookParser]:
    """A book parser factory for ConversionService that applies the override."""
    if override is None or override.is_empty():
        return get_book_parser

    def factory(config: GeneralConfig) -> BaseBookParser:
        return OverridingBookParser(get_book_parser(config), override)

    return factory
