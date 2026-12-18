# PyInstaller recipe for the desktop app: one folder, FFmpeg bundled. Two programs share it:
#   "EPUB a Audiolibro.exe"        the window (no console)
#   "epub-to-audiobook-batch.exe"  converts one book without a window (used by the Calibre plugin)
# Build with packaging/build_exe.ps1 (or: pyinstaller packaging/epub_a_audiolibro.spec).
# FFmpeg comes from the ETA_FFMPEG environment variable, or from PATH; ffprobe must sit next to it.

import os
import shutil

from PyInstaller.utils.hooks import collect_data_files

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 (defined by PyInstaller)
APP_NAME = "EPUB a Audiolibro"

ffmpeg = os.environ.get("ETA_FFMPEG") or shutil.which("ffmpeg")
if not ffmpeg or not os.path.isfile(ffmpeg):
    raise SystemExit("FFmpeg not found: set ETA_FFMPEG to the full path of ffmpeg.exe")
ffprobe = os.path.join(os.path.dirname(ffmpeg), "ffprobe" + os.path.splitext(ffmpeg)[1])
if not os.path.isfile(ffprobe):
    raise SystemExit(f"ffprobe not found next to {ffmpeg}: the conversion checks audio with it")

common = dict(
    pathex=[ROOT],
    # Put on the PATH at startup by audiobook_generator.utils.ffmpeg_tools (sys._MEIPASS/ffmpeg).
    binaries=[(ffmpeg, "ffmpeg"), (ffprobe, "ffmpeg")],
    datas=collect_data_files("sv_ttk")
    + [(os.path.join(ROOT, "audiobook_generator", "gui", "app.png"), os.path.join("audiobook_generator", "gui"))],
    hiddenimports=[
        # Imported lazily by the provider and parser factories.
        "audiobook_generator.tts_providers.edge_tts_provider",
        "audiobook_generator.book_parsers.epub_book_parser",
        "audiobook_generator.book_parsers.toc_epub_parser",
    ],
    excludes=[
        # Web UI and its server, Piper (Docker) and test tooling are not part of the desktop app.
        "audiobook_generator.ui", "audiobook_generator.server",
        "audiobook_generator.tts_providers.piper_tts_provider",
        "gradio", "gradio_client", "gradio_log", "fastapi", "uvicorn", "starlette",
        "docker", "wyoming", "numpy", "pandas", "matplotlib", "PIL", "IPython",
        "pytest", "_pytest", "setuptools", "pip",
    ],
    noarchive=False,
)
a = Analysis([os.path.join(ROOT, "main_gui.py")], **common)  # noqa: F821
b = Analysis([os.path.join(ROOT, "main_batch.py")], **common)  # noqa: F821

pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    icon=os.path.join(SPECPATH, "app.ico"),  # noqa: F821
    console=False,
    upx=False,
)
batch_exe = EXE(  # noqa: F821
    PYZ(b.pure),  # noqa: F821
    b.scripts,
    [],
    exclude_binaries=True,
    name="epub-to-audiobook-batch",
    icon=os.path.join(SPECPATH, "app.ico"),  # noqa: F821
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, batch_exe, b.binaries, b.datas, name=APP_NAME, upx=False)  # noqa: F821
