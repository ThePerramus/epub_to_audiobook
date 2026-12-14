"""Minimal desktop GUI (Tkinter): one window, no server.

Open an EPUB, pick chapters and a voice, and convert to an M4B audiobook (or MP3 per chapter).
The conversion runs in a background thread through ConversionService.
"""

import base64
import logging
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import wave
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from audiobook_generator.core.conversion_service import BookInspection, ConversionService
from audiobook_generator.gui.jobs import (
    ConversionJob,
    JobRequest,
    TextSettings,
    build_config,
    check_writable,
    estimate_seconds,
    final_path,
    format_duration,
    preview_text,
    synthesize_preview,
    voice_label,
)
from audiobook_generator.gui.dropfiles import enable_file_drop
from audiobook_generator.gui.settings import GuiSettings, load_settings, save_settings
from audiobook_generator.tts_providers.edge_tts_provider import (
    get_edge_tts_supported_language,
    get_edge_tts_supported_voices,
)
from audiobook_generator.utils.ffmpeg_tools import decode_audio, ffmpeg_path, hide_subprocess_windows

try:
    import winsound
except ImportError:  # not Windows: no voice preview
    winsound = None

APP_TITLE = "EPUB a Audiolibro"
CHECKED, UNCHECKED = "☑", "☐"
COVER_HEIGHT = 150
MAX_LOG_LINES = 2000

CHAPTER_MODES = {"auto": "Automático", "toc": "Índice del libro", "spine": "Archivos del EPUB"}
FOOTNOTE_MODES = {"keep": "Dejarlas donde están", "inline": "Leerlas en su lugar", "remove": "Quitarlas"}
SAMPLE_PHRASES = {
    "es": "Hola, soy {name}. Así sonaría tu audiolibro con mi voz.",
    "en": "Hello, I'm {name}. This is how your audiobook would sound with my voice.",
    "pt": "Olá, eu sou {name}. É assim que o seu audiolivro soaria com a minha voz.",
}

logger = logging.getLogger(__name__)


def default_output_dir() -> str:
    return str(Path.home() / "Music" / "Audiolibros")


def cover_thumbnail_png(data: bytes, height: int = COVER_HEIGHT) -> Optional[bytes]:
    """Scale a cover image (any format) to a PNG thumbnail with FFmpeg (no Pillow needed)."""
    try:
        result = subprocess.run(
            [ffmpeg_path(), "-v", "error", "-i", "pipe:0", "-vf", f"scale=-2:{height}",
             "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1"],
            input=data, capture_output=True, check=True, timeout=30,
        )
        return result.stdout or None
    except (OSError, subprocess.SubprocessError):
        return None


class QueueLogHandler(logging.Handler):
    def __init__(self, target: "queue.Queue[str]"):
        super().__init__(logging.INFO)
        self.target = target
        self.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))

    def emit(self, record):
        try:
            self.target.put(self.format(record))
        except Exception:
            self.handleError(record)


