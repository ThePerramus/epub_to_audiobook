import base64
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, Mock, patch

import ebooklib
from ebooklib import epub

from audiobook_generator.book_parsers.toc_epub_parser import (
    TocEpubBookParser,
    get_toc_book_parser,
)
from audiobook_generator.core.cover_image import CoverImage
from tests.test_utils import get_azure_config

_FIXTURE_PATH = 'examples/The_Life_and_Adventures_of_Robinson_Crusoe.epub'
PNG_COVER = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


class TestGetBookParser(unittest.TestCase):

    def test_get_epub_book_parser(self):
        # Create a config object with the path to an actual EPUB file
        config = get_azure_config()

        # Call get_toc_book_parser and assert the correct parser is returned
        parser = get_toc_book_parser(config)
        self.assertIsInstance(parser, TocEpubBookParser)
        self.assertEqual(parser.get_book_author(), "Daniel Defoe")
        self.assertEqual(parser.get_book_title(), "The Life and Adventures of Robinson Crusoe")
        self.assertEqual(parser._sanitize_title(parser.get_book_title(), " @BRK#"), "The Life and Adventures of Robinson Crusoe")
        self.assertEqual(parser._sanitize_title("Chapter 1: The @BRK#Start?", " @BRK#"), "Chapter 1: The Start?")
        self.assertEqual(len(parser.get_chapters("   ")), 23)

    def test_uppercase_epub_extension(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "book.EPUB"
            shutil.copyfile(_FIXTURE_PATH, path)
            config = get_azure_config()
            config.input_file = str(path)

            parser = get_toc_book_parser(config)

        self.assertIsInstance(parser, TocEpubBookParser)
        self.assertEqual(parser.get_book_author(), "Daniel Defoe")

    def test_chapters_follow_spine_order(self):
        book = epub.EpubBook()
        book.set_identifier("spine-order")
        book.set_title("Order")
        chapter_2 = epub.EpubHtml(uid="b", file_name="b.xhtml", content="<h1>Second</h1><p>Two.</p>")
        chapter_1 = epub.EpubHtml(uid="a", file_name="z.xhtml", content="<h1>First</h1><p>One.</p>")
        # manifest order: second, first; reading order: first, second
        book.add_item(chapter_2)
        book.add_item(chapter_1)
        book.add_item(epub.EpubNcx())
        book.add_item(epub.EpubNav())
        book.spine = [chapter_1, chapter_2]

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "order.epub")
            epub.write_epub(path, book)
            config = get_azure_config()
            config.input_file = path
            config.search_and_replace_file = None
            chapters = TocEpubBookParser(config).get_chapters(" ")

        self.assertEqual([title for title, _ in chapters], ["First", "Second"])

    def test_separate_glued_blocks(self):
        from bs4 import BeautifulSoup
        html = ('<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                '<h1>INTRODUÇÃO</h1><p>Eu, sim.</p><p><span>V</span>ocê já <b>esteve</b>?</p>'
                '</body></html>')
        soup = BeautifulSoup(html, "lxml-xml")
        TocEpubBookParser._separate_glued_blocks(soup)
        self.assertEqual(soup.get_text(), "INTRODUÇÃO\nEu, sim.\nVocê já esteve?")

        formatted = '<html><body>\n<p>Um.</p>\n<p>Dois.</p>\n</body></html>'
        soup = BeautifulSoup(formatted, "lxml-xml")
        TocEpubBookParser._separate_glued_blocks(soup)
        self.assertEqual(soup.get_text(), BeautifulSoup(formatted, "lxml-xml").get_text())

    def test_unsupported_file_format(self):
        # Set up a config mock with an unsupported file extension
        config = MagicMock(input_file='book.unsupported')

        # The app's parser reads EPUB only and says so
        with self.assertRaisesRegex(ValueError, "Unsupported file format"):
            get_toc_book_parser(config)


