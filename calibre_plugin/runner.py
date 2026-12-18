"""Run the external converter for one book and report its progress (no Calibre imports here).

The converter is "epub-to-audiobook-batch.exe" from the EPUB a Audiolibro app: it prints one
JSON object per line on stdout and stops when it reads "cancel" on stdin.
"""

import json
import os
import subprocess
import threading
import time

CANCEL_GRACE_SECONDS = 60  # after asking to cancel, wait this long before ending the process


class ConversionError(Exception):
    pass


def _creation_flags():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _describe(message, count_hint):
    event = message.get("event")
    if event == "inspected":
        return f"{message.get('chapters', '?')} capítulos"
    if event in ("chapter_started", "chunk"):
        text = f"Capítulo {message.get('finished', 0) + 1} de {message.get('count', count_hint)}: {message.get('title') or ''}"
        if event == "chunk" and (message.get("parts") or 1) > 1:
            text += f" (parte {message.get('part')} de {message.get('parts')})"
        return text
    if event == "chapter_skipped":
        return f"Capítulo {message.get('finished')} de {message.get('count')} ya estaba hecho"
    if event == "packaging":
        return "Armando el M4B…"
    return None


def run_conversion(batch_exe, epub_path, output_dir=None, metadata_path=None, abort=None, log=None,
                   notifications=None):
    """Convert one book. Returns the path of the audiobook; raises ConversionError on failure.

    abort (threading.Event), log (callable) and notifications (queue of (fraction, message)) are
    what Calibre's ThreadedJob passes; all are optional so this can run on its own.
    """
    abort = abort or threading.Event()
    log = log or (lambda *args: None)
    command = [batch_exe, epub_path]
    if output_dir:
        command += ["--output-dir", output_dir]
    if metadata_path:
        command += ["--metadata", metadata_path]
    log("Running: " + " ".join(f'"{part}"' for part in command))
    try:
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, creationflags=_creation_flags())
    except OSError as error:
        raise ConversionError(f"No se pudo ejecutar el conversor ({batch_exe}): {error}") from error

    def read_stderr():
        for raw in process.stderr:
            log(raw.decode("utf-8", "replace").rstrip())

    finished = threading.Event()

    def watch_abort():
        while not abort.wait(0.5):
            if finished.is_set():
                return
        if process.poll() is not None:
            return
        log("Cancelling…")
        try:
            process.stdin.write(b"cancel\n")
            process.stdin.flush()
        except OSError:
            pass
        deadline = time.monotonic() + CANCEL_GRACE_SECONDS
        while process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.5)
        if process.poll() is None:
            process.kill()

    threading.Thread(target=read_stderr, daemon=True).start()
    threading.Thread(target=watch_abort, daemon=True).start()

    result_path = error_message = None
    cancelled = False
    progress = 0.0
    count = None
    for raw in process.stdout:
        try:
            message = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            log(raw.decode("utf-8", "replace").rstrip())
            continue
        event = message.get("event")
        progress = message.get("progress", progress)
        count = message.get("count", message.get("chapters", count))
        if event == "done":
            result_path = message.get("path")
        elif event == "error":
            error_message = message.get("message")
            if message.get("folder_blocked") and os.name == "nt":
                error_message += (
                    "\n\nSi la carpeta está dentro de Documentos, Música, Imágenes, Videos o Escritorio, "
                    "probablemente la bloquee el «Acceso controlado a carpetas» de Windows. Elegí otra "
                    "carpeta en la configuración del plugin, o permití este programa en Seguridad de Windows "
                    "→ Protección contra ransomware → Permitir una aplicación a través del acceso "
                    f"controlado a carpetas:\n{batch_exe}")
        elif event == "cancelled":
            cancelled = True
        description = _describe(message, count)
        if description:
            log(description)
            if notifications is not None:
                # Leave the last few percent for packaging the M4B, and never report exactly 0:
                # Calibre shows 0 % as "Unavailable".
                fraction = 0.98 if event == "packaging" else min(0.97, max(0.01, float(progress) * 0.97))
                notifications.put((fraction, description))
    process.wait()
    finished.set()  # stops the watcher thread

    if result_path and process.returncode == 0:
        if notifications is not None:
            notifications.put((1.0, "Listo"))
        return result_path
    if cancelled or process.returncode == 2:
        raise ConversionError("Conversión cancelada. Al volver a convertir se reaprovechan los capítulos ya hechos.")
    raise ConversionError(error_message or f"El conversor terminó con el código {process.returncode}")