class App:
    def __init__(self, root: tk.Tk, initial_book: Optional[str] = None):
        self.root = root
        self.settings: GuiSettings = load_settings()
        self.service = ConversionService()
        self.book: Optional[BookInspection] = None
        self.book_path: Optional[str] = None
        self.checked: set[int] = set()
        self.job: Optional[ConversionJob] = None
        self.closing = False
        self.cover_image = None
        self.tasks: "queue.Queue[tuple]" = queue.Queue()
        self.log_lines: "queue.Queue[str]" = queue.Queue()
        self.voices = sorted(get_edge_tts_supported_voices())
        self.progress_state = {}
        self.reading = False
        self.temp_dir = tempfile.mkdtemp(prefix="epub-to-audiobook-")
        self.preview_token = 0
        self.preview_busy = False

        handler = QueueLogHandler(self.log_lines)
        logging.getLogger().addHandler(handler)
        logging.getLogger().setLevel(logging.INFO)

        root.title(APP_TITLE)
        try:
            self.icon = tk.PhotoImage(file=str(Path(__file__).with_name("app.png")))
            root.iconphoto(True, self.icon)
        except tk.TclError:
            pass
        root.minsize(760, 640)
        if self.settings.geometry:
            root.geometry(self.settings.geometry)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build()
        self._apply_settings()
        self._set_busy(False)
        enable_file_drop(root, self.on_drop)
        root.after(100, self._poll)
        if initial_book:
            root.after(200, self.load_book, initial_book)

    # ---------------------------------------------------------------- layout
    def _build(self):
        style = ttk.Style()
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 15))
        style.configure("Muted.TLabel", foreground="gray")

        main = ttk.Frame(self.root, padding=16)
        main.pack(fill="both", expand=True)
        main.columnconfigure(1, weight=1)

        # Book file
        ttk.Label(main, text="Libro").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.book_var = tk.StringVar()
        ttk.Entry(main, textvariable=self.book_var, state="readonly").grid(row=0, column=1, sticky="ew")
        self.open_button = ttk.Button(main, text="Abrir…", command=self.choose_book)
        self.open_button.grid(row=0, column=2, padx=(8, 0))

        # Book summary
        info = ttk.Frame(main)
        info.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(14, 8))
        self.cover_label = ttk.Label(info)
        self.cover_label.grid(row=0, column=0, rowspan=3, sticky="nw", padx=(0, 14))
        self.title_var = tk.StringVar(value="Abrí un EPUB para empezar.")
        self.author_var = tk.StringVar()
        self.summary_var = tk.StringVar()
        ttk.Label(info, textvariable=self.title_var, style="Title.TLabel", wraplength=560).grid(
            row=0, column=1, sticky="nw")
        ttk.Label(info, textvariable=self.author_var).grid(row=1, column=1, sticky="nw")
        ttk.Label(info, textvariable=self.summary_var, style="Muted.TLabel").grid(row=2, column=1, sticky="nw")

        # Chapters
        chapters = ttk.Frame(main)
        chapters.grid(row=2, column=0, columnspan=3, sticky="nsew")
        main.rowconfigure(2, weight=1)
        chapters.columnconfigure(0, weight=1)
        chapters.rowconfigure(1, weight=1)
        header = ttk.Frame(chapters)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 4))
        ttk.Label(header, text="Capítulos").pack(side="left")
        self.none_button = ttk.Button(header, text="Ninguno", command=lambda: self.set_all(False))
        self.none_button.pack(side="right")
        self.all_button = ttk.Button(header, text="Todos", command=lambda: self.set_all(True))
        self.all_button.pack(side="right", padx=(0, 6))
        self.tree = ttk.Treeview(chapters, columns=("sel", "title", "duration"), show="headings",
                                 selectmode="browse", height=10)
        self.tree.heading("sel", text="")
        self.tree.heading("title", text="Título")
        self.tree.heading("duration", text="Duración aprox.")
        self.tree.column("sel", width=36, stretch=False, anchor="center")
        self.tree.column("title", width=460)
        self.tree.column("duration", width=120, stretch=False, anchor="e")
        self.tree.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(chapters, orient="vertical", command=self.tree.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<Button-1>", self.on_tree_click)
        self.tree.bind("<space>", self.on_tree_space)

        # Voice
        voice = ttk.Frame(main)
        voice.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(14, 0))
        ttk.Label(voice, text="Voz").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.language_var = tk.StringVar()
        self.language_box = ttk.Combobox(voice, textvariable=self.language_var, state="readonly", width=8,
                                         values=sorted(get_edge_tts_supported_language()))
        self.language_box.grid(row=0, column=1)
        self.language_box.bind("<<ComboboxSelected>>", lambda _: self.on_language_change())
        self.voice_var = tk.StringVar()
        self.voice_box = ttk.Combobox(voice, textvariable=self.voice_var, state="readonly", width=22)
        self.voice_box.grid(row=0, column=2, padx=(8, 20))
        ttk.Label(voice, text="Velocidad").grid(row=0, column=3, padx=(0, 8))
        self.rate_var = tk.IntVar(value=0)
        self.rate_scale = ttk.Scale(voice, from_=-50, to=100, orient="horizontal", length=160,
                                    command=self.on_rate_change)
        self.rate_scale.grid(row=0, column=4)
        self.rate_label = ttk.Label(voice, width=6, anchor="e")
        self.rate_label.grid(row=0, column=5, padx=(6, 0))
        self.preview_button = ttk.Button(voice, text="▶ Escuchar", width=11, command=self.toggle_preview)
        if winsound is not None:
            self.preview_button.grid(row=0, column=6, padx=(16, 0))

        # Output
        output = ttk.Frame(main)
        output.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(12, 0))
        output.columnconfigure(1, weight=1)
        ttk.Label(output, text="Guardar en").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.output_var = tk.StringVar()
        self.output_entry = ttk.Entry(output, textvariable=self.output_var)
        self.output_entry.grid(row=0, column=1, sticky="ew")
        self.output_button = ttk.Button(output, text="Elegir…", command=self.choose_output)
        self.output_button.grid(row=0, column=2, padx=(8, 0))
        formats = ttk.Frame(output)
        formats.grid(row=1, column=1, sticky="w", pady=(6, 0))
        self.m4b_var = tk.BooleanVar(value=True)
        self.m4b_radio = ttk.Radiobutton(formats, text="M4B (un archivo con capítulos)",
                                         variable=self.m4b_var, value=True)
        self.m4b_radio.pack(side="left")
        self.mp3_radio = ttk.Radiobutton(formats, text="MP3 por capítulo", variable=self.m4b_var, value=False)
        self.mp3_radio.pack(side="left", padx=(16, 0))

        self._build_advanced(main)

        # Progress and actions
        progress = ttk.Frame(main)
        progress.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(18, 0))
        progress.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(progress, mode="determinate")
        self.progress.grid(row=0, column=0, columnspan=4, sticky="ew")
        self.status_var = tk.StringVar()
        ttk.Label(progress, textvariable=self.status_var, style="Muted.TLabel").grid(
            row=1, column=0, sticky="w", pady=(6, 0))
        toggles = ttk.Frame(progress)
        toggles.grid(row=2, column=0, sticky="w", pady=(10, 0))
        self.advanced_button = ttk.Button(toggles, text="Opciones avanzadas ▸", command=self.toggle_advanced)
        self.advanced_button.pack(side="left")
        self.details_button = ttk.Button(toggles, text="Detalles ▸", command=self.toggle_details)
        self.details_button.pack(side="left", padx=(8, 0))
        self.open_result_button = ttk.Button(progress, text="Abrir carpeta", command=self.open_result)
        self.cancel_button = ttk.Button(progress, text="Cancelar", command=self.cancel)
        self.cancel_button.grid(row=2, column=2, sticky="e", pady=(10, 0), padx=(0, 8))
        self.convert_button = ttk.Button(progress, text="Convertir", style="Accent.TButton",
                                         command=self.start)
        self.convert_button.grid(row=2, column=3, sticky="e", pady=(10, 0))
        self.result_path: Optional[Path] = None

        self.details = ttk.Frame(main)
        self.details.columnconfigure(0, weight=1)
        self.log_text = tk.Text(self.details, height=9, wrap="none", state="disabled",
                                font=("Consolas", 9), relief="flat")
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(self.details, orient="vertical", command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.details_row = 7

    def _build_advanced(self, main):
        frame = self.advanced = ttk.Frame(main, padding=(0, 14, 0, 0))
        frame.columnconfigure(5, weight=1)  # spare width goes to the end, values stay by their sliders

        def scale(row, column, text, low, high, unit):
            ttk.Label(frame, text=text).grid(row=row, column=column, sticky="w", padx=(0, 12), pady=3)
            variable = tk.IntVar(value=0)
            label = ttk.Label(frame, width=7, anchor="e")

            def changed(value):
                step = int(round(float(value) / 5) * 5)
                variable.set(step)
                label.configure(text=f"{step:+d} {unit}")

            widget = ttk.Scale(frame, from_=low, to=high, orient="horizontal", length=150, command=changed)
            widget.grid(row=row, column=column + 1, sticky="w")
            label.grid(row=row, column=column + 2, sticky="w", padx=(6, 24))
            return variable, widget, changed

        self.pitch_var, self.pitch_scale, self._pitch_changed = scale(0, 0, "Tono", -50, 50, "Hz")
        self.volume_var, self.volume_scale, self._volume_changed = scale(0, 3, "Volumen", -50, 50, "%")

        ttk.Label(frame, text="Pausa entre párrafos").grid(row=1, column=0, sticky="w", padx=(0, 12), pady=3)
        pause = ttk.Frame(frame)
        pause.grid(row=1, column=1, columnspan=2, sticky="w")
        self.break_var = tk.IntVar(value=1250)
        self.break_spin = ttk.Spinbox(pause, from_=0, to=5000, increment=250, width=6, textvariable=self.break_var)
        self.break_spin.pack(side="left")
        ttk.Label(pause, text="ms").pack(side="left", padx=(6, 0))

        ttk.Label(frame, text="Capítulos simultáneos").grid(row=1, column=3, sticky="w", padx=(0, 12))
        self.workers_var = tk.IntVar(value=1)
        self.workers_spin = ttk.Spinbox(frame, from_=1, to=4, width=4, textvariable=self.workers_var,
                                        state="readonly")
        self.workers_spin.grid(row=1, column=4, sticky="w")

        ttk.Label(frame, text="Capítulos según").grid(row=2, column=0, sticky="w", padx=(0, 12), pady=3)
        self.chapter_mode_box = ttk.Combobox(frame, state="readonly", width=18, values=list(CHAPTER_MODES.values()))
        self.chapter_mode_box.grid(row=2, column=1, columnspan=2, sticky="w")
        self.chapter_mode_box.bind("<<ComboboxSelected>>", lambda _: self.on_chapter_mode_change())
        ttk.Label(frame, text="Notas al pie").grid(row=2, column=3, sticky="w", padx=(0, 12))
        self.footnote_box = ttk.Combobox(frame, state="readonly", width=20, values=list(FOOTNOTE_MODES.values()))
        self.footnote_box.grid(row=2, column=4, sticky="w")

        checks = ttk.Frame(frame)
        checks.grid(row=3, column=0, columnspan=6, sticky="w", pady=(4, 2))
        self.endnotes_var = tk.BooleanVar()
        self.references_var = tk.BooleanVar()
        self.urls_var = tk.BooleanVar()
        self.check_buttons = []
        for text, variable in (("Quitar números de nota", self.endnotes_var),
                               ("Quitar referencias [1]", self.references_var),
                               ("Quitar direcciones web", self.urls_var)):
            button = ttk.Checkbutton(checks, text=text, variable=variable)
            button.pack(side="left", padx=(0, 18))
            self.check_buttons.append(button)

        ttk.Label(frame, text="Reemplazos").grid(row=4, column=0, sticky="w", padx=(0, 12), pady=3)
        replace = ttk.Frame(frame)
        replace.grid(row=4, column=1, columnspan=5, sticky="ew")
        replace.columnconfigure(0, weight=1)
        self.replace_var = tk.StringVar()
        self.replace_entry = ttk.Entry(replace, textvariable=self.replace_var)
        self.replace_entry.grid(row=0, column=0, sticky="ew")
        self.replace_button = ttk.Button(replace, text="Elegir…", command=self.choose_replacements)
        self.replace_button.grid(row=0, column=1, padx=(8, 0))
        self.replace_clear = ttk.Button(replace, text="✕", width=3, command=lambda: self.replace_var.set(""))
        self.replace_clear.grid(row=0, column=2, padx=(6, 0))
        ttk.Label(frame, text="Archivo de texto con una regla por línea: buscar==reemplazar (expresiones "
                  "regulares). Sirve para corregir pronunciaciones.", style="Muted.TLabel").grid(
            row=5, column=1, columnspan=5, sticky="w")

    def _apply_settings(self):
        voice = self.settings.voice
        language = voice.language if voice.language in self.language_box["values"] else "es-AR"
        self.language_var.set(language)
        self.on_language_change(preferred=voice.voice)
        self.rate_scale.set(voice.rate)
        self.on_rate_change(voice.rate)
        self.output_var.set(self.settings.output_dir or default_output_dir())
        self.m4b_var.set(self.settings.output_m4b)
        for scale, changed, value in ((self.pitch_scale, self._pitch_changed, voice.pitch),
                                      (self.volume_scale, self._volume_changed, voice.volume)):
            scale.set(value)
            changed(value)
        self.break_var.set(min(5000, max(0, voice.break_ms)))
        self.workers_var.set(min(4, max(1, self.settings.worker_count)))
        self.chapter_mode_box.set(CHAPTER_MODES.get(self.settings.chapter_mode, CHAPTER_MODES["auto"]))
        text = self.settings.text
        self.footnote_box.set(FOOTNOTE_MODES.get(text.footnote_mode, FOOTNOTE_MODES["keep"]))
        self.endnotes_var.set(text.remove_endnotes)
        self.references_var.set(text.remove_reference_numbers)
        self.urls_var.set(text.remove_urls)
        self.replace_var.set(text.search_and_replace_file)
        if self.settings.show_advanced:
            self.toggle_advanced()

    def _collect_settings(self):
        voice = self.settings.voice
        voice.language = self.language_var.get()
        voice.voice = self.selected_voice() or voice.voice
        voice.rate = self.rate_var.get()
        voice.pitch = self.pitch_var.get()
        voice.volume = self.volume_var.get()
        voice.break_ms = self._int_from(self.break_var, voice.break_ms, 0, 5000)
        self.settings.worker_count = self._int_from(self.workers_var, 1, 1, 4)
        self.settings.chapter_mode = _key_for(CHAPTER_MODES, self.chapter_mode_box.get(), "auto")
        self.settings.text = TextSettings(
            footnote_mode=_key_for(FOOTNOTE_MODES, self.footnote_box.get(), "keep"),
            remove_endnotes=bool(self.endnotes_var.get()),
            remove_reference_numbers=bool(self.references_var.get()),
            remove_urls=bool(self.urls_var.get()),
            search_and_replace_file=self.replace_var.get().strip(),
        )
        self.settings.show_advanced = bool(self.advanced.winfo_ismapped())
        self.settings.output_dir = self.output_var.get().strip()
        self.settings.output_m4b = bool(self.m4b_var.get())
        self.settings.geometry = self.root.geometry()

    @staticmethod
    def _int_from(variable, default: int, low: int, high: int) -> int:
        try:
            value = int(variable.get())
        except (tk.TclError, ValueError):
            value = default
        value = min(high, max(low, value))
        variable.set(value)
        return value

    def toggle_advanced(self):
        if self.advanced.winfo_ismapped():
            self.advanced.grid_remove()
            self.advanced_button.configure(text="Opciones avanzadas ▸")
        else:
            self.advanced.grid(row=5, column=0, columnspan=3, sticky="ew")
            self.advanced_button.configure(text="Opciones avanzadas ▾")

    def on_chapter_mode_change(self):
        mode = _key_for(CHAPTER_MODES, self.chapter_mode_box.get(), "auto")
        if mode != self.settings.chapter_mode and self.book_path:
            self.load_book(self.book_path)  # the chapter list depends on it
        else:
            self.settings.chapter_mode = mode

    def choose_replacements(self):
        current = self.replace_var.get().strip()
        path = filedialog.askopenfilename(
            title="Archivo de reemplazos", filetypes=[("Texto", "*.txt"), ("Todos los archivos", "*.*")],
            initialdir=str(Path(current).parent) if current else None)
        if path:
            self.replace_var.set(os.path.normpath(path))

    # ---------------------------------------------------------------- voice
    def voices_for(self, language: str) -> list[str]:
        return [name for name in self.voices if name.startswith(language + "-")]

    def on_language_change(self, preferred: Optional[str] = None):
        names = self.voices_for(self.language_var.get())
        labels = [voice_label(name) for name in names]
        self._voice_names = dict(zip(labels, names))
        self.voice_box["values"] = labels
        current = preferred if preferred in names else (names[0] if names else None)
        self.voice_var.set(voice_label(current) if current else "")

    def selected_voice(self) -> Optional[str]:
        return getattr(self, "_voice_names", {}).get(self.voice_var.get())

    def on_rate_change(self, value):
        rate = int(round(float(value) / 5) * 5)
        self.rate_var.set(rate)
        self.rate_label.configure(text=f"{rate:+d} %")
        self._refresh_durations()

    def _sample_text(self) -> str:
        if self.book:
            focus = self.tree.focus()
            chapters = sorted(self.book.chapters, key=lambda chapter: (str(chapter.idx) != focus,
                                                                       chapter.idx not in self.checked))
            for chapter in chapters:
                sample = preview_text(chapter.text_preview)
                if len(sample) >= 40:
                    return sample
        name = self.voice_var.get().split(" (")[0]
        phrase = SAMPLE_PHRASES.get(self.language_var.get().split("-")[0], SAMPLE_PHRASES["en"])
        return phrase.format(name=name)

    def toggle_preview(self):
        if self.preview_busy:
            return
        self.preview_token += 1
        if self.preview_button.cget("text").startswith("■"):
            self.stop_preview()
            return
        voice_name = self.selected_voice()
        if not voice_name:
            return
        self._collect_settings()
        settings = self.settings.voice
        text = self._sample_text()
        token = self.preview_token
        mp3 = os.path.join(self.temp_dir, f"muestra-{token}.mp3")
        wav = os.path.join(self.temp_dir, f"muestra-{token}.wav")
        self.preview_busy = True
        self.preview_button.configure(text="… Generando")
        self.preview_button.state(["disabled"])

        def make():
            try:
                synthesize_preview(text, settings, mp3)
                audio = decode_audio(Path(mp3).read_bytes(), "mp3")
                with wave.open(wav, "wb") as output:
                    output.setnchannels(audio.channels)
                    output.setsampwidth(audio.sample_width)
                    output.setframerate(audio.frame_rate)
                    output.writeframes(audio.raw_data)
                self.tasks.put(("preview", token, wav, len(audio)))
            except Exception as error:
                logger.warning("Voice preview failed: %s", error)
                self.tasks.put(("preview_error", token, error))

        threading.Thread(target=make, daemon=True, name="voice-preview").start()

    def play_preview(self, token: int, wav: str, duration_ms: int):
        self.preview_busy = False
        self.preview_button.state(["!disabled"])
        if token != self.preview_token or self.closing:
            self.preview_button.configure(text="▶ Escuchar")
            return
        winsound.PlaySound(wav, winsound.SND_FILENAME | winsound.SND_ASYNC)
        self.preview_button.configure(text="■ Detener")
        self.root.after(duration_ms + 300, self._preview_ended, token)

    def _preview_ended(self, token: int):
        if token == self.preview_token:
            self.preview_button.configure(text="▶ Escuchar")

    def stop_preview(self):
        if winsound is not None:
            winsound.PlaySound(None, 0)
        self.preview_button.configure(text="▶ Escuchar")

    # ---------------------------------------------------------------- book
    def choose_book(self):
        path = filedialog.askopenfilename(
            title="Elegí un libro", filetypes=[("Libros EPUB", "*.epub")],
            initialdir=self.settings.last_open_dir or None)
        if path:
            self.settings.last_open_dir = str(Path(path).parent)
            self.load_book(path)

    def on_drop(self, paths: list[str]):
        books = [path for path in paths if path.lower().endswith(".epub")]
        if not books:
            self.status_var.set("Solo se pueden abrir libros EPUB.")
            return
        if self.job is not None or self.reading:
            return
        self.settings.last_open_dir = str(Path(books[0]).parent)
        self.load_book(books[0])

    def load_book(self, path: str):
        self._collect_settings()
        self.reading = True
        self.book_var.set(path)
        self.status_var.set("Leyendo el libro…")
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self._set_busy(True, reading=True)
        voice = self.settings.voice
        config = build_config(path, voice=voice, chapter_mode=self.settings.chapter_mode, text=self.settings.text)

        def read():
            try:
                inspection = self.service.inspect_book(config)
                thumbnail = cover_thumbnail_png(inspection.cover.data) if inspection.cover else None
                self.tasks.put(("book", path, inspection, thumbnail))
            except Exception as error:
                logger.exception("Could not read %s", path)
                self.tasks.put(("book_error", path, error))

        threading.Thread(target=read, daemon=True, name="read-book").start()

    def show_book(self, path: str, inspection: BookInspection, thumbnail: Optional[bytes]):
        self.book, self.book_path = inspection, path
        self.title_var.set(inspection.book_title)
        details = [inspection.book_author]
        if inspection.book_year:
            details.append(inspection.book_year)
        self.author_var.set(" · ".join(details))
        if thumbnail:
            self.cover_image = tk.PhotoImage(data=base64.b64encode(thumbnail))
            self.cover_label.configure(image=self.cover_image)
        else:
            self.cover_image = None
            self.cover_label.configure(image="")
        self.tree.delete(*self.tree.get_children())
        self.checked = {chapter.idx for chapter in inspection.chapters}
        self.tree.yview_moveto(0)
        for chapter in inspection.chapters:
            self.tree.insert("", "end", iid=str(chapter.idx),
                             values=(CHECKED, chapter.title or f"Capítulo {chapter.idx}", ""))
        self._refresh_durations()
        self.status_var.set("")

    def _chars(self, idx: int) -> int:
        return self._chapter_chars.get(idx, 0)

    def _refresh_durations(self):
        if not self.book:
            self.summary_var.set("")
            return
        rate = self.rate_var.get()
        self._chapter_chars = {chapter.idx: chapter.char_count for chapter in self.book.chapters}
        for chapter in self.book.chapters:
            self.tree.set(str(chapter.idx), "duration",
                          format_duration(estimate_seconds(chapter.char_count, rate)))
        selected = sum(self._chars(idx) for idx in self.checked)
        total = len(self.book.chapters)
        count = f"{total} capítulos" if len(self.checked) == total else f"{len(self.checked)} de {total} capítulos"
        self.summary_var.set(f"{count} · ~{format_duration(estimate_seconds(selected, rate))} de audio")

    def on_tree_click(self, event):
        if self.job is not None:
            return "break"
        row = self.tree.identify_row(event.y)
        if not row:
            return None
        self.toggle(int(row))
        return None

    def on_tree_space(self, _event):
        if self.job is None and self.tree.focus():
            self.toggle(int(self.tree.focus()))
        return "break"

    def toggle(self, idx: int):
        if idx in self.checked:
            self.checked.discard(idx)
        else:
            self.checked.add(idx)
        self.tree.set(str(idx), "sel", CHECKED if idx in self.checked else UNCHECKED)
        self._refresh_durations()

    def set_all(self, value: bool):
        if not self.book:
            return
        self.checked = {chapter.idx for chapter in self.book.chapters} if value else set()
        for chapter in self.book.chapters:
            self.tree.set(str(chapter.idx), "sel", CHECKED if value else UNCHECKED)
        self._refresh_durations()

    # ---------------------------------------------------------------- output
    def choose_output(self):
        path = filedialog.askdirectory(title="Carpeta para los audiolibros",
                                       initialdir=self.output_var.get() or None)
        if path:
            self.output_var.set(os.path.normpath(path))

    def open_result(self):
        if not self.result_path:
            return
        if self.result_path.is_file():
            subprocess.Popen(["explorer", "/select,", str(self.result_path)])
        else:
            os.startfile(str(self.result_path))

    # ---------------------------------------------------------------- conversion
    def start(self):
        if not self.book or not self.book_path:
            messagebox.showinfo(APP_TITLE, "Primero abrí un libro.")
            return
        if not self.checked:
            messagebox.showinfo(APP_TITLE, "Marcá al menos un capítulo.")
            return
        voice_name = self.selected_voice()
        if not voice_name:
            messagebox.showinfo(APP_TITLE, "Elegí una voz.")
            return
        output_dir = self.output_var.get().strip()
        if not output_dir:
            messagebox.showinfo(APP_TITLE, "Elegí dónde guardar el audiolibro.")
            return
        self._collect_settings()
        save_settings(self.settings)
        replacements = self.settings.text.search_and_replace_file
        if replacements and not Path(replacements).is_file():
            messagebox.showerror(APP_TITLE, f"No se encuentra el archivo de reemplazos:\n{replacements}")
            return

        all_selected = len(self.checked) == len(self.book.chapters)
        request = JobRequest(
            epub_path=self.book_path,
            output_dir=output_dir,
            voice=replace(self.settings.voice),
            text=replace(self.settings.text),
            output_m4b=self.settings.output_m4b,
            chapter_indices=None if all_selected else sorted(self.checked),
            chapter_mode=self.settings.chapter_mode,
            worker_count=self.settings.worker_count,
        )
        target = final_path(request, self.book.book_title, self.book.book_author)
        if target.exists():
            question = (f"Ya existe «{target.name}». ¿Reemplazarlo?" if request.output_m4b else
                        f"Ya existe la carpeta «{target.name}». Los archivos de los capítulos se van a "
                        "reemplazar. ¿Continuar?")
            if not messagebox.askyesno(APP_TITLE, question):
                return
        try:
            check_writable(Path(output_dir))
        except OSError as error:
            logger.warning("Cannot write to %s: %s", output_dir, error)
            messagebox.showerror(APP_TITLE, folder_error_message(output_dir, error))
            return

        selected = sorted(self.checked)
        self.progress_state = {
            "total": sum(self._chars(idx) for idx in selected),
            "done": 0, "synth_chars": 0, "started_at": None, "skipped_time": 0.0,
            "count": len(selected), "finished": 0, "running": {},
        }
        self.progress.stop()
        self.progress.configure(mode="determinate", maximum=max(1, self.progress_state["total"]), value=0)
        self.result_path = None
        self.open_result_button.grid_remove()
        self.status_var.set("Empezando…")
        self.job = ConversionJob(request, self.book.book_title, self.book.book_author)
        self._set_busy(True)
        self.job.start()

    def cancel(self):
        if self.job is not None:
            self.job.cancel()
            self.cancel_button.state(["disabled"])
            self.status_var.set("Cancelando… (termina el fragmento en curso)")

    def handle_event(self, event):
        state = self.progress_state
        now = time.monotonic()
        if event.event_type == "chapter_started":
            if state["started_at"] is None:
                state["started_at"] = now
            state["running"][event.chapter_idx] = (event.chapter_title, now)
        elif event.event_type in ("chapter_completed", "chapter_skipped", "chapter_failed"):
            chars = self._chars(event.chapter_idx)
            _, began = state["running"].pop(event.chapter_idx, (None, now))
            state["done"] += chars
            state["finished"] += 1
            if event.event_type == "chapter_completed":
                state["synth_chars"] += chars
            elif event.event_type == "chapter_skipped":
                state["skipped_time"] += now - began  # reused chapters say nothing about speed
            else:
                logger.error("Chapter %s failed: %s", event.chapter_idx, event.error)
            self.progress.configure(value=state["done"])
        else:
            return
        self._show_progress()

    def _show_progress(self):
        state = self.progress_state
        if state["finished"] >= state["count"]:
            if self.job and self.job.request.output_m4b:
                self.status_var.set("Armando el M4B…")
            return
        running = sorted(state["running"].items())
        if len(running) == 1:
            current = f"Capítulo {state['finished'] + 1} de {state['count']}: {running[0][1][0]}"
        else:
            current = f"{state['finished']} de {state['count']} capítulos listos, {len(running)} en curso"
        self.status_var.set(current + self._eta_text())

    def _eta_text(self) -> str:
        """Time left from the pace so far (wall clock, so parallel chapters are accounted for)."""
        state = self.progress_state
        if state["synth_chars"] <= 0 or state["started_at"] is None:
            return ""
        elapsed = time.monotonic() - state["started_at"] - state["skipped_time"]
        if elapsed <= 0:
            return ""
        remaining = (state["total"] - state["done"]) / (state["synth_chars"] / elapsed)
        return f"  ·  faltan ~{format_duration(remaining)}"

    def finish(self, result=None, delivered: Optional[Path] = None, error: Optional[Exception] = None):
        self.job = None
        self._set_busy(False)
        if self.closing:
            self.shutdown()
            return
        if error is not None:
            self.status_var.set("La conversión falló.")
            messagebox.showerror(APP_TITLE, f"La conversión falló:\n{error}")
            return
        if result.cancelled:
            self.status_var.set("Cancelado. Si volvés a convertir con la misma voz, "
                                "se reaprovechan los capítulos ya generados.")
            return
        if delivered is not None:
            self.progress.configure(value=self.progress["maximum"])
            self.result_path = delivered
            self.status_var.set(f"Listo: {delivered}")
            self.open_result_button.grid(row=2, column=1, sticky="e", pady=(10, 0), padx=(0, 8))
            return
        failed = ", ".join(str(idx) for idx, _ in result.failed_chapters) or "?"
        self.status_var.set("Algunos capítulos fallaron.")
        messagebox.showerror(
            APP_TITLE,
            f"No se pudieron convertir los capítulos {failed}.\n\n"
            "Revisá la conexión y volvé a convertir: los capítulos que ya están listos se reaprovechan.")

    def _set_busy(self, busy: bool, reading: bool = False):
        if not busy:
            self.reading = False
        widgets = (self.open_button, self.output_entry, self.output_button, self.m4b_radio, self.mp3_radio,
                   self.all_button, self.none_button, self.rate_scale, self.pitch_scale, self.volume_scale,
                   self.break_spin, self.replace_entry, self.replace_button, self.replace_clear,
                   *self.check_buttons)
        for widget in widgets:
            widget.state(["disabled"] if busy else ["!disabled"])
        self.workers_spin.state(["disabled"] if busy else ["!disabled", "readonly"])
        for box in (self.language_box, self.voice_box, self.chapter_mode_box, self.footnote_box):
            box.state(["disabled"] if busy else ["!disabled", "readonly"])
        can_convert = not busy and self.book is not None
        self.convert_button.state(["!disabled"] if can_convert else ["disabled"])
        self.cancel_button.state(["!disabled"] if busy and not reading else ["disabled"])
        if not busy:
            self.progress.stop()
            if str(self.progress["mode"]) == "indeterminate":
                self.progress.configure(mode="determinate", value=0)

    # ---------------------------------------------------------------- details / loop
    def toggle_details(self):
        if self.details.winfo_ismapped():
            self.details.grid_remove()
            self.details_button.configure(text="Detalles ▸")
        else:
            self.details.grid(row=self.details_row, column=0, columnspan=3, sticky="nsew", pady=(10, 0))
            self.details_button.configure(text="Detalles ▾")

    def _append_log(self, lines: list[str]):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", "\n".join(lines) + "\n")
        extra = int(self.log_text.index("end-1c").split(".")[0]) - MAX_LOG_LINES
        if extra > 0:
            self.log_text.delete("1.0", f"{extra + 1}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _poll(self):
        lines = []
        while not self.log_lines.empty():
            lines.append(self.log_lines.get_nowait())
        if lines:
            self._append_log(lines)
        while not self.tasks.empty():
            task = self.tasks.get_nowait()
            if task[0] == "book":
                self.show_book(*task[1:])
                self._set_busy(False)
            elif task[0] == "book_error":
                self.book_var.set(self.book_path or "")
                self._set_busy(False)
                self.status_var.set("")
                messagebox.showerror(APP_TITLE, f"No se pudo leer el libro:\n{task[2]}")
            elif task[0] == "preview":
                self.play_preview(*task[1:])
            elif task[0] == "preview_error":
                self.preview_busy = False
                self.preview_button.state(["!disabled"])
                self.preview_button.configure(text="▶ Escuchar")
                if task[1] == self.preview_token and not self.closing:
                    messagebox.showerror(APP_TITLE, f"No se pudo generar la muestra de la voz:\n{task[2]}")
        job = self.job
        if job is not None:
            while not job.messages.empty():
                kind, payload = job.messages.get_nowait()
                if kind == "event":
                    self.handle_event(payload)
                elif kind == "done":
                    self.finish(*payload)
                    break
                elif kind == "error":
                    self.finish(error=payload)
                    break
        if not (self.closing and self.job is None):
            self.root.after(100, self._poll)

    def on_close(self):
        self._collect_settings()
        save_settings(self.settings)
        if self.job is not None:
            if not messagebox.askyesno(APP_TITLE, "Hay una conversión en curso. ¿Cancelarla y salir?"):
                return
            self.closing = True
            self.cancel()
            return  # finish() closes the window once the job stops
        self.shutdown()

    def shutdown(self):
        self.closing = True
        self.stop_preview()
        shutil.rmtree(self.temp_dir, ignore_errors=True)
        self.root.destroy()


def folder_error_message(folder: str, error: OSError) -> str:
    message = f"No se puede guardar en «{folder}»:\n{error.strerror or error}"
    if os.name == "nt":
        program = sys.executable if getattr(sys, "frozen", False) else "este programa"
        message += (
            "\n\nSi la carpeta está dentro de Documentos, Música, Imágenes, Videos o Escritorio, "
            "probablemente la esté bloqueando el «Acceso controlado a carpetas» de Windows "
            "(protección contra ransomware). Podés elegir otra carpeta, o permitir la aplicación en "
            "Seguridad de Windows → Protección antivirus y contra amenazas → Protección contra "
            "ransomware → Permitir una aplicación a través del acceso controlado a carpetas:\n"
            f"{program}")
    return message


def _key_for(options: dict, label: str, default: str) -> str:
    return next((key for key, text in options.items() if text == label), default)


def _windows_prefers_dark() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    except OSError:
        return False


def main(argv: Optional[list[str]] = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    initial_book = next((arg for arg in argv if arg.lower().endswith(".epub") and os.path.isfile(arg)), None)
    hide_subprocess_windows()
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
            # Own taskbar entry and icon, also when run as pythonw.exe.
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ThePerramus.EpubToAudiobook")
        except (AttributeError, OSError):
            pass
    root = tk.Tk()
    try:
        import sv_ttk
        sv_ttk.set_theme("dark" if _windows_prefers_dark() else "light")
    except ImportError:
        pass
    App(root, initial_book)
    root.mainloop()


if __name__ == "__main__":
    sys.exit(main())
