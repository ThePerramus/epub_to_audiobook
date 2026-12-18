"""Google Gemini text-to-speech, through the Gemini API (REST, standard library only).

Gemini voices are steered with plain-language "director's notes" (tone, accent, pace) sent with
the text. The free tier allows very few requests a day, so callers should cache results.
"""

import base64
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Optional

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT_SECONDS = 180
DEFAULT_SAMPLE_RATE = 24000

# Prebuilt voices: name -> (voice, style as Google describes it). They speak every language.
VOICES = {
    "Achernar": ("mujer", "suave"), "Achird": ("hombre", "amable"), "Algenib": ("hombre", "grave"),
    "Algieba": ("hombre", "suave"), "Alnilam": ("hombre", "firme"), "Aoede": ("mujer", "fresca"),
    "Autonoe": ("mujer", "brillante"), "Callirrhoe": ("mujer", "relajada"),
    "Charon": ("hombre", "informativa"), "Despina": ("mujer", "suave"),
    "Enceladus": ("hombre", "susurrante"), "Erinome": ("mujer", "clara"),
    "Fenrir": ("hombre", "enérgica"), "Gacrux": ("mujer", "madura"), "Iapetus": ("hombre", "clara"),
    "Kore": ("mujer", "firme"), "Laomedeia": ("mujer", "animada"), "Leda": ("mujer", "juvenil"),
    "Orus": ("hombre", "firme"), "Puck": ("hombre", "animada"), "Pulcherrima": ("mujer", "directa"),
    "Rasalgethi": ("hombre", "informativa"), "Sadachbia": ("hombre", "vivaz"),
    "Sadaltager": ("hombre", "culta"), "Schedar": ("hombre", "pareja"),
    "Sulafat": ("mujer", "cálida"), "Umbriel": ("hombre", "relajada"),
    "Vindemiatrix": ("mujer", "gentil"), "Zephyr": ("mujer", "brillante"),
    "Zubenelgenubi": ("hombre", "informal"),
}
DEFAULT_VOICE = "Sulafat"

# Style presets for the notes box (the user can edit the text freely).
# Kept short: the notes go in one line before the text, and long ones risk being read aloud.
STYLE_PRESETS = {
    "Narrador de audiolibro": (
        "narrador de audiolibros, tono cálido y sereno, ritmo pausado, pausa después de cada título, "
        "español latinoamericano neutro"),
    "Rioplatense": (
        "narrador de audiolibros con un acento rioplatense suave y natural, sin exagerar, tono "
        "cálido, ritmo pausado, pausa después de cada título"),
    "Novela": (
        "narración de novela expresiva pero sin actuar de más, diálogos levemente diferenciados, "
        "más lento en las descripciones, español latinoamericano neutro"),
    "Ensayo": (
        "lectura de ensayo, tono reflexivo y didáctico, ritmo moderado, pausas claras entre ideas, "
        "español latinoamericano neutro"),
}
DEFAULT_NOTES = STYLE_PRESETS["Narrador de audiolibro"]


# How the style reaches each model (checked in December 2026 by transcribing the samples, with
# timings and in every language, to hear exactly what was spoken):
# - gemini-3.8-* take it in the text part's "speechMetadata": {"style": …} (as the upstream
#   project does) and speak only the text. Any style written in the text itself (a style line,
#   a "director's notes" script) is read aloud.
# - gemini-3.1-flash-tts-preview and gemini-2.5-* refuse speechMetadata ("Speech metadata is not
#   supported for this model") but follow one line before the text, even long Spanish notes.
# - systemInstruction is refused by all ("Developer instruction is not enabled for this model").
SPEECH_METADATA_MODELS = ("gemini-3.8-",)


class GeminiError(Exception):
    """A failure explained for the user (in Spanish)."""

    def __init__(self, message: str, status: Optional[int] = None, detail: str = ""):
        super().__init__(message)
        self.status = status
        self.detail = detail  # Google's own message, in English


def api_key(stored: str = "") -> str:
    """The key typed in the app, else the usual environment variables."""
    return (stored.strip() or os.environ.get("GEMINI_API_KEY", "").strip()
            or os.environ.get("GOOGLE_API_KEY", "").strip())


def voice_label(name: str) -> str:
    voice, style = VOICES.get(name, ("", ""))
    return f"{name} ({voice}, {style})" if voice else name


def _clean_notes(notes: str) -> str:
    return " ".join((notes or "").split()) or DEFAULT_NOTES


def build_prompt(text: str, notes: str) -> str:
    """For models without speechMetadata: one style line, then the text."""
    return f"Say the following text in this style ({_clean_notes(notes).rstrip('.')}):\n{text.strip()}"


def uses_speech_metadata(model: str) -> bool:
    return model.startswith(SPEECH_METADATA_MODELS)


