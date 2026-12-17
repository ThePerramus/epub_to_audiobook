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
STYLE_PRESETS = {
    "Narrador de audiolibro": (
        "Narrador profesional de audiolibros. Tono cálido y sereno, dicción clara. Ritmo pausado y "
        "parejo, con pausas naturales entre frases y una pausa más larga después de cada título. "
        "Español latinoamericano neutro."),
    "Rioplatense": (
        "Narrador de audiolibros de Buenos Aires: acento rioplatense natural (la 'll' y la 'y' "
        "suenan 'sh'), entonación porteña sin exagerar. Tono cálido, ritmo pausado, pausas "
        "naturales entre frases y después de cada título."),
    "Novela": (
        "Narración de novela, expresiva: matizá las emociones y diferenciá levemente los diálogos de "
        "la voz del narrador, sin actuar de más. Acompañá la tensión en los momentos de suspenso y "
        "bajá el ritmo en los pasajes descriptivos. Español latinoamericano neutro."),
    "Ensayo": (
        "Lectura de ensayo o no ficción: tono reflexivo y didáctico, ritmo moderado, énfasis leve en "
        "los conceptos clave y pausas claras entre ideas. Español latinoamericano neutro."),
}
DEFAULT_NOTES = STYLE_PRESETS["Narrador de audiolibro"]


class GeminiError(Exception):
    """A failure explained for the user (in Spanish)."""


def api_key(stored: str = "") -> str:
    """The key typed in the app, else the usual environment variables."""
    return (stored.strip() or os.environ.get("GEMINI_API_KEY", "").strip()
            or os.environ.get("GOOGLE_API_KEY", "").strip())


def voice_label(name: str) -> str:
    voice, style = VOICES.get(name, ("", ""))
    return f"{name} ({voice}, {style})" if voice else name


def build_prompt(text: str, notes: str) -> str:
    """Director's notes, then the text to read word for word (the structure Google recommends)."""
    notes = (notes or "").strip() or DEFAULT_NOTES
    return ("### DIRECTOR'S NOTES\n"
            f"{notes}\n"
            "Leé solamente la transcripción, palabra por palabra: no la resumas ni agregues nada.\n\n"
            "### TRANSCRIPT\n"
            f"{text.strip()}\n")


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
        raise GeminiError(_explain(error.code, error.read().decode("utf-8", "replace"))) from error
    except urllib.error.URLError as error:
        raise GeminiError(f"No se pudo conectar con Gemini: {error.reason}") from error
    except TimeoutError as error:
        raise GeminiError("Gemini tardó demasiado en responder. Probá de nuevo.") from error


def _explain(status: int, body: str) -> str:
    try:
        message = json.loads(body)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = body.strip()[:300]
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
        return ("lite" in name, "pro" in name, "preview" in name, [-v for v in version], name)

    return sorted(set(names), key=rank)


@dataclass
class Speech:
    pcm: bytes          # 16-bit little-endian mono
    sample_rate: int


def synthesize(text: str, voice: str, notes: str, model: str, key: str) -> Speech:
    """Speak text with a Gemini voice. One API request."""
    if not key:
        raise GeminiError("Falta la clave de Gemini (se obtiene gratis en Google AI Studio).")
    body = {
        "contents": [{"parts": [{"text": build_prompt(text, notes)}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    data = _request(f"models/{model}:generateContent", key, body)
    try:
        part = next(part for part in data["candidates"][0]["content"]["parts"] if "inlineData" in part)
    except (KeyError, IndexError, StopIteration, TypeError):
        reason = (data.get("candidates") or [{}])[0].get("finishReason") or data.get("promptFeedback")
        raise GeminiError(f"Gemini no devolvió audio ({reason or 'sin motivo'}).") from None
    inline = part["inlineData"]
    rate = re.search(r"rate=(\d+)", inline.get("mimeType", ""))
    return Speech(base64.b64decode(inline["data"]), int(rate.group(1)) if rate else DEFAULT_SAMPLE_RATE)
