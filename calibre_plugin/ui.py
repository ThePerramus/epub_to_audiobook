"""The toolbar / context menu action: convert the selected books in the background."""

import json
import os

from calibre.gui2 import Dispatcher, error_dialog, info_dialog, open_local_file
from calibre.gui2.actions import InterfaceAction
from calibre.gui2.threaded_jobs import ThreadedJob
from calibre.ptempfile import PersistentTemporaryFile
from calibre.utils.date import is_date_undefined

from calibre_plugins.epub_a_audiolibro import config
from calibre_plugins.epub_a_audiolibro.runner import run_conversion

JOB_TYPE = "epub_a_audiolibro"  # one job of this type at a time: the rest wait in the queue


class AudiobookAction(InterfaceAction):
    name = "EPUB a Audiolibro"
    action_spec = ("Audiolibro", None, "Convertir los libros seleccionados en audiolibros M4B (Edge TTS)", None)
    action_type = "current"
    action_add_menu = True
    action_menu_clone_qaction = "Convertir a audiolibro"
    dont_add_to = frozenset(["context-menu-device"])

    def genesis(self):
        self.qaction.setIcon(get_icons("images/icon.png", "EPUB a Audiolibro"))  # noqa: F821 (Calibre builtin)
        self.qaction.triggered.connect(self.convert_selected)
        menu = self.qaction.menu()
        self.create_menu_action(menu, "eta-options", "Voz y opciones…", triggered=self.open_app)
        self.create_menu_action(menu, "eta-folder", "Abrir la carpeta de audiolibros", triggered=self.open_folder)
        menu.addSeparator()
        self.create_menu_action(menu, "eta-config", "Configurar el plugin…", triggered=self.show_configuration)

    # ------------------------------------------------------------------ menu actions
    def show_configuration(self):
        self.interface_action_base_plugin.do_user_config(self.gui)

    def open_app(self):
        if not config.open_app():
            self._ask_for_app()

    def open_folder(self):
        folder = config.output_dir()
        if os.path.isdir(folder):
            open_local_file(folder)
        else:
            error_dialog(self.gui, "Carpeta inexistente", f"Todavía no existe la carpeta:\n{folder}", show=True)

    def _ask_for_app(self):
        error_dialog(self.gui, "Falta la aplicación",
                     "Indicá dónde está la aplicación EPUB a Audiolibro en la configuración del plugin.",
                     show=True)
        self.show_configuration()

    # ------------------------------------------------------------------ conversion
    def convert_selected(self):
        rows = self.gui.library_view.selectionModel().selectedRows()
        if not rows:
            return error_dialog(self.gui, "Sin selección", "Seleccioná uno o más libros.", show=True)
        batch = config.batch_path()
        if not batch:
            return self._ask_for_app()

        db = self.gui.current_db.new_api
        model = self.gui.library_view.model()
        output = config.output_dir()
        queued, without_epub = [], []
        for book_id in (model.id(row) for row in rows):
            mi = db.get_metadata(book_id)
            if not db.has_format(book_id, "EPUB"):
                without_epub.append(mi.title)
                continue
            job = ThreadedJob(
                JOB_TYPE, f"Audiolibro: {mi.title}", run_conversion,
                (batch, db.format_abspath(book_id, "EPUB"), output, self._metadata_file(db, book_id, mi)), {},
                Dispatcher(self.conversion_done), max_concurrent_count=1, killable=True)
            self.gui.job_manager.run_threaded_job(job)
            queued.append(mi.title)

        if queued:
            self.gui.status_bar.show_message(
                f"{len(queued)} libro(s) en cola para convertir a audiolibro", 5000)
        if without_epub:
            info_dialog(self.gui, "Libros sin EPUB",
                        "Estos libros no tienen formato EPUB y no se convirtieron.",
                        det_msg="\n".join(without_epub), show=True)

    @staticmethod
    def _metadata_file(db, book_id, mi):
        """Calibre's metadata for the audiobook tags (it is usually tidier than the EPUB's own)."""
        year = None
        if mi.pubdate is not None and not is_date_undefined(mi.pubdate):
            year = str(mi.pubdate.year)
        data = {
            "title": None if mi.is_null("title") else mi.title,
            "authors": [] if mi.is_null("authors") else list(mi.authors),
            "year": year,
            "comments": mi.comments or "",
            "tags": list(mi.tags or []),
            "cover": db.cover(book_id, as_path=True),
        }
        with PersistentTemporaryFile(suffix=".json", prefix="audiolibro-") as handle:
            handle.write(json.dumps(data, ensure_ascii=False).encode("utf-8"))
            return handle.name

    def conversion_done(self, job):
        if job.failed:
            return self.gui.job_exception(job, dialog_title="No se pudo crear el audiolibro")
        self.gui.status_bar.show_message(f"Audiolibro listo: {job.result}", 10000)