class TestGetBookCoverUnit(unittest.TestCase):
    """Unit tests for get_book_cover() — no real EPUB loaded."""

    def setUp(self):
        config = get_azure_config()
        with patch('audiobook_generator.book_parsers.toc_epub_parser.epub.read_epub'):
            self.parser = TocEpubBookParser(config)
        self.parser.book = MagicMock()

    def test_cover_strategy_item_cover_type(self):
        """Strategy 1: item typed as ITEM_COVER."""
        mock_item = MagicMock()
        mock_item.get_content.return_value = b'cover-bytes'
        mock_item.media_type = 'image/jpeg'
        self.parser.book.get_items_of_type.side_effect = lambda t: [mock_item] if t == ebooklib.ITEM_COVER else []

        cover = self.parser.get_book_cover()
        self.assertEqual(cover, CoverImage(data=b'cover-bytes', mime='image/jpeg'))

    def test_cover_strategy_item_by_id(self):
        """Strategy 2: item with id 'cover' that is an image."""
        self.parser.book.get_items_of_type.return_value = []
        mock_item = MagicMock()
        mock_item.media_type = 'image/jpeg'
        mock_item.get_content.return_value = b'id-cover-bytes'
        self.parser.book.get_item_with_id.return_value = mock_item

        cover = self.parser.get_book_cover()
        self.assertEqual(cover, CoverImage(data=b'id-cover-bytes', mime='image/jpeg'))

    def test_cover_strategy_opf_metadata(self):
        """Strategy 3: OPF <meta name='cover' content='<id>'>."""
        self.parser.book.get_items_of_type.return_value = []

        non_image_item = MagicMock()
        non_image_item.media_type = 'application/xhtml+xml'
        real_cover = MagicMock()
        real_cover.get_content.return_value = b'opf-cover-bytes'
        real_cover.media_type = 'image/png'
        self.parser.book.get_item_with_id.side_effect = (
            lambda item_id: non_image_item if item_id == 'cover' else real_cover
        )
        self.parser.book.get_metadata.side_effect = lambda _, key: (
            [(None, {'content': 'cover-image-id'})] if key == 'cover' else []
        )

        cover = self.parser.get_book_cover()
        self.assertEqual(cover, CoverImage(data=b'opf-cover-bytes', mime='image/png'))

    def test_cover_id_with_missing_media_type_falls_back_to_opf_cover(self):
        cover_without_type = Mock(media_type=None)
        opf_cover = Mock(media_type="image/png")
        opf_cover.get_content.return_value = b"opf-cover"
        self.parser.book.get_items_of_type.return_value = []
        self.parser.book.get_item_with_id.side_effect = {"cover": cover_without_type, "art": opf_cover}.get
        self.parser.book.get_metadata.side_effect = lambda ns, key: (
            [(None, {"content": "art"})] if key == "cover" else []
        )

        self.assertEqual(self.parser.get_book_cover(), CoverImage(b"opf-cover", "image/png"))
        cover_without_type.get_content.assert_not_called()

    def test_cover_strategy_filename_contains_cover(self):
        """Strategy 4: first image whose filename contains 'cover'."""
        def get_items_of_type(t):
            if t == ebooklib.ITEM_IMAGE:
                item = MagicMock()
                item.file_name = 'images/cover_art.jpg'
                item.get_content.return_value = b'filename-cover-bytes'
                item.media_type = 'image/jpeg'
                return [item]
            return []

        self.parser.book.get_items_of_type.side_effect = get_items_of_type
        self.parser.book.get_item_with_id.return_value = None
        self.parser.book.get_metadata.return_value = []

        cover = self.parser.get_book_cover()
        self.assertEqual(cover, CoverImage(data=b'filename-cover-bytes', mime='image/jpeg'))

    def test_cover_returns_none_when_not_found(self):
        """All strategies fail → None."""
        self.parser.book.get_items_of_type.return_value = []
        self.parser.book.get_item_with_id.return_value = None
        self.parser.book.get_metadata.return_value = []

        self.assertIsNone(self.parser.get_book_cover())


@unittest.skipUnless(
    os.path.exists(_FIXTURE_PATH),
    f"integration fixture not found: {_FIXTURE_PATH}",
)
class TestGetBookCoverIntegration(unittest.TestCase):
    """Integration test — requires the Robinson Crusoe fixture EPUB."""

    def setUp(self):
        self.parser = get_toc_book_parser(get_azure_config())

    def test_cover_extracted_from_real_epub(self):
        cover = self.parser.get_book_cover()
        self.assertIsInstance(cover, CoverImage)
        self.assertGreater(len(cover.data), 0)
        self.assertEqual(cover.mime, 'image/png')