def request_body(text: str, voice: str, notes: str, model: str, metadata: Optional[bool] = None) -> dict:
    """The generateContent request: the style goes apart from the text where the model allows it."""
    if metadata is None:
        metadata = uses_speech_metadata(model)
    if metadata:
        part = {"text": text.strip(), "speechMetadata": {"style": _clean_notes(notes)}}
    else:
        part = {"text": build_prompt(text, notes)}
    return {
        "contents": [{"role": "user", "parts": [part]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }


def _request(path: str, key: str, body: Optional[dict] = None) -> dict:
    request = urllib.request.Request(
        f"{API_ROOT}/{path}",
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"x-goog-api-key": key, "Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8", "replace")
        raise GeminiError(_explain(error.code, body), error.code, _message(body)) from error
    except urllib.error.URLError as error:
        raise GeminiError(f"No se pudo conectar con Gemini: {error.reason}") from error
    except TimeoutError as error:
        raise GeminiError("Gemini tardó demasiado en responder. Probá de nuevo.") from error


def _message(body: str) -> str:
    try:
        return json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return body.strip()[:300]


def _explain(status: int, body: str) -> str:
    message = _message(body)
    if status == 429:
        return ("Se agotó la cuota de Gemini (el plan gratuito permite muy pocos pedidos por día; "
                "se renueva a la medianoche de California, las 5 de la mañana en Argentina).\n\n"
                f"Detalle: {message}")
    if status in (401, 403) or "API key" in message:
        return f"Gemini rechazó la clave. Revisala en Google AI Studio.\n\nDetalle: {message}"
    return f"Gemini respondió con un error ({status}).\n\nDetalle: {message}"


def list_tts_models(key: str) -> list[str]:
    """The text-to-speech models this key can use, best first ('flash' before 'lite' and 'pro')."""
    names, page = [], ""
    while True:
        data = _request("models?pageSize=1000" + (f"&pageToken={page}" if page else ""), key)
        for model in data.get("models", []):
            name = model.get("name", "").removeprefix("models/")
            if "tts" in name and "generateContent" in model.get("supportedGenerationMethods", []):
                names.append(name)
        page = data.get("nextPageToken", "")
        if not page:
            break

    def rank(name: str):
        version = [int(n) for n in re.findall(r"\d+", name.split("-tts")[0])[:2]]
        return ("lite" in name, "pro" in name, [-v for v in version], name)

    return sorted(set(names), key=rank)


@dataclass
class Speech:
    pcm: bytes          # little-endian samples
    sample_rate: int
    channels: int = 1
    sample_width: int = 2  # bytes per sample


def decode_audio(data: bytes, mime_type: str = "") -> Speech:
    """The audio Gemini returns: raw 16-bit PCM ('audio/L16;rate=24000'), or a whole WAV file.

    A WAV from Gemini carries, after the samples, a C2PA chunk (a signed "made by AI" label).
    Only the fmt and data chunks are kept: played as samples, the label is a burst of noise."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        rate = re.search(r"rate=(\d+)", mime_type)
        return Speech(data, int(rate.group(1)) if rate else DEFAULT_SAMPLE_RATE)
    fmt, pcm, pos = None, None, 12
    while pos + 8 <= len(data):
        chunk, size = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "little")
        body = data[pos + 8:pos + 8 + size]
        if chunk == b"fmt ":
            fmt = body
        elif chunk == b"data":
            pcm = body
        pos += 8 + size + (size & 1)
    if fmt is None or pcm is None or len(fmt) < 16 or int.from_bytes(fmt[:2], "little") != 1:
        raise GeminiError("Gemini devolvió un audio en un formato que no se puede leer.")
    channels = int.from_bytes(fmt[2:4], "little")
    rate = int.from_bytes(fmt[4:8], "little")
    width = int.from_bytes(fmt[14:16], "little") // 8
    return Speech(pcm[: len(pcm) - len(pcm) % (channels * width)], rate, channels, width)


def synthesize(text: str, voice: str, notes: str, model: str, key: str) -> Speech:
    """Speak text with a Gemini voice. One API request (two if the model refuses speechMetadata:
    the style then goes in a line before the text)."""
    if not key:
        raise GeminiError("Falta la clave de Gemini (se obtiene gratis en Google AI Studio).")
    path = f"models/{model}:generateContent"
    metadata = uses_speech_metadata(model)
    try:
        data = _request(path, key, request_body(text, voice, notes, model, metadata))
    except GeminiError as error:
        if not (metadata and error.status == 400 and "speech metadata" in error.detail.lower()):
            raise
        data = _request(path, key, request_body(text, voice, notes, model, metadata=False))
    try:
        part = next(part for part in data["candidates"][0]["content"]["parts"] if "inlineData" in part)
    except (KeyError, IndexError, StopIteration, TypeError):
        reason = (data.get("candidates") or [{}])[0].get("finishReason") or data.get("promptFeedback")
        raise GeminiError(f"Gemini no devolvió audio ({reason or 'sin motivo'}).") from None
    inline = part["inlineData"]
    return decode_audio(base64.b64decode(inline["data"]), inline.get("mimeType", ""))
