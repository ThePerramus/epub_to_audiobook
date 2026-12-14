"""Remember the GUI's choices between sessions (a small JSON file in the user's app data)."""

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Optional

from audiobook_generator.gui.jobs import VoiceSettings


def settings_path() -> Path:
    base = os.environ.get("APPDATA") or os.path.join(Path.home(), ".config")
    return Path(base) / "epub-to-audiobook" / "gui.json"


@dataclass
class GuiSettings:
    voice: VoiceSettings = field(default_factory=VoiceSettings)
    output_dir: str = ""
    output_m4b: bool = True
    chapter_mode: str = "auto"
    last_open_dir: str = ""
    geometry: str = ""


def load_settings(path: Optional[Path] = None) -> GuiSettings:
    path = path or settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return GuiSettings()
    settings = GuiSettings()
    known = {f.name for f in fields(GuiSettings)} - {"voice"}
    for key, value in data.items():
        if key in known and isinstance(value, type(getattr(settings, key))):
            setattr(settings, key, value)
    voice = data.get("voice")
    if isinstance(voice, dict):
        for f in fields(VoiceSettings):
            value = voice.get(f.name)
            if isinstance(value, type(getattr(settings.voice, f.name))):
                setattr(settings.voice, f.name, value)
    return settings


def save_settings(settings: GuiSettings, path: Optional[Path] = None) -> None:
    path = path or settings_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(settings), ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass  # Preferences are a convenience; never fail the app over them.
