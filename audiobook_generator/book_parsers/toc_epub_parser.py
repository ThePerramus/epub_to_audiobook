"""EPUB chapters as this fork's desktop app and Calibre plugin read them.

The app's own parser, kept apart from the upstream EpubBookParser (epub_book_parser.py) and
handed to ConversionService through its book_parser_factory. Compared with the upstream one on a
test library of Spanish books (December 2026), it splits chapters by the table of contents
without shifting titles, keeps each story of an anthology apart, leaves out the printed table of
contents, and offers chapter_mode "auto" | "toc" | "spine" and newline_mode "structure" (pauses
after headings and short title lines).
"""
import logging
import posixpath
import re
from collections import defaultdict
from itertools import chain, groupby
from urllib.parse import unquote, urlsplit

import ebooklib
from bs4 import BeautifulSoup
from bs4.element import CData, NavigableString
from ebooklib import epub

from audiobook_generator.book_parsers.base_book_parser import BaseBookParser
from audiobook_generator.config.general_config import GeneralConfig
from audiobook_generator.core.cover_image import CoverImage

logger = logging.getLogger(__name__)

_BLOCK_TAGS = {
    "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "dl", "dt", "dd",
    "blockquote", "pre", "table", "tr", "td", "th", "caption", "figure", "figcaption",
    "section", "article", "aside", "header", "footer", "nav", "body",
}

_URL_START = r"(?<![ \t])[ \t]*(?ai:\b(?:https?://|ftps?://|mailto:))"
_URL_CHAR = r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]"
_URL = re.compile(rf"{_URL_START}{_URL_CHAR}+")
# Keep support for dotted Unicode hostnames that start with a non-ASCII letter.
# Their path and query use the same ASCII characters as other URLs.
_UNICODE_HOST_URL = re.compile(
    rf"{_URL_START}(?![A-Za-z0-9])[^\W_](?:[^\W_]|-)*(?:\.(?:[^\W_]|-)+)+"
    rf"(?:[/:?#]{_URL_CHAR}*)?"
)
_SENTENCE_PUNCTUATION = ".,!?;:。．，、；：！？"
_CLOSING_BRACKETS = {")": "(", "]": "["}
_NUMBER_MARKER = r"\d+(?:\.\d+)*"
_BRACKETED_MARKER = rf"(?:\[{_NUMBER_MARKER}\]|\({_NUMBER_MARKER}\))"
_SYMBOL_MARKER = r"[*†‡§¹²³⁴⁵⁶⁷⁸⁹⁰]+"
_FOOTNOTE_MARKER = re.compile(rf"(?:{_BRACKETED_MARKER}|[注註]{_NUMBER_MARKER}|{_SYMBOL_MARKER})")
_NOTE_ID = re.compile(r"(?:footnote|endnote|note|fn|nt|n|注|註)(?:$|[\d_.:-])", re.IGNORECASE)
_LEADING_NOTE_MARKER = re.compile(
    rf"^(?:{_BRACKETED_MARKER}|{_NUMBER_MARKER}[.)](?!\d)|"
    rf"(?:[注註]{_NUMBER_MARKER}|{_SYMBOL_MARKER})(?=\s|$))\s*"
)
_BACK_ARROW = re.compile(r"[↩⤴↑↺⏎][\ufe0e\ufe0f]?")
_ENDNOTE_NUMBER = re.compile(r'(?<!\d\.)(?<=[a-zA-Z.,!?;”")])(?!\d+\.\d)\d+')
_REFERENCE_NUMBER = re.compile(r"\[\d+(\.\d+)?\]")


def _strip_url(match: re.Match[str]) -> str:
    url = match[0]
    end = len(url)
    unpaired = {}
    punctuation = _SENTENCE_PUNCTUATION
    if match.start() and match.string[match.start() - 1] == "'":
        punctuation += "'"
    while end:
        last = url[end - 1]
        if last in _CLOSING_BRACKETS:
            if last not in unpaired:
                unpaired[last] = url.count(last) - url.count(_CLOSING_BRACKETS[last])
            if unpaired[last] <= 0:
                break
            unpaired[last] -= 1
        elif last not in punctuation:
            break
        end -= 1

    suffix = url[end:]
    following = match.string[match.end():match.end() + 1]
    if suffix or (following and following in _SENTENCE_PUNCTUATION + ")]）］】》"):
        return suffix
    # Retain the original word boundary when the URL was preceded by spaces.
    return url[:len(url) - len(url.lstrip(" \t"))]


def _remove_urls(text: str) -> str:
    return _URL.sub(_strip_url, _UNICODE_HOST_URL.sub(_strip_url, text))


