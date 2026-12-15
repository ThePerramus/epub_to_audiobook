"""Calibre plugin: convert the selected books into M4B audiobooks with Edge TTS voices.

The conversion itself is done by the EPUB a Audiolibro app (its "epub-to-audiobook-batch.exe"),
run in the background as Calibre jobs, one book at a time. Audiobooks are saved to a folder
outside the library; the library is never modified.
"""

from calibre.customize import InterfaceActionBase


class EpubAAudiolibroPlugin(InterfaceActionBase):
    name = "EPUB a Audiolibro"
    description = ("Convierte los libros seleccionados en audiolibros M4B (capítulos, portada y metadatos) "
                   "con voces de Edge TTS, usando la aplicación EPUB a Audiolibro.")
    supported_platforms = ["windows"]
    author = "ThePerramus"
    version = (1, 0, 0)
    minimum_calibre_version = (6, 0, 0)
    actual_plugin = "calibre_plugins.epub_a_audiolibro.ui:AudiobookAction"

    def is_customizable(self):
        return True

    def config_widget(self):
        from calibre_plugins.epub_a_audiolibro.config import ConfigWidget

        return ConfigWidget()

    def save_settings(self, config_widget):
        config_widget.save_settings()
