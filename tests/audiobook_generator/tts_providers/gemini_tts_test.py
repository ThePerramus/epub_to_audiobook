import base64
import io
import json
import tempfile
import unittest
import urllib.error
import wave
from pathlib import Path
from unittest.mock import patch

from audiobook_generator.gui.jobs import GeminiSettings, synthesize_gemini_preview
from audiobook_generator.tts_providers import gemini_tts


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def respond(payload: dict) -> FakeResponse:
    return FakeResponse(json.dumps(payload).encode("utf-8"))


def audio_payload(samples: int = 2400, rate: int = 24000) -> dict:
    pcm = b"\x01\x00" * samples
    return {"candidates": [{"content": {"parts": [{"inlineData": {
        "mimeType": f"audio/L16;codec=pcm;rate={rate}", "data": base64.b64encode(pcm).decode()}}]}}]}


class TestGeminiTts(unittest.TestCase):
    def test_prompt_is_one_style_line_then_the_text(self):
        prompt = gemini_tts.build_prompt("  Capítulo uno\nEra de noche.  ", "Tono cálido,\n ritmo lento.")
        self.assertEqual(prompt, "Say the following text in this style (Tono cálido, ritmo lento):\n"
                                 "Capítulo uno\nEra de noche.")
        self.assertIn(gemini_tts.DEFAULT_NOTES, gemini_tts.build_prompt("Hola", "  "))

    def test_synthesize_sends_voice_and_decodes_audio(self):
        with patch("urllib.request.urlopen", return_value=respond(audio_payload(rate=24000))) as urlopen:
            speech = gemini_tts.synthesize("Hola", "Kore", "Tono firme.", "gemini-x-flash-tts", "KEY")
        request = urlopen.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/models/gemini-x-flash-tts:generateContent"))
        self.assertEqual(request.get_header("X-goog-api-key"), "KEY")
        body = json.loads(request.data)
        self.assertEqual(body["generationConfig"]["responseModalities"], ["AUDIO"])
        self.assertEqual(body["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]
                         ["voiceName"], "Kore")
        self.assertEqual((len(speech.pcm), speech.sample_rate), (4800, 24000))

    def test_wav_response_keeps_only_the_samples(self):
        """Gemini may send a whole WAV whose C2PA label follows the samples: it must not be played."""
        samples = b"\x10\x00\x20\x00" * 300
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(24000)
            audio.writeframes(samples)
        label = b"\x00\x00\x1e\x1cjumbc2pa" + b"\xff" * 61  # odd size: chunks are padded to even
        riff = buffer.getvalue() + b"C2PA" + len(label).to_bytes(4, "little") + label + b"\x00"
        speech = gemini_tts.decode_audio(riff, "audio/wav")
        self.assertEqual((speech.pcm, speech.sample_rate, speech.channels, speech.sample_width),
                         (samples, 24000, 1, 2))

    def test_quota_error_is_explained(self):
        error = urllib.error.HTTPError("url", 429, "Too Many Requests", {},
                                       io.BytesIO(b'{"error": {"message": "Quota exceeded"}}'))
        with patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaises(gemini_tts.GeminiError) as raised:
                gemini_tts.synthesize("Hola", "Kore", "", "m-tts", "KEY")
        self.assertIn("cuota", str(raised.exception))
        self.assertIn("Quota exceeded", str(raised.exception))

    def test_missing_audio_is_an_error(self):
        payload = {"candidates": [{"finishReason": "OTHER", "content": {"parts": [{"text": "no"}]}}]}
        with patch("urllib.request.urlopen", return_value=respond(payload)):
            with self.assertRaisesRegex(gemini_tts.GeminiError, "OTHER"):
                gemini_tts.synthesize("Hola", "Kore", "", "m-tts", "KEY")

    def test_real_model_list_order(self):
        payload = {"models": [{"name": f"models/{name}", "supportedGenerationMethods": ["generateContent"]}
                              for name in ("gemini-3.8-flash-lite-tts", "gemini-2.5-flash-preview-tts",
                                           "gemini-3.1-flash-tts-preview", "gemini-2.5-pro-preview-tts",
                                           "gemini-3.8-flash-tts")]}
        with patch("urllib.request.urlopen", return_value=respond(payload)):
            models = gemini_tts.list_tts_models("KEY")
        self.assertEqual(models, ["gemini-3.8-flash-tts", "gemini-3.1-flash-tts-preview",
                                  "gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts",
                                  "gemini-3.8-flash-lite-tts"])

    def test_style_goes_apart_from_the_text_on_3_8_models(self):
        body = gemini_tts.request_body(" Hola. ", "Kore", "tono cálido", "gemini-3.8-flash-tts")
        self.assertEqual(body["contents"][0]["parts"][0],
                         {"text": "Hola.", "speechMetadata": {"style": "tono cálido"}})
        body = gemini_tts.request_body("Hola.", "Kore", "tono cálido", "gemini-3.1-flash-tts-preview")
        self.assertEqual(body["contents"][0]["parts"][0],
                         {"text": "Say the following text in this style (tono cálido):\nHola."})

    def test_refused_speech_metadata_falls_back_to_the_style_line(self):
        refused = urllib.error.HTTPError("url", 400, "Bad Request", {}, io.BytesIO(
            b'{"error": {"message": "Speech metadata is not supported for this model."}}'))
        with patch("urllib.request.urlopen", side_effect=[refused, respond(audio_payload())]) as urlopen:
            gemini_tts.synthesize("Hola", "Kore", "tono cálido", "gemini-3.8-future-tts", "KEY")
        second = json.loads(urlopen.call_args_list[1].args[0].data)
        self.assertTrue(second["contents"][0]["parts"][0]["text"].startswith("Say the following text"))

    def test_other_errors_do_not_retry(self):
        refused = urllib.error.HTTPError("url", 400, "Bad Request", {}, io.BytesIO(
            b'{"error": {"message": "Invalid voice."}}'))
        with patch("urllib.request.urlopen", side_effect=[refused]) as urlopen:
            with self.assertRaises(gemini_tts.GeminiError):
                gemini_tts.synthesize("Hola", "Kore", "", "gemini-3.8-flash-tts", "KEY")
        self.assertEqual(urlopen.call_count, 1)

    def test_list_tts_models_keeps_tts_and_ranks_flash_first(self):
        payload = {"models": [
            {"name": "models/gemini-3.0-pro-tts", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.0-flash-lite-tts", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.0-flash-tts", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/gemini-3.0-flash", "supportedGenerationMethods": ["generateContent"]},
            {"name": "models/old-tts", "supportedGenerationMethods": ["embedContent"]},
        ]}
        with patch("urllib.request.urlopen", return_value=respond(payload)):
            models = gemini_tts.list_tts_models("KEY")
        self.assertEqual(models[0], "gemini-3.0-flash-tts")
        self.assertNotIn("gemini-3.0-flash", models)
        self.assertNotIn("old-tts", models)
        self.assertEqual(set(models), {"gemini-3.0-pro-tts", "gemini-3.0-flash-lite-tts",
                                       "gemini-2.5-flash-preview-tts", "gemini-3.0-flash-tts"})

    def test_api_key_falls_back_to_environment(self):
        with patch.dict("os.environ", {"GEMINI_API_KEY": " env-key "}, clear=False):
            self.assertEqual(gemini_tts.api_key(""), "env-key")
            self.assertEqual(gemini_tts.api_key("typed"), "typed")

    def test_every_voice_has_a_label(self):
        self.assertIn(gemini_tts.DEFAULT_VOICE, gemini_tts.VOICES)
        self.assertEqual(gemini_tts.voice_label("Kore"), "Kore (mujer, firme)")


class TestGeminiPreview(unittest.TestCase):
    def test_preview_writes_wav_and_reuses_the_cache(self):
        settings = GeminiSettings(api_key="KEY", model="m-tts", voice="Kore", notes="Tono firme.")
        with tempfile.TemporaryDirectory() as folder:
            cache, first, second = Path(folder) / "cache", str(Path(folder) / "a.wav"), str(Path(folder) / "b.wav")
            with patch("urllib.request.urlopen", side_effect=lambda *_, **__: respond(audio_payload(12000))) \
                    as urlopen:
                self.assertEqual(synthesize_gemini_preview("Hola", settings, first, cache), (500, "m-tts"))
                self.assertEqual(synthesize_gemini_preview("Hola", settings, second, cache), (500, "m-tts"))
                self.assertEqual(urlopen.call_count, 1)  # the second sample came from the cache
                synthesize_gemini_preview("Chau", settings, second, cache)
                self.assertEqual(urlopen.call_count, 2)
            with wave.open(first, "rb") as audio:
                self.assertEqual((audio.getnchannels(), audio.getsampwidth(), audio.getframerate()), (1, 2, 24000))

    def test_preview_picks_a_model_when_automatic(self):
        settings = GeminiSettings(api_key="KEY")
        models = respond({"models": [{"name": "models/g-flash-tts",
                                      "supportedGenerationMethods": ["generateContent"]}]})
        with tempfile.TemporaryDirectory() as folder:
            with patch("urllib.request.urlopen", side_effect=[models, respond(audio_payload())]):
                _, model = synthesize_gemini_preview("Hola", settings, str(Path(folder) / "a.wav"))
        self.assertEqual(model, "g-flash-tts")

    def test_preview_without_key_fails_clearly(self):
        with patch.dict("os.environ", {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}):
            with self.assertRaisesRegex(gemini_tts.GeminiError, "clave"):
                synthesize_gemini_preview("Hola", GeminiSettings(), "unused.wav")


if __name__ == "__main__":
    unittest.main()