def _get_zh_converter(mode: str):
    if not mode or mode == "none":
        return None
    if mode not in ("t2s", "s2t"):
        raise ValueError(f"Invalid Chinese conversion mode: {mode}")
    try:
        from opencc import OpenCC
    except ImportError as error:
        raise ImportError(
            "Chinese conversion (--zh_convert) requires opencc-python-reimplemented. "
            "Install it with: pip install opencc-python-reimplemented (or pip install '.[zh]')"
        ) from error
    return OpenCC(mode)


# In "auto" chapter mode, fall back to one chapter per file when the TOC would make
# the longest chapter more than this many times longer than splitting by file.
TOC_MAX_LENGTH_RATIO = 3

# TOC entry markers: private-use characters that no text cleanup step touches.
_TOC_MARKER_BASE = 0xF0000
_TOC_MARKER = re.compile("([\U000F0000-\U000FFFFD])")


def _toc_marker(idx: int) -> str:
    return "" + chr(_TOC_MARKER_BASE + idx) + ""


def _longest_increasing(values) -> set:
    """Positions of a longest strictly increasing subsequence (O(n log n))."""
    from bisect import bisect_left
    values = list(values)
    tail_values, tail_positions, previous = [], [], [-1] * len(values)
    for position, value in enumerate(values):
        slot = bisect_left(tail_values, value)
        if slot:
            previous[position] = tail_positions[slot - 1]
        if slot == len(tail_values):
            tail_values.append(value)
            tail_positions.append(position)
        else:
            tail_values[slot] = value
            tail_positions[slot] = position
    keep, position = set(), tail_positions[-1] if tail_positions else -1
    while position != -1:
        keep.add(position)
        position = previous[position]
    return keep


def _strip_breaks(text: str, break_string: str) -> str:
    """Trim whitespace and paragraph break strings from both ends of a chapter."""
    token = re.escape(break_string.strip()) if break_string.strip() else r"(?!)"
    return re.sub(rf"^(?:\s|{token})+|(?:\s|{token})+$", "", text)


# newline_mode "structure": paragraphs come from the HTML structure, not from blank lines.
_SOFT_BREAK = "\x01"  # end of a paragraph: becomes the end of a sentence
_HARD_BREAK = "\x02"  # around titles: becomes a real pause (break_string)
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_TITLE_LINE_MAX = 60
_LEADING_TITLE_MAX = 100  # a chapter's first paragraph this short is its title (prose runs longer)
_SENTENCE_END = ".!?…:;,"
_CLOSERS = "»\"”’)]"


def _leading_title(text: str, break_string: str) -> str | None:
    """The text's first paragraph when it is short enough to be a title ("ADVERTENCIAS")."""
    token = break_string.strip()
    first = text.split(token, 1)[0].strip() if token else ""
    if first.endswith(".") and not first.endswith(".."):
        first = first[:-1].rstrip()  # newline_mode "structure" ends title lines with a period
    return first if 0 < len(first) <= _LEADING_TITLE_MAX else None


def _is_title_page(soup) -> bool:
    """A page of only a few short lines that do not end like sentences (author, title)."""
    body = soup.body or soup
    lines = list(body.stripped_strings)
    return 0 < len(lines) <= 6 and all(
        len(line) <= _TITLE_LINE_MAX and line.rstrip(_CLOSERS)[-1:] not in _SENTENCE_END for line in lines)


def _mark_structure(soup) -> None:
    """Mark where paragraphs end and where titles are, in place.

    Headings, and short blocks that do not end like a sentence (a book's title page,
    "Capítulo 3", a lone chapter number), get a real pause before and after. Other blocks
    end their sentence. Real pauses are few on purpose: Edge TTS makes one request per
    stretch between pauses, and each extra request costs about 1.6 s.
    """
    for br in soup.find_all("br"):
        br.replace_with(_SOFT_BREAK)
    for element in soup.find_all([tag for tag in _BLOCK_TAGS if tag != "body"]):
        text = element.get_text(" ", strip=True)
        if not text:
            continue
        title_like = element.name in _HEADING_TAGS or (
            len(text) <= _TITLE_LINE_MAX and text.rstrip(_CLOSERS)[-1:] not in _SENTENCE_END)
        if title_like:
            element.insert_before(_HARD_BREAK)
            element.append(_HARD_BREAK)
        else:
            element.append(_SOFT_BREAK)


