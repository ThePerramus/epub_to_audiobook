# PyInstaller recipe for the desktop app: one folder, no console, FFmpeg bundled.
# Build with packaging/build_exe.ps1 (or: pyinstaller packaging/epub_a_audiolibro.spec).
# FFmpeg comes from the ETA_FFMPEG environment variable, or from PATH. ffprobe is not needed.

import os
import shutil

from PyInstaller.utils.hooks import collect_data_files

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 (defined by PyInstaller)
APP_NAME = "EPUB a Audiolibro"

ffmpeg = os.environ.get("ETA_FFMPEG") or shutil.which("ffmpeg")
if not ffmpeg or not os.path.isfile(ffmpeg):
    raise SystemExit("FFmpeg not found: set ETA_FFMPEG to the full path of ffmpeg.exe")

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "main_gui.py")],
    pathex=[ROOT],
    # Found at runtime by audiobook_generator.utils.ffmpeg_tools (sys._MEIPASS/ffmpeg).
    binaries=[(ffmpeg, "ffmpeg")],
    datas=collect_data_files("sv_ttk")
    + [(os.path.join(ROOT, "audiobook_generator", "gui", "app.png"), os.path.join("audiobook_generator", "gui"))],
    hiddenimports=[
        # Imported lazily by the provider and parser factories.
        "audiobook_generator.tts_providers.edge_tts_provider",
        "audiobook_generator.book_parsers.epub_book_parser",
    ],
    excludes=[
        # Web UI, Piper (Docker) and test tooling are not part of the desktop app.
        "audiobook_generator.ui",
        "audiobook_generator.tts_providers.piper_tts_provider",
        "gradio", "gradio_client", "gradio_log", "fastapi", "uvicorn", "starlette",
        "docker", "wyoming", "numpy", "pandas", "matplotlib", "PIL", "IPython",
        "pytest", "_pytest", "setuptools", "pip",
    ],
    noarchive=False,
)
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
coll = COLLECT(exe, a.binaries, a.datas, name=APP_NAME, upx=False)  # noqa: F821
