"""Plugin preferences: where the EPUB a Audiolibro app is, and where audiobooks are saved.

Voice, speed and text options are not repeated here: the converter uses the desktop app's own
saved preferences, so they are chosen in one place (the app's window).
"""

import json
import os
import subprocess

from calibre.utils.config import JSONConfig
from qt.core import (
    QFileDialog,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

prefs = JSONConfig("plugins/epub_a_audiolibro")
prefs.defaults["app_path"] = ""
prefs.defaults["output_dir"] = ""

APP_EXE = "EPUB a Audiolibro.exe"
BATCH_EXE = "epub-to-audiobook-batch.exe"


def app_settings():
    """The desktop app's saved preferences (voice, output folder…), or {}."""
    base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), ".config")
    try:
        with open(os.path.join(base, "epub-to-audiobook", "gui.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def app_folder():
    path = prefs["app_path"]
    if not path:
        return None
    return path if os.path.isdir(path) else os.path.dirname(path)


def _tool(name):
    folder = app_folder()
    path = os.path.join(folder, name) if folder else None
    return path if path and os.path.isfile(path) else None


def batch_path():
    return _tool(BATCH_EXE)


def gui_path():
    return _tool(APP_EXE)


def output_dir():
    return (prefs["output_dir"] or app_settings().get("output_dir")
            or os.path.join(os.path.expanduser("~"), "Music", "Audiolibros"))


def open_app():
    path = gui_path()
    if path:
        subprocess.Popen([path], cwd=os.path.dirname(path))
    return path is not None


class ConfigWidget(QWidget):
    def __init__(self):
        QWidget.__init__(self)
        layout = QVBoxLayout(self)
        grid = QGridLayout()
        layout.addLayout(grid)

        grid.addWidget(QLabel("Aplicación EPUB a Audiolibro:"), 0, 0)
        self.app_edit = QLineEdit(prefs["app_path"])
        self.app_edit.setPlaceholderText(f"Ruta de «{APP_EXE}»")
        grid.addWidget(self.app_edit, 0, 1)
        browse_app = QPushButton("Buscar…")
        browse_app.clicked.connect(self.choose_app)
        grid.addWidget(browse_app, 0, 2)

        grid.addWidget(QLabel("Guardar los audiolibros en:"), 1, 0)
        self.output_edit = QLineEdit(prefs["output_dir"])
        self.output_edit.setPlaceholderText(
            "La misma carpeta que usa la aplicación: " + (app_settings().get("output_dir") or output_dir()))
        grid.addWidget(self.output_edit, 1, 1)
        browse_output = QPushButton("Elegir…")
        browse_output.clicked.connect(self.choose_output)
        grid.addWidget(browse_output, 1, 2)

        note = QLabel("La voz, la velocidad, el formato y las opciones de texto son los que tengas elegidos "
                      "en la aplicación EPUB a Audiolibro.")
        note.setWordWrap(True)
        layout.addWidget(note)
        open_button = QPushButton("Abrir la aplicación para elegirlos")
        open_button.clicked.connect(self.open_app)
        layout.addWidget(open_button)
        layout.addStretch(1)

    def choose_app(self):
        path, _ = QFileDialog.getOpenFileName(self, "Aplicación EPUB a Audiolibro", self.app_edit.text(),
                                              f"EPUB a Audiolibro ({APP_EXE});;Programas (*.exe)")
        if path:
            self.app_edit.setText(os.path.normpath(path))

    def choose_output(self):
        path = QFileDialog.getExistingDirectory(self, "Carpeta para los audiolibros",
                                                self.output_edit.text() or output_dir())
        if path:
            self.output_edit.setText(os.path.normpath(path))

    def open_app(self):
        prefs["app_path"] = self.app_edit.text().strip()
        open_app()

    def save_settings(self):
        prefs["app_path"] = self.app_edit.text().strip()
        prefs["output_dir"] = self.output_edit.text().strip()
