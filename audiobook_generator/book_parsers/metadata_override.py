"""Use book metadata from elsewhere (e.g. a Calibre library) instead of the EPUB's own.

The text and chapters still come from the book; only the fields that are given replace
what the book file says. Year, description and genre are not part of the book parser: they
go into the audiobook tags afterwards (see gui.book_info).
"""

import mimetypes
from collections.abc import Callable
from dataclasses import dataclass

from audiobook_generator.book_parsers.base_book_parser import (
    BaseBookParser,
    get_book_parser,
)
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.cover_image import CoverImage


@dataclass
class MetadataOverride:
    title: str | None = None
    author: str | None = None
    year: str | None = None
    description: str | None = None  # plain text
    genre: str | None = None
    cover_path: str | None = None

    def is_empty(self) -> bool:
        return not any(vars(self).values())

    def replaces_parser_fields(self) -> bool:
        return bool(self.title or self.author or self.cover_path)


class OverridingBookParser:
    """Wraps a book parser, replacing title, author and cover when they are given.
    Everything else (chapters, language, the book itself) is the wrapped parser's."""

    def __init__(self, parser: BaseBookParser, override: MetadataOverride):
        self._parser = parser
        self._override = override

    def __getattr__(self, name):
        return getattr(self._parser, name)

    def get_book_title(self) -> str:
        return self._override.title or self._parser.get_book_title()

    def get_book_author(self) -> str:
        return self._override.author or self._parser.get_book_author()

    def get_book_cover(self) -> CoverImage | None:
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


def parser_factory_with(override: MetadataOverride | None,
                        base: Callable[[GeneralConfig], BaseBookParser] = get_book_parser,
                        ) -> Callable[[GeneralConfig], BaseBookParser]:
    """A book parser factory for ConversionService that applies the override to base's parser."""
    if override is None or not override.replaces_parser_fields():
        return base

    def factory(config: GeneralConfig) -> BaseBookParser:
        return OverridingBookParser(base(config), override)

    return factory
