"""Remember the GUI's choices between sessions (a small JSON file in the user's app data)."""

import json
import os
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Optional

from audiobook_generator.gui.jobs import GeminiSettings, TextSettings, VoiceSettings


def settings_path() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    return Path(base) / "epub-to-audiobook" / "gui.json"


def gemini_cache_dir() -> Path:
    """Gemini voice samples already paid for with quota (see jobs.synthesize_gemini_preview)."""
    return settings_path().parent / "muestras-gemini"


def default_output_dir() -> str:
    return str(Path.home() / "Music" / "Audiolibros")


@dataclass
class GuiSettings:
    voice: VoiceSettings = field(default_factory=VoiceSettings)
    text: TextSettings = field(default_factory=TextSettings)
    gemini: GeminiSettings = field(default_factory=GeminiSettings)
    output_dir: str = ""
    output_m4b: bool = True
    chapter_mode: str = "auto"
    last_open_dir: str = ""
    geometry: str = ""
    worker_count: int = 1
    show_advanced: bool = False


def _same_type(value, default) -> bool:
    # bool is a subclass of int: keep them apart.
    return type(value) is type(default) or (type(default) is float and type(value) is int)


def _fill(target, data: dict) -> None:
    """Copy known keys of matching types from data into a settings dataclass, recursively."""
    for f in fields(target):
        if f.name not in data:
            continue
        current, value = getattr(target, f.name), data[f.name]
        if is_dataclass(current):
            if isinstance(value, dict):
                _fill(current, value)
        elif _same_type(value, current):
            setattr(target, f.name, value)


def load_settings(path: Optional[Path] = None) -> GuiSettings:
    path = path or settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return GuiSettings()
    settings = GuiSettings()
    if isinstance(data, dict):
        _fill(settings, data)
    return settings


def save_settings(settings: GuiSettings, path: Optional[Path] = None) -> None:
    path = path or settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass  # Preferences are a convenience; never fail the app over them.