def _structure_text(raw: str, break_string: str) -> str:
    """Turn the marks left by _mark_structure into sentence ends and pauses."""
    text = re.sub(rf"[\s{_SOFT_BREAK}{_HARD_BREAK}]*{_HARD_BREAK}[\s{_SOFT_BREAK}{_HARD_BREAK}]*", _HARD_BREAK, raw)
    text = re.sub(rf"\s*{_SOFT_BREAK}[\s{_SOFT_BREAK}]*", _SOFT_BREAK, text)
    # A paragraph or title without final punctuation gets a period, so the voice stops there
    # instead of running into the next line ("PRÓLOGO Esta adaptación…"). Table-of-contents
    # markers (private use characters) are not text.
    no_end = re.escape(_SENTENCE_END + _CLOSERS)
    markers = "\uE000-\uF8FF\U000F0000-\U000FFFFD"
    text = re.sub(rf"([^{no_end}\s{markers}{_SOFT_BREAK}{_HARD_BREAK}])([{re.escape(_CLOSERS)}]*)(?=[{markers}]*(?:[{_SOFT_BREAK}{_HARD_BREAK}]|\Z))",
                  r"\1\2.", text)
    text = text.strip(f" \t\r\n{_SOFT_BREAK}{_HARD_BREAK}")
    return text.replace(_SOFT_BREAK, " ").replace(_HARD_BREAK, break_string)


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


