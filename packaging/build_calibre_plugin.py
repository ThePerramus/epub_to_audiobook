"""Pack the Calibre plugin: dist/EPUB a Audiolibro - plugin Calibre.zip

Install it in Calibre with Preferences → Plugins → Load plugin from file.
"""

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "calibre_plugin"
OUTPUT = ROOT / "dist" / "EPUB a Audiolibro - plugin Calibre.zip"


def build(output: Path = OUTPUT) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(SOURCE.rglob("*.py")):
            archive.write(path, path.relative_to(SOURCE).as_posix())
        archive.write(ROOT / "packaging" / "app.png", "images/icon.png")
        # Tells Calibre the import name: calibre_plugins.epub_a_audiolibro
        archive.writestr("plugin-import-name-epub_a_audiolibro.txt", "")
    return output


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else OUTPUT))
