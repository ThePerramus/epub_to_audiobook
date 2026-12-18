"""Audiobook tags beyond title, author and chapters, added to the finished M4B.

The conversion service writes title, artist, album and chapters. Audiobook players also show
the year, the description, the genre and the narrator, and need the "audiobook" media type to
file the book with audiobooks rather than music: those are written here, with mutagen.
"""

import logging
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)


@dataclass
class BookDetails:
    year: str | None = None
    description: str | None = None  # plain text
    genre: str | None = None

    def merged_with(self, fallback: "BookDetails") -> "BookDetails":
        """These details, with fallback's for the fields that are missing."""
        return BookDetails(*(mine or theirs for mine, theirs in
                             zip(vars(self).values(), vars(fallback).values(), strict=True)))


def html_to_text(html: str) -> str | None:
    """Book descriptions are often HTML: keep paragraph breaks, drop inline markup."""
    # Raw newlines are plain HTML whitespace; only <br> and block ends break lines.
    separator = "\x00"
    soup = BeautifulSoup(html, "html.parser")
    for br in soup.find_all("br"):
        br.replace_with(separator)
    for block in soup.find_all(["p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"]):
        block.append(separator)
    lines = (" ".join(part.split()) for part in soup.get_text().split(separator))
    return "\n".join(line for line in lines if line) or None


def epub_details(path: str) -> BookDetails:
    """Year and description from the EPUB's own metadata (it has no usable genre)."""
    try:
        from ebooklib import epub

        book = epub.read_epub(path, {"ignore_ncx": True})
    except Exception as error:  # a book the converter can read still converts without these
        logger.warning("Could not read the metadata of %s: %s", path, error)
        return BookDetails()
    year = None
    # dc:date may be "2015", "2015-03-01" or a full timestamp; keep the first 4-digit year.
    for value, _ in book.get_metadata("DC", "date") or []:
        match = re.search(r"\b(\d{4})\b", value or "")
        if match:
            year = match.group(1)
            break
    descriptions = book.get_metadata("DC", "description")
    description = html_to_text(descriptions[0][0]) if descriptions and descriptions[0][0] else None
    return BookDetails(year=year, description=description)


def narrator_name(voice_name: str) -> str:
    """The synthetic narrator: 'es-AR-ElenaNeural' -> 'Elena (Edge TTS)'."""
    name = voice_name.split("-", 2)[-1]
    for suffix in ("MultilingualNeural", "Neural"):
        if name.endswith(suffix) and len(name) > len(suffix):
            name = name[: -len(suffix)]
            break
    return f"{name} (Edge TTS)"


def tag_audiobook(path: str, author: str, details: BookDetails, narrator: str | None) -> None:
    """Add album artist, year, genre, description, narrator and the audiobook media type."""
    from mutagen.mp4 import MP4

    audio = MP4(path)
    tags = audio.tags
    if tags is None:
        audio.add_tags()
        tags = audio.tags
    if author:
        tags["aART"] = [author]
    tags["\xa9gen"] = [details.genre or "Audiobook"]
    tags["stik"] = [2]  # iTunes media kind: audiobook
    if details.year:
        tags["\xa9day"] = [details.year]
    if narrator:
        tags["\xa9wrt"] = [narrator]  # composer: what most audiobook players show as narrator
    if details.description:
        tags["desc"] = [details.description[:255]]
        tags["ldes"] = [details.description]
        tags["\xa9cmt"] = [details.description]
    audio.save()