class TestEpubParserRegressions(unittest.TestCase):
    def setUp(self):
        self.config = get_azure_config()
        self.book = epub.EpubBook()
        with patch.object(epub, "read_epub", return_value=self.book):
            self.parser = TocEpubBookParser(self.config)

    def add_chapter(self, chapter_id, markup, file_name=None):
        item = epub.EpubHtml(uid=chapter_id, file_name=file_name or f"{chapter_id}.xhtml")
        item.get_content = Mock(return_value=markup)
        self.book.add_item(item)
        self.book.spine.append((chapter_id, "yes"))

    def chapter_titles(self, mode="auto"):
        self.config.chapter_mode = mode
        return [(title, text) for title, text in self.parser.get_chapters(" @BRK#") if text.strip()]

    def test_story_without_headings_takes_the_book_title_and_its_title_page(self):
        # "Dos botellas negras": TOC with only the cover, no headings, a short title page.
        self.book.set_title("Dos botellas negras")
        self.add_chapter("titlepage", "<body><div><svg><image href='cover.jpeg'/></svg></div></body>")
        self.add_chapter("credits", "<body><div><span>H. P. Lovecraft</span><p>Dos Botellas Negras</p></div></body>")
        self.add_chapter("story", "<body><div><span>" + "Ninguno de los habitantes cree que mi tío esté muerto. " * 20
                         + "</span></div></body>")
        chapters = self.chapter_titles("spine")
        self.assertEqual([title for title, _ in chapters], ["Dos botellas negras"])
        self.assertTrue(chapters[0][1].startswith("H. P. Lovecraft"))
        self.assertIn("Ninguno de los habitantes", chapters[0][1])

    def test_chapters_without_headings_open_with_the_book_title_then_are_numbered(self):
        self.book.set_title("El libro")
        for number in (1, 2, 3):
            self.add_chapter(f"part{number}", "<body><p>" + f"Texto largo de la parte {number}. " * 20 + "</p></body>")
        self.assertEqual([title for title, _ in self.chapter_titles("spine")], ["El libro", "Capítulo 2", "Capítulo 3"])

    def test_short_first_line_names_a_chapter_without_headings(self):
        self.config.newline_mode = "structure"
        for name in ("ADVERTENCIAS", "ARTICULACIONES"):
            self.add_chapter(name, f"<body><p>{name}</p><p>" + "Texto de la sección. " * 20 + "</p></body>")
        self.assertEqual([title for title, _ in self.chapter_titles("spine")], ["ADVERTENCIAS", "ARTICULACIONES"])

    def test_structure_marks_stay_out_of_heading_titles(self):
        self.config.newline_mode = "structure"
        self.add_chapter("prologo", "<body><h1>PRÓLOGO</h1><p>" + "Texto del prólogo. " * 20 + "</p></body>")
        self.assertEqual([title for title, _ in self.chapter_titles("spine")], ["PRÓLOGO"])

    def test_toc_splits_at_anchors_inside_one_file_and_uses_toc_titles(self):
        self.add_chapter("front", "<body><p>Book Title</p><p>By Someone</p></body>")
        self.add_chapter("body", (
            "<body><h2 id='c1'>One</h2><p>First chapter text that is long enough.</p>"
            "<h2 id='c2'>Two</h2><p>Second chapter text that is long enough.</p></body>"
        ))
        self.book.toc = [epub.Link("body.xhtml#c1", "Chapter 1: Arrival", "n1"),
                         epub.Link("body.xhtml#c2", "Chapter 2: Departure", "n2")]
        self.assertEqual(self.chapter_titles("toc"), [
            # Front matter before the first TOC entry joins the first chapter.
            ("Chapter 1: Arrival", "Book Title By Someone @BRK#One First chapter text that is long enough."),
            ("Chapter 2: Departure", "Two Second chapter text that is long enough."),
        ])
        # By file the title page joins the first chapter too, instead of being named by its text.
        spine = self.chapter_titles("spine")
        self.assertEqual([title for title, _ in spine], ["One"])
        self.assertTrue(spine[0][1].startswith("Book Title By Someone"))

    def test_toc_resolves_ncx_relative_links_and_nested_sections(self):
        ncx = epub.EpubNcx(file_name="OEBPS/toc.ncx")
        self.book.add_item(ncx)
        self.add_chapter("part", "<body><h1>Part One</h1></body>", file_name="OEBPS/Text/part.xhtml")
        self.add_chapter("c1", "<body><p>" + "Chapter one text. " * 5 + "</p></body>", file_name="OEBPS/Text/c1.xhtml")
        self.add_chapter("c2", "<body><p>" + "Chapter two text. " * 5 + "</p></body>", file_name="OEBPS/Text/c2.xhtml")
        self.book.toc = [(epub.Section("Part One", href="Text/part.xhtml"),
                          [epub.Link("Text/c1.xhtml", "The Beginning", "a"),
                           epub.Link("Text/c2.xhtml", "The End", "b")])]
        titles = [title for title, _ in self.chapter_titles("toc")]
        # The heading-only part page is folded into its first chapter.
        self.assertEqual(titles, ["Part One. The Beginning", "The End"])

    def test_toc_ignores_back_links_and_contents_pages(self):
        self.add_chapter("title", "<body><p id='top'>My Book</p></body>")
        self.add_chapter("contents", (
            "<body><h1>Contents</h1><p><a href='c1.xhtml'>First Chapter</a></p>"
            "<p><a href='c2.xhtml'>Second Chapter</a></p><p><a href='c3.xhtml'>Third Chapter</a></p></body>"
        ))
        for idx, name in enumerate(("First", "Second", "Third"), 1):
            self.add_chapter(f"c{idx}", f"<body><h1>{name} Chapter</h1><p>{'Story text. ' * 10}</p></body>")
        self.book.toc = [epub.Link("c1.xhtml", "First Chapter", "1"), epub.Link("c2.xhtml", "Second Chapter", "2"),
                         epub.Link("c3.xhtml", "Third Chapter", "3"), epub.Link("title.xhtml#top", "Back to top", "4")]
        chapters = self.chapter_titles("toc")
        self.assertEqual([title for title, _ in chapters], ["First Chapter", "Second Chapter", "Third Chapter"])
        self.assertTrue(chapters[0][1].startswith("My Book @BRK#First Chapter"))
        self.assertNotIn("Contents", chapters[0][1])

    def test_auto_mode_falls_back_to_files_when_toc_is_incomplete(self):
        for idx in range(1, 7):
            self.add_chapter(f"c{idx}", f"<body><h1>Chapter {idx}</h1><p>{'Story text. ' * 50}</p></body>")
        self.add_chapter("credits", "<body><h1>Credits</h1><p>Some credits.</p></body>")
        # Only the first page and the credits are listed: the first "chapter" would hold the whole story.
        self.book.toc = [epub.Link("c1.xhtml", "Cover", "1"), epub.Link("credits.xhtml", "Credits", "2")]
        self.assertEqual(len(self.chapter_titles("toc")), 2)
        self.assertEqual([title for title, _ in self.chapter_titles("auto")],
                         [f"Chapter {idx}" for idx in range(1, 7)] + ["Credits"])

    def test_book_year_and_description_metadata(self):
        self.assertIsNone(self.parser.get_book_year())
        self.assertIsNone(self.parser.get_book_description())
        self.book.add_metadata("DC", "date", "2019-05-21T00:00:00+00:00")
        self.book.add_metadata("DC", "description",
                               "<p>A <b>short</b>\n  novel.</p><p>Second<br/>line?</p>")
        self.assertEqual(self.parser.get_book_year(), "2019")
        self.assertEqual(self.parser.get_book_description(), "A short novel.\nSecond\nline?")

    def test_same_file_footnote_modes_and_spoken_markers(self):
        self.add_chapter("chapter", (
            '<body xmlns:epub="http://www.idpf.org/2007/ops">'
            '<p>Before<sup><a id="ref" epub:type="noteref" href="#fn">[1]</a></sup> after.</p>'
            '<aside id="fn"><p>[1] Some <em>note</em> text. <a href="#ref">Return to text</a> ↩</p></aside>'
            '</body>'
        ))
        cases = (
            ("keep", "en-US", "Before[1] after. [1] Some note text. Return to text ↩"),
            ("remove", "en-US", "Before after."),
            ("inline", "en-US", "Before (Note: Some note text. End of note.) after."),
            ("inline", "zh-CN", "Before（注解：Some note text. 回到正文） after."),
            ("inline", "zh-TW", "Before（註解：Some note text. 回到正文） after."),
            ("inline", "zh-HK", "Before（註解：Some note text. 回到正文） after."),
        )
        for mode, language, expected in cases:
            with self.subTest(mode=mode, language=language):
                self.config.footnote_mode = mode
                self.config.language = language
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_relative_endnotes_and_shared_container(self):
        self.add_chapter("chapter", (
            '<p>First<a id="ref1" role="doc-noteref" href="./notes.xhtml#fn1">read note</a> and '
            'second<a id="ref2" href="notes.xhtml#fn1">¹</a> and '
            'third<a id="ref3" href="notes.xhtml#fn1-alt">†</a>.</p>'
        ), "Text/ch1.xhtml")
        self.add_chapter("notes", (
            '<ol><li><span id="fn1"/><span id="fn1-alt"/>1. Shared explanation '
            '<a href="ch1.xhtml#ref1">Return to first</a> '
            '<a href="./ch1.xhtml#ref2">Return to second</a> <a href="#else">↑</a> '
            '<a href="ch1.xhtml#ref3">Return to third</a></li></ol>'
        ), "Text/notes.xhtml")
        self.config.footnote_mode = "inline"

        chapters = self.parser.get_chapters(" ")
        self.assertEqual(chapters[0][1].count("(Note: Shared explanation End of note.)"), 3)
        self.assertNotIn("Return", chapters[0][1])
        self.assertEqual(chapters[1][1], "")

        self.config.footnote_mode = "remove"
        self.assertEqual([text for _, text in self.parser.get_chapters(" ")], ["First and second and third.", ""])

    def test_resolves_basename_only_when_unambiguous(self):
        self.add_chapter("chapter", '<p>Read<a href="notes.xhtml#n">[1]</a>.</p>', "Text/chapter.xhtml")
        self.add_chapter("notes", '<aside id="n">Unique note.</aside>', "Endnotes/notes.xhtml")
        self.config.footnote_mode = "inline"
        self.assertIn("(Note: Unique note. End of note.)", self.parser.get_chapters(" ")[0][1])

        self.add_chapter("other", '<aside id="n">Other note.</aside>', "Other/notes.xhtml")
        self.assertEqual(
            [text for _, text in self.parser.get_chapters(" ")],
            ["Read[1].", "Unique note.", "Other note."],
        )

    def test_exact_relative_path_wins_over_basename_and_decodes_fragment(self):
        self.add_chapter("chapter", (
            '<p>Read<a href="../Endnotes/my%20notes.xhtml#%E6%B3%A8">注1</a>.</p>'
        ), "Text/chapter.xhtml")
        self.add_chapter("other", '<aside id="注">Other note.</aside>', "Other/my notes.xhtml")
        self.add_chapter("notes", '<aside id="注">Right note.</aside>', "Endnotes/my notes.xhtml")
        self.config.footnote_mode = "inline"

        chapters = self.parser.get_chapters(" ")
        self.assertIn("(Note: Right note. End of note.)", chapters[0][1])
        self.assertEqual([text for _, text in chapters[1:]], ["Other note.", ""])

    def test_preserves_cross_references_and_unresolved_or_unsafe_targets(self):
        original_text = "See Chapter 2 for details. Missing1, remote2, body3, section4 and heading5."
        self.add_chapter("chapter", (
            '<body id="body"><p><a href="ch2.xhtml#sec1">See Chapter 2 for details</a>. '
            'Missing<a href="#missing">1</a>, remote<a href="https://example.org/ch2.xhtml#sec1">2</a>, '
            'body<a href="#body">3</a>, section<a href="ch2.xhtml#section">4</a> and '
            'heading<a href="ch2.xhtml#heading">5</a>.</p></body>'
        ))
        self.add_chapter("ch2", (
            '<section id="section"><h1 id="heading">Chapter 2</h1><p id="sec1">Some details.</p></section>'
        ))
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(
                    [text for _, text in self.parser.get_chapters(" ")],
                    [original_text, "Chapter 2 Some details."],
                )

    def test_numbered_links_to_prose_and_explicit_link_to_section_wrapper(self):
        self.add_chapter("chapter", (
            '<body><p>See paragraph <a href="#para">2</a> and '
            '<a role="doc-noteref" href="#wrapper">[3]</a>.</p>'
            '<p id="para">Ordinary prose.</p>'
            '<div id="wrapper"><section><p>Whole section.</p></section></div>'
            '<nav><a href="#intro">1</a></nav><p id="intro">1. Introduction.</p></body>'
        ))
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1],
                                 "See paragraph 2 and [3]. Ordinary prose. Whole section. 1 1. Introduction.")

    def test_numeric_backlink_to_citation_preserves_prose(self):
        self.add_chapter("chapter", (
            '<body><p id="passage">Read<a id="ref" href="#note">[1]</a> on.</p>'
            '<aside id="note">Explanation <sup><a href="#ref">1</a></sup>'
            '<a href="#passage">Return to passage</a></aside></body>'
        ))
        for mode, expected in (
            ("remove", "Read on."),
            ("inline", "Read (Note: Explanation End of note.) on."),
        ):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_plain_numbered_link_keeps_numbered_paragraph(self):
        self.add_chapter("chapter", (
            '<body><p>See step <a href="#step2">2</a>.</p>'
            '<p id="step2">2. Turn the handle.</p></body>'
        ))
        for mode in ("remove", "inline"):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], "See step 2. 2. Turn the handle.")

    def test_semantic_endnote_sections(self):
        self.add_chapter("chapter", (
            '<body xmlns:epub="http://www.idpf.org/2007/ops">'
            '<p>First<a role="doc-noteref" href="#f">[1]</a>. '
            'Second<a href="#g">2</a>.</p>'
            '<section id="f" role="doc-endnote"><p>Explanation.</p></section>'
            '<section epub:type="rearnote"><p id="g">More detail.</p></section></body>'
        ))
        for mode, expected in (
            ("remove", "First. Second."),
            ("inline", "First (Note: Explanation. End of note.) . Second (Note: More detail. End of note.) ."),
        ):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_plain_numbered_link_resolves_target_with_class_or_backlink(self):
        self.add_chapter("chapter", (
            '<body><p>Read<a href="#a">1</a> and <a id="citation" href="#b">2</a> next.</p>'
            '<p id="a" class="footnote">First note.</p>'
            '<p id="b">Second note. <a href="#citation">Return</a></p></body>'
        ))
        for mode, expected in (
            ("remove", "Read and next."),
            ("inline", "Read (Note: First note. End of note.) and (Note: Second note. End of note.) next."),
        ):
            with self.subTest(mode=mode):
                self.config.footnote_mode = mode
                self.assertEqual(self.parser.get_chapters(" ")[0][1], expected)

    def test_superscript_contents_and_empty_notes(self):
        self.add_chapter("chapter", (
            '<body><p>Read<sup id="one"><a href="#n1">citation text</a> and x</sup> '
            'then <a href="#n2"><sup>another label</sup></a> and <a href="#n3"><img src="icon.png"/></a>end.</p>'
            '<dl><dd><a id="n1"/>First explanation.<a href="#one">Return to citation</a></dd></dl>'
            '<p id="n2"><a href="#missing">↩️</a></p><p id="n3">Another explanation.</p></body>'
        ))
        self.config.footnote_mode = "inline"
        self.assertEqual(
            self.parser.get_chapters(" ")[0][1],
            "Read (Note: First explanation. End of note.) and x then and (Note: Another explanation. End of note.) end.",
        )

    def test_inline_notes_keep_numbers_when_legacy_cleanup_is_enabled(self):
        self.add_chapter("chapter", (
            '<body><p>Text[8] before.2<a href="#n">[1]</a> After.3</p>'
            '<p id="n">[1] See Table A2 and sample [3.4].</p></body>'
        ))
        self.config.footnote_mode = "inline"
        self.config.remove_endnotes = True
        self.config.remove_reference_numbers = True
        self.assertEqual(
            self.parser.get_chapters(" ")[0][1],
            "Text before. (Note: See Table A2 and sample [3.4]. End of note.) After.",
        )

    def test_remove_urls_preserves_sentence_punctuation_and_other_text(self):
        raw = (
            'Visit https://example.org/a_(b), then email MAILTO:hi@example.org. '
            'Try FTP://example.org or "ftps://example.org/file". '
            '（https://例子.测试/path），再读。 See (https://example.org/test). '
            'See https://example.org/wiki_(test). Visit example.org. 参见https://example.org。'
        )
        self.add_chapter("chapter", f"<p>{raw}</p>")
        self.assertEqual(self.parser.get_chapters(" ")[0][1], raw)

        self.config.remove_urls = True
        self.assertEqual(
            self.parser.get_chapters(" ")[0][1],
            'Visit, then email. Try or "". （），再读。 See (). See. Visit example.org. 参见。',
        )

    def test_remove_urls_also_applies_inside_inline_notes(self):
        self.add_chapter("chapter", (
            '<body><p>Read<a href="#note">[1]</a>.</p>'
            '<aside id="note">[1] Download https://example.org/file1.</aside></body>'
        ))
        self.config.footnote_mode = "inline"
        self.config.remove_urls = True
        self.config.remove_endnotes = True
        self.assertIn("(Note: Download. End of note.)", self.parser.get_chapters(" ")[0][1])

    def test_remove_urls_preserves_adjacent_chinese_prose(self):
        self.add_chapter("chapter", '<p>详情见<a href="https://example.org">https://example.org</a>了解更多。</p>')
        self.config.remove_urls = True
        self.assertEqual(self.parser.get_chapters(" ")[0][1], "详情见了解更多。")

    def test_chinese_conversion_applies_to_text_and_title_before_sanitizing(self):
        module = ModuleType("opencc")
        module.OpenCC = Mock()
        for mode, source, expected in (("t2s", "繁體", "繁体"), ("s2t", "简体", "簡體")):
            with self.subTest(mode=mode):
                self.book.spine.clear()
                self.add_chapter(mode, f"<body><h1>{source}！</h1><p>正文 {source}。</p></body>")
                self.config.zh_convert = mode
                converter = module.OpenCC.return_value
                converter.reset_mock()
                converter.convert.side_effect = lambda text, source=source, expected=expected: text.replace(source, expected)
                with patch.dict("sys.modules", {"opencc": module}):
                    self.assertEqual(
                        self.parser.get_chapters(" "),
                        [(f"{expected}！", f"{expected}！ 正文 {expected}。")],
                    )
                module.OpenCC.assert_called_with(mode)
                converter.convert.assert_any_call(f"{source}！")
                self.assertEqual(converter.convert.call_count, 2)

    def test_opencc_is_optional_and_missing_dependency_error_is_actionable(self):
        self.add_chapter("chapter", "<p>繁體</p>")
        with patch.dict("sys.modules", {"opencc": None}):
            self.assertEqual(self.parser.get_chapters(" ")[0][1], "繁體")
            self.config.zh_convert = "t2s"
            with self.assertRaisesRegex(ImportError, r"--zh_convert.*pip install opencc-python-reimplemented"):
                self.parser.get_chapters(" ")
            self.config.zh_convert = "bogus"
            with self.assertRaisesRegex(ValueError, r"Invalid Chinese conversion mode: bogus"):
                self.parser.get_chapters(" ")

    def test_remove_endnotes_preserves_decimals(self):
        self.config.remove_endnotes = True
        self.add_chapter("chapter", (
            '<p>6.9公里 3.14 v2.5 12.34% sentence.1 word2 "hello."3 '
            'end.12 word1 “quote.”3 sentence!4 word.12</p>'
        ))

        _, text = self.parser.get_chapters(" ")[0]
        self.assertEqual(
            text, '6.9公里 3.14 v2.5 12.34% sentence. word "hello." end. word “quote.” sentence! word.',
        )

    def test_search_and_replace_no_trailing_newline(self):
        self.add_chapter("chapter", "<p>Olá remove fim</p>")
        with tempfile.TemporaryDirectory() as directory:
            replacements = Path(directory) / "replacements.txt"
            replacements.write_bytes(
                "# comentário==ignored\r\n==ignored\r\nOlá==你好==世界\r\nremove ==\r\nfim==terminou"
                .encode()
            )
            self.config.search_and_replace_file = replacements
            _, text = self.parser.get_chapters(" ")[0]
        self.assertEqual(text, "你好==世界 terminou")

    def test_cover_fallback_without_opf_namespace(self):
        self.book.metadata.clear()
        self.assertIsNone(self.parser.get_book_cover())
        self.book.add_item(epub.EpubImage("art", "images/cover.png", "image/png", b"art"))
        self.assertEqual(self.parser.get_book_cover(), CoverImage(b"art", "image/png"))

    def test_cover_from_opf_meta_survives_epub_round_trip(self):
        self.book.set_identifier("opf-cover-test")
        self.book.set_title("Test Book")
        self.book.add_item(epub.EpubImage("front-art", "images/front.png", "image/png", PNG_COVER))
        self.book.add_metadata(None, "meta", "", {"name": "cover", "content": "front-art"})
        chapter = epub.EpubHtml(uid="chapter", file_name="chapter.xhtml", content="<p>Text.</p>")
        self.book.add_item(chapter)
        self.book.add_item(epub.EpubNcx())
        self.book.add_item(epub.EpubNav())
        self.book.spine = [chapter]

        with tempfile.TemporaryDirectory() as directory:
            self.config.input_file = str(Path(directory) / "book.epub")
            epub.write_epub(self.config.input_file, self.book)
            cover = TocEpubBookParser(self.config).get_book_cover()

        self.assertEqual(cover, CoverImage(PNG_COVER, "image/png"))

    def test_opf_meta_targeting_xhtml_falls_back_to_cover_image(self):
        self.book.add_item(epub.EpubHtml(uid="front-page", file_name="front.xhtml"))
        self.book.add_metadata("OPF", "meta", "", {"name": "cover", "content": "front-page"})
        self.book.add_item(epub.EpubImage("art", "images/cover.png", "image/png", b"art"))

        self.assertEqual(self.parser.get_book_cover(), CoverImage(b"art", "image/png"))