class TocEpubBookParser(BaseBookParser):
    def __init__(self, config: GeneralConfig):
        super().__init__(config)
        self.book = epub.read_epub(self.config.input_file, {"ignore_ncx": True})

    def __str__(self) -> str:
        return super().__str__()

    def validate_config(self):
        if self.config.input_file is None:
            raise ValueError("Epub Parser: Input file cannot be empty")
        if not self.config.input_file.lower().endswith(".epub"):
            raise ValueError(f"Epub Parser: Unsupported file format: {self.config.input_file}")

    def get_book(self):
        return self.book

    def get_book_title(self) -> str:
        if self.book.get_metadata('DC', 'title'):
            return self.book.get_metadata("DC", "title")[0][0]
        return "Untitled"

    def get_book_author(self) -> str:
        if self.book.get_metadata('DC', 'creator'):
            return self.book.get_metadata("DC", "creator")[0][0]
        return "Unknown"

    def get_book_year(self) -> str | None:
        # dc:date may be "2015", "2015-03-01" or a full timestamp; keep the first 4-digit year.
        for value, _ in self.book.get_metadata("DC", "date") or []:
            match = re.search(r"\b(\d{4})\b", value or "")
            if match:
                return match.group(1)
        return None

    def get_book_description(self) -> str | None:
        metadata = self.book.get_metadata("DC", "description")
        if not metadata or not metadata[0][0]:
            return None
        return html_to_text(metadata[0][0])

    def get_book_cover(self) -> CoverImage | None:
        """Return a CoverImage, or None if no cover is found."""
        # 1. Items explicitly typed as cover
        for item in self.book.get_items_of_type(ebooklib.ITEM_COVER):
            return CoverImage(data=item.get_content(), mime=item.media_type)

        # 2. Item with id 'cover' that is an image
        cover_item = self.book.get_item_with_id('cover')
        if cover_item and (cover_item.media_type or "").startswith("image/"):
            return CoverImage(data=cover_item.get_content(), mime=cover_item.media_type)

        # 3. OPF metadata <meta name="cover" content="<id>"/>
        try:
            meta = self.book.get_metadata('OPF', 'cover') + [
                (value, attrs)
                for value, attrs in self.book.get_metadata('OPF', 'meta')
                if attrs.get('name') == 'cover'
            ]
        except KeyError:  # EbookLib raises when the namespace is absent.
            meta = []
        for _, attrs in meta:
            cover_id = attrs.get('content')
            if cover_id:
                cover_item = self.book.get_item_with_id(cover_id)
                if cover_item and (cover_item.media_type or "").startswith("image/"):
                    return CoverImage(data=cover_item.get_content(), mime=cover_item.media_type)

        # 4. Fallback: first image whose name contains 'cover'
        for item in self.book.get_items_of_type(ebooklib.ITEM_IMAGE):
            if 'cover' in item.file_name.lower():
                return CoverImage(data=item.get_content(), mime=item.media_type)

        logger.warning("No cover image found in EPUB")
        return None

    def get_chapters(self, break_string) -> list[tuple[str, str]]:
        """Split the book into (title, text) chapters.

        chapter_mode "spine" makes one chapter per spine document (titles from title_mode);
        "toc" splits at the table of contents entries, including anchors inside a document,
        and uses the TOC titles; "auto" (default) uses the TOC when it looks reliable.
        """
        mode = getattr(self.config, "chapter_mode", None) or "auto"
        if mode not in ("auto", "toc", "spine"):
            raise ValueError(f"Invalid chapter mode: {mode}")
        if mode == "spine":
            return self._get_spine_chapters(break_string)

        toc_chapters = self._get_toc_chapters(break_string)
        if toc_chapters is None:
            if mode == "toc":
                logger.warning("The EPUB has no usable table of contents; splitting chapters by file instead.")
            return self._get_spine_chapters(break_string)
        if mode == "toc":
            return toc_chapters

        spine_chapters = self._get_spine_chapters(break_string)
        if self._toc_is_reliable(toc_chapters, spine_chapters):
            logger.info("Using the table of contents to split chapters (%d chapters).", len(toc_chapters))
            return toc_chapters
        logger.info("The table of contents looks incomplete; splitting chapters by file instead.")
        return spine_chapters

    @staticmethod
    def _toc_is_reliable(toc_chapters, spine_chapters) -> bool:
        """A TOC that lists only a few entries (e.g. only the credits, or only the parts)
        produces chapters far longer than splitting by file; prefer files then."""
        toc_sizes = [len(text) for _, text in toc_chapters if text.strip()]
        spine_sizes = [len(text) for _, text in spine_chapters if text.strip()]
        if len(toc_sizes) < 2:
            return False
        return max(toc_sizes) <= TOC_MAX_LENGTH_RATIO * max(spine_sizes, default=0)

    def _prepare_documents(self, documents):
        inline_notes = {}
        if self.config.footnote_mode in ("remove", "inline"):
            documents = list(documents)
            inline_notes = self._process_footnotes(documents)
        return documents, inline_notes

    def _get_spine_chapters(self, break_string) -> list[tuple[str, str]]:
        chapters = []
        search_and_replaces = self.get_search_and_replaces()
        converter = _get_zh_converter(self.config.zh_convert)
        documents, inline_notes = self._prepare_documents(self._spine_documents())

        for _, soup in documents:
            title_page = _is_title_page(soup)
            front = False  # a heading-less title page, to be joined to the next chapter
            cleaned_text = self._document_text(soup, inline_notes, break_string, search_and_replaces)

            # Get proper chapter title
            if self.config.title_mode == "auto":
                title = ""
                title_levels = ['title', 'h1', 'h2', 'h3']
                for level in title_levels:
                    if soup.find(level):
                        title = soup.find(level).text
                        break
                if title.strip() == "" or re.match(r'^\d{1,3}$',title) is not None:
                    # A short first line is a title in plain text; else _name_untitled names it.
                    title = _leading_title(cleaned_text, break_string)
                    front = title_page
            elif self.config.title_mode == "tag_text":
                title = ""
                title_levels = ['title', 'h1', 'h2', 'h3']
                for level in title_levels:
                    if soup.find(level):
                        title = soup.find(level).text
                        break
                if title.strip() == "":
                    title = "<blank>"
            elif self.config.title_mode == "first_few":
                title = cleaned_text[:60]
            else:
                raise ValueError("Unsupported title_mode")
            if converter is not None:
                cleaned_text = converter.convert(cleaned_text)
                title = converter.convert(title) if title is not None else None
            if title is not None:
                logger.debug(f"Raw title: <{title}>")
                title = self._sanitize_title(title, break_string)
                logger.debug(f"Sanitized title: <{title}>")

            chapters.append((title, cleaned_text, front))
            soup.decompose()
        return self._name_untitled(chapters, break_string)

    def _name_untitled(self, chapters, break_string) -> list[tuple[str, str]]:
        """Join title pages to the text and name the documents without a title (None).

        Their first words make poor titles ("Ninguno de los pocos habitantes que…"). Title
        pages before the first real chapter ("H. P. Lovecraft / Dos botellas negras") join
        the next chapter; an untitled opening chapter (a story, credits) takes the book's
        title; the other untitled ones are numbered.
        """
        merged, front = [], []
        for title, text, title_page in chapters:
            started = any(t.strip() for _, t in merged)
            if not started and title_page:
                front.append(text)
                continue
            if front:
                text, front = break_string.join([*front, text]), []
            merged.append((title, text))
        if front:  # the whole book is a title page
            merged.append((None, break_string.join(front)))

        with_text = [index for index, (_, text) in enumerate(merged) if text.strip()]
        number = {index: position for position, index in enumerate(with_text, 1)}
        named = []
        for index, (title, text) in enumerate(merged):
            if title is None:
                opening = with_text and index == with_text[0]
                title = self.get_book_title() if opening else f"Capítulo {number.get(index, index + 1)}"
            named.append((title, text))
        return named

    def _document_text(self, soup, inline_notes, break_string, search_and_replaces) -> str:
        """Clean one spine document's text (footnotes, newlines, references, user replaces)."""
        structure = self.config.newline_mode == "structure"
        if structure:
            _mark_structure(soup)
        else:
            self._separate_glued_blocks(soup)
        notes = inline_notes.get(id(soup), ())
        protect_notes = bool(notes) and (self.config.remove_endnotes or self.config.remove_reference_numbers)
        if protect_notes:
            # Apply legacy number cleanup only to the prose between the inserted notes.
            parts = []
            for is_note, strings in groupby(soup.strings, key=lambda node: id(node) in notes):
                text = "".join(strings)
                if self.config.remove_urls:
                    text = _remove_urls(text)
                parts.append(text if is_note else self._remove_reference_markers(text))
            raw = "".join(parts)
        else:
            raw = soup.get_text(strip=False)
            if self.config.remove_urls:
                raw = _remove_urls(raw)
        logger.debug(f"Raw text: <{raw[:]}>")

        # Replace excessive whitespaces and newline characters based on the mode
        if structure:
            cleaned_text = _structure_text(raw.strip(), break_string)
        elif self.config.newline_mode == "single":
            cleaned_text = re.sub(r"[\n]+", break_string, raw.strip())
        elif self.config.newline_mode == "double":
            cleaned_text = re.sub(r"[\n]{2,}", break_string, raw.strip())
        elif self.config.newline_mode == "none":
            cleaned_text = re.sub(r"[\n]+", " ", raw.strip())
        else:
            raise ValueError(f"Invalid newline mode: {self.config.newline_mode}")

        logger.debug(f"Cleaned text step 1: <{cleaned_text[:]}>")
        cleaned_text = re.sub(r"\s+", " ", cleaned_text)
        logger.debug(f"Cleaned text step 2: <{cleaned_text[:100]}>")

        if not protect_notes:
            cleaned_text = self._remove_reference_markers(cleaned_text)

        # Does user defined search and replaces
        for search_and_replace in search_and_replaces:
            cleaned_text = re.sub(search_and_replace['search'], search_and_replace['replace'], cleaned_text)
        logger.debug(f"Cleaned text step 5: <{cleaned_text[:100]}>")
        return cleaned_text

    def _toc_entries(self) -> list[tuple[str, str, str]]:
        """Flatten the TOC (all levels, reading order) into (title, path, fragment)."""
        ncx = next((item for item in self.book.get_items()
                    if item.media_type == "application/x-dtbncx+xml"), None)
        ncx_dir = posixpath.dirname(ncx.get_name()) if ncx is not None else ""

        def walk(nodes):
            for node in nodes:
                if isinstance(node, (tuple, list)):
                    section, children = node[0], node[1] if len(node) > 1 else []
                    yield section
                    yield from walk(children)
                else:
                    yield node

        entries = []
        for node in walk(self.book.toc or []):
            href = getattr(node, "href", None) or ""
            if not href:
                continue
            path, _, fragment = href.partition("#")
            path = unquote(path)
            candidates = [posixpath.normpath(path)] if path else []
            if path and ncx_dir:
                # NCX links are relative to the NCX file; nav links are already resolved.
                candidates.append(posixpath.normpath(posixpath.join(ncx_dir, path)))
            title = " ".join((getattr(node, "title", None) or "").split())
            entries.append((title, candidates, unquote(fragment)))
        return entries

    def _get_toc_chapters(self, break_string) -> list[tuple[str, str]] | None:
        """Split at TOC entries, or return None when the TOC cannot be used."""
        entries = self._toc_entries()
        if len(entries) < 2:
            return None

        documents = list(self._spine_documents())
        by_path = dict(documents)
        by_basename = defaultdict(list)
        for path in by_path:
            by_basename[posixpath.basename(path)].append(path)

        def resolve(candidates):
            for candidate in candidates:
                if candidate in by_path:
                    return candidate
            for candidate in candidates:
                matches = by_basename.get(posixpath.basename(candidate), [])
                if len(matches) == 1:
                    return matches[0]
            return None

        # Insert a marker where each TOC entry starts, before any other processing,
        # so anchors are found in the untouched document.
        titles = {}
        start_offsets = defaultdict(int)
        for idx, (title, candidates, fragment) in enumerate(entries):
            path = resolve(candidates)
            if path is None:
                continue
            soup = by_path[path]
            marker = NavigableString(f"\n\n{_toc_marker(idx)}\n\n")
            target = None
            if fragment:
                target = soup.find(attrs={"id": fragment}) or soup.find(attrs={"name": fragment})
            if target is not None:
                target.insert_before(marker)
            else:
                container = soup.find("body") or soup
                container.insert(start_offsets[path], marker)
                start_offsets[path] += 1
            titles[idx] = title
        if len(titles) < 2:
            return None

        search_and_replaces = self.get_search_and_replaces()
        converter = _get_zh_converter(self.config.zh_convert)
        documents, inline_notes = self._prepare_documents(documents)
        texts = []
        for _, soup in documents:
            if not self._is_toc_page(soup):
                texts.append(self._document_text(soup, inline_notes, break_string, search_and_replaces))
            soup.decompose()
        full_text = break_string.join(text for text in texts if text)

        parts = _TOC_MARKER.split(full_text)
        # parts = [text before the first entry, idx, text, idx, text, ...]
        sections = [(ord(marker_char) - _TOC_MARKER_BASE, text)
                    for marker_char, text in zip(parts[1::2], parts[2::2], strict=True)]
        # Entries out of reading order (e.g. a "Back to contents" link) are not chapter
        # starts: keep the longest run of entries in TOC order, merge the rest backwards.
        keep = _longest_increasing(idx for idx, _ in sections)
        leading = parts[0]
        merged = []
        for position, (idx, text) in enumerate(sections):
            if position in keep:
                merged.append([idx, text])
            elif merged:
                merged[-1][1] += break_string + text
            else:
                leading += break_string + text
        leading = _strip_breaks(leading, break_string)
        chapters = []
        for idx, text in merged:
            text = _strip_breaks(text, break_string)
            if not chapters and leading:
                # Front matter before the first TOC entry belongs to the first chapter.
                text = break_string.join(part for part in (leading, text) if part)
            title = titles.get(idx) or text[:60]
            if converter is not None:
                text = converter.convert(text)
                title = converter.convert(title)
            chapters.append((self._sanitize_title(title, break_string), text))
        chapters = self._drop_contents_chapters(chapters, break_string)
        chapters = self._merge_heading_only_chapters(chapters, break_string)
        return chapters if len(chapters) >= 2 else None

    @staticmethod
    def _drop_contents_chapters(chapters, break_string):
        """Drop chapters that are an in-book table of contents: text made mostly of the
        other chapters' titles (e.g. a "Contents" section inside the title page file)."""
        def normalize(value):
            # Compare words only: listings often punctuate titles differently ("I—Start" vs "I. Start").
            if break_string.strip():
                value = value.replace(break_string.strip(), " ")
            return " ".join(re.sub(r"[\W_]+", " ", value.lower()).split())

        titles = {normalize(title) for title, _ in chapters}
        titles = sorted((title for title in titles if len(title) > 3), key=len, reverse=True)
        kept = []
        for title, text in chapters:
            own = normalize(title)
            body = remaining = f" {normalize(text)} "
            found = 0
            for other in titles:
                if other != own and f" {other} " in remaining:
                    found += 1
                    remaining = remaining.replace(f" {other} ", " ")
            # A contents listing is almost nothing but other chapters' titles.
            if found >= 3 and len(remaining.strip()) <= 0.4 * len(body.strip()):
                logger.info("Skipping table of contents section: %s", title)
                continue
            kept.append((title, text))
        return kept

    @staticmethod
    def _merge_heading_only_chapters(chapters, break_string):
        """Fold a chapter that only holds its heading (e.g. a "Part One" page) into the
        next chapter, e.g. "Part One" + "The Arrival" -> "Part One. The Arrival"."""
        merged = []
        pending = None
        for title, text in chapters:
            if pending is not None:
                pending_title, pending_text = pending
                title = f"{pending_title}{'' if pending_title[-1:] in '.:;!?' else '.'} {title}".strip() \
                    if title and pending_title else (title or pending_title)
                text = break_string.join(part for part in (pending_text, text) if part)
                pending = None
            if len(text) <= len(title) + 20 and len(text) < 80:
                pending = (title, text)
                continue
            merged.append((title, text))
        if pending is not None:
            merged.append(pending)
        return merged

    @staticmethod
    def _is_toc_page(soup) -> bool:
        """True for an in-book table of contents page: text made almost entirely of
        links to other parts of the book (it should not be read aloud)."""
        text_len = len("".join(soup.get_text().split()))
        if text_len == 0:
            return False
        links = [a for a in soup.find_all("a", href=True)
                 if not re.match(r"^[a-z][a-z0-9+.-]*:", a["href"], flags=re.IGNORECASE)]
        if len(links) < 3:
            return False
        link_len = sum(len("".join(a.get_text().split())) for a in links)
        return link_len >= 0.7 * text_len

    def _spine_documents(self):
        # The manifest order can differ from the reading order.
        for idref, _ in self.book.spine:
            item = self.book.get_item_with_id(idref)
            if item is not None and item.get_type() == ebooklib.ITEM_DOCUMENT:
                yield posixpath.normpath(item.get_name()), BeautifulSoup(item.get_content(), "lxml-xml")

    def _remove_reference_markers(self, text: str) -> str:
        if self.config.remove_endnotes:
            # Preserve decimals, including embedded values like v2.5.
            text = _ENDNOTE_NUMBER.sub("", text)
        if self.config.remove_reference_numbers:
            text = _REFERENCE_NUMBER.sub("", text)
        return text

    def _process_footnotes(self, documents) -> dict[int, set[int]]:
        by_path = dict(documents)
        by_basename = defaultdict(list)
        for path, soup in by_path.items():
            by_basename[posixpath.basename(path)].append(soup)

        def resolve(path, soup, href):
            try:
                link = urlsplit(href)
            except ValueError:
                return None, ""
            if link.scheme or link.netloc or not link.fragment:
                return None, ""
            if link.path:
                relative_path = unquote(link.path)
                soup = by_path.get(posixpath.normpath(posixpath.join(posixpath.dirname(path), relative_path)))
                if soup is None:
                    matches = by_basename[posixpath.basename(relative_path)]
                    if len(matches) == 1:
                        soup = matches[0]
            return soup, unquote(link.fragment)

        # Resolve every citation before removing any targets. Group by container
        # identity because several fragment IDs can point into the same note.
        paths = {id(soup): path for path, soup in documents}
        target_matches, marker_matches, backlink_candidates = [], [], []
        references = defaultdict(list)
        containers = {}
        for path, soup in documents:
            for anchor in soup.find_all("a", href=True):
                label = anchor.get_text(strip=True)
                if self._is_backlink(anchor, label):
                    continue
                sup = anchor.find_parent("sup")
                explicit = self._is_explicit_noteref(anchor)
                if not explicit and anchor.find_parent("nav") is not None:
                    continue
                marker = explicit or sup is not None or anchor.find("sup") is not None or bool(
                    _FOOTNOTE_MARKER.fullmatch(label)
                )
                target_soup, fragment = resolve(path, soup, anchor["href"])
                target = target_soup.find(id=fragment) if target_soup is not None else None
                container = self._note_container(target)
                if container is None or any(parent is container for parent in anchor.parents):
                    continue
                # A shared superscript may contain multiple links or other text.
                citation = anchor
                if sup and len(sup.find_all("a")) == 1 and sup.get_text(strip=True) == label and all(
                    image.find_parent("a") is anchor for image in sup.find_all("img")
                ):
                    citation = sup
                note_target = self._has_note_target_evidence(container, fragment)
                candidate = (soup, anchor, citation, target_soup, container, not (note_target or marker))
                if note_target:
                    target_matches.append(candidate)
                elif marker:
                    marker_matches.append(candidate)
                else:
                    backlink_candidates.append(candidate)

        # Resolve links to recognizable notes first so their backlinks cannot
        # turn the cited paragraph into a second note.
        backlinks = defaultdict(dict)
        backlink_ids = set()
        for source, anchor, citation, target_soup, container, needs_backlink in chain(
            target_matches, marker_matches, backlink_candidates,
        ):
            if id(anchor) in backlink_ids:
                continue
            citation_ids = set()
            # Backlinks can point to the citation, an inline wrapper, or its paragraph.
            tag = anchor
            while tag is not None:
                if tag.has_attr("id"):
                    citation_ids.add(tag["id"])
                if tag.name in _BLOCK_TAGS:
                    break
                tag = tag.parent
            returning_links = {}
            for link in container.find_all("a", href=True):
                linked_soup, fragment = resolve(paths[id(target_soup)], target_soup, link["href"])
                if (linked_soup is source and fragment in citation_ids
                        or self._is_backlink(link, link.get_text(strip=True))):
                    returning_links[id(link)] = link
            if needs_backlink and not returning_links:
                continue
            key = id(container)
            containers[key] = container
            references[key].append((source, anchor, citation))
            backlinks[key].update(returning_links)
            backlink_ids.update(returning_links)

        note_texts = {}
        for key, container in containers.items():
            references[key] = [ref for ref in references[key] if id(ref[1]) not in backlink_ids]
            if not references[key]:
                continue
            if self.config.footnote_mode == "inline":
                for link in backlinks[key].values():
                    if link.parent is not None:
                        link.decompose()
                self._separate_glued_blocks(container)
                note_text = _BACK_ARROW.sub("", container.get_text())
                note_text = " ".join(note_text.split())
                note_texts[key] = _LEADING_NOTE_MARKER.sub("", note_text, count=1)

        for key, container in containers.items():
            if references[key] and container.parent is not None:
                container.decompose()

        inline_notes = defaultdict(set)
        for key, citations in references.items():
            note = note_texts.get(key)
            for source, _, citation in citations:
                if citation.parent is None:
                    continue
                if note:
                    node = NavigableString(self._format_inline_note(note))
                    citation.replace_with(node)
                    inline_notes[id(source)].add(id(node))
                else:
                    citation.decompose()
        return inline_notes

    @staticmethod
    def _has_epub_type(tag, value: str) -> bool:
        # The XML parser drops the prefix when the EPUB namespace is undeclared.
        return value in tag.get("epub:type", tag.get("type", "")).split()

    def _is_explicit_noteref(self, anchor) -> bool:
        return self._has_epub_type(anchor, "noteref") or anchor.get("role") == "doc-noteref"

    def _is_backlink(self, anchor, label: str) -> bool:
        return self._has_epub_type(anchor, "backlink") or anchor.get("role") == "doc-backlink" or (
            bool(label) and not _BACK_ARROW.sub("", label).strip()
        )

    def _is_typed_note(self, tag) -> bool:
        return tag.get("role") in ("doc-footnote", "doc-endnote") or any(
            self._has_epub_type(tag, kind) for kind in ("footnote", "endnote", "rearnote")
        )

    def _has_note_target_evidence(self, container, fragment: str) -> bool:
        return (
            container.name == "aside"
            or self._is_typed_note(container)
            or any(_NOTE_ID.match(name) for name in (
                fragment, container.get("id", ""), *container.get("class", "").split(),
            ))
        )

    def _note_container(self, target):
        if target is None or self._is_explicit_noteref(target):
            return None
        if self._is_typed_note(target):
            return target
        for parent in target.parents:
            if self._is_typed_note(parent):
                return parent
        if target.name in ("a", "span", "sup"):
            target = target.find_parent(_BLOCK_TAGS | {"html"})
            if target is None:
                return None
        if target.name not in ("aside", "li", "p", "div", "dd"):
            return None
        if target.find(("section", "article", "nav", "body", "html")):
            return None
        if target.find(("aside", "ol", "ul", "h1", "h2", "h3", "h4", "h5", "h6")):
            return None
        if target.name == "div" and len(target.find_all("p", limit=2)) == 2:
            return None
        if len(target.get_text(strip=True)) > 1000:
            return None
        return target

    def _format_inline_note(self, note: str) -> str:
        language = (self.config.language or "").lower()
        if language == "zh-cn":
            return f"（注解：{note} 回到正文）"
        if language in ("zh-tw", "zh-hk"):
            return f"（註解：{note} 回到正文）"
        return f" (Note: {note} End of note.) "

    def get_search_and_replaces(self):
        search_and_replaces = []
        if self.config.search_and_replace_file:
            with open(self.config.search_and_replace_file, encoding="utf-8") as fp:
                for line in fp:
                    line = line.rstrip("\r\n")
                    if "==" not in line or line.startswith(("==", "#")):
                        continue
                    search, replace = line.split("==", 1)
                    search_and_replaces.append({"search": search, "replace": replace})
        return search_and_replaces

    @staticmethod
    def _separate_glued_blocks(soup) -> None:
        # Some EPUBs (e.g. Calibre output) have no whitespace between block tags
        # ("...sim.</p><p>Já..."), so get_text() glues words across paragraphs.
        # Insert a newline only where two text nodes from different block elements
        # touch with no whitespace, leaving well-formatted EPUBs unchanged.
        def block_of(node):
            return next((p for p in node.parents if p.name in _BLOCK_TAGS), None)

        strings = [s for s in soup.find_all(string=True) if type(s) in (NavigableString, CData)]
        for prev, cur in zip(strings, strings[1:], strict=False):
            if not prev or not cur or prev[-1].isspace() or cur[0].isspace():
                continue
            if block_of(prev) is not block_of(cur):
                cur.insert_before("\n")

    @staticmethod
    def _sanitize_title(title, break_string) -> str:
        # Keep the title human-readable (it is used for audio tags and M4B chapter names);
        # only replace MAGIC_BREAK_STRING and collapse whitespace. Filenames are made safe
        # separately by chapter_filename_base / make_safe_filename.
        # Headings read after newline_mode "structure" marked them still carry its marks.
        title = title.replace(break_string, " ").replace(_SOFT_BREAK, " ").replace(_HARD_BREAK, " ")
        return " ".join(title.split())


def get_toc_book_parser(config: GeneralConfig) -> BaseBookParser:
    """book_parser_factory for ConversionService."""
    return TocEpubBookParser(config)