class TestStructureParagraphs(unittest.TestCase):
    """newline_mode "structure": paragraphs and titles come from the HTML, not from blank lines."""

    @staticmethod
    def convert(html, break_string=" @BRK#"):
        from bs4 import BeautifulSoup

        from audiobook_generator.book_parsers.toc_epub_parser import (
            _mark_structure,
            _structure_text,
        )

        soup = BeautifulSoup(f"<html><body>{html}</body></html>", "html.parser")
        _mark_structure(soup)
        return _structure_text(soup.get_text().strip(), break_string)

    def test_title_page_lines_and_heading_get_pauses(self):
        text = self.convert(
            "<p>EL VIAJERO DE LA ETERNIDAD</p>\n<p>Jorge Claudio Morhain</p>\n<p> </p>"
            "<h1>PRÓLOGO</h1>\n\t<p>Esta adaptación surgió de la amistad hecha en Cañuelas, hace muchos años atrás.</p>")
        self.assertEqual(text, "EL VIAJERO DE LA ETERNIDAD. @BRK#Jorge Claudio Morhain. @BRK#PRÓLOGO. @BRK#"
                               "Esta adaptación surgió de la amistad hecha en Cañuelas, hace muchos años atrás.")

    def test_paragraphs_end_sentences_without_pauses(self):
        long = "Un párrafo largo que no termina con puntuación porque el libro está mal editado"
        text = self.convert(f"<p>{long}</p>\n<p>Otro párrafo.</p><p>«¿Pregunta?»</p><p>Sigue...</p>")
        self.assertEqual(text, f"{long}. Otro párrafo. «¿Pregunta?» Sigue...")

    def test_closing_quotes_keep_the_period_outside(self):
        self.assertEqual(self.convert("<p>Dijo «basta»</p><p>Fin.</p>"), "Dijo «basta». @BRK#Fin.")

    def test_line_breaks_inside_a_paragraph(self):
        verse = "segundo verso que es un poco más largo que el primero, y sigue"
        self.assertEqual(self.convert(f"<p>Primer verso<br/>{verse}</p>"), f"Primer verso. {verse}.")

    def test_numbered_chapter_heading_is_separated(self):
        text = self.convert("<h2>3</h2><p>Era una noche oscura y tormentosa, como tantas otras en el puerto.</p>")
        self.assertEqual(text, "3. @BRK#Era una noche oscura y tormentosa, como tantas otras en el puerto.")

    def test_toc_markers_stay_outside_the_punctuation(self):
        from audiobook_generator.book_parsers.toc_epub_parser import _toc_marker

        marker = _toc_marker(1)
        text = self.convert(f"<p>Primera parte sin punto</p>{marker}<h1>Capítulo uno</h1><p>Texto del capítulo.</p>")
        self.assertIn("Primera parte sin punto.", text)
        self.assertIn("Capítulo uno.", text)
        self.assertNotIn("@BRK#.", text)
        self.assertNotIn(f"{marker}.", text)


if __name__ == '__main__':
    unittest.main()
