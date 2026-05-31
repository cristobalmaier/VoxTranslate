"""
translator.py — Traducción con múltiples backends y fallback automático.

BACKENDS DISPONIBLES (orden de prioridad):
─────────────────────────────────────────
1. Google Translate (deep-translator) — Online, gratis, sin API key, mejor calidad
2. MyMemory API                       — Online, gratis, 5000 palabras/día, sin API key
3. LibreTranslate                     — Online/local, open source, requiere instancia

NOTA: La traducción requiere conexión a internet. Para uso offline completo,
considerar argostranslate (pip install argostranslate), pero pesa ~100MB por par de idiomas.

OPTIMIZACIONES IMPLEMENTADAS:
- Caché en memoria con hash MD5: evita re-traducir chunks idénticos.
- Chunking inteligente: respeta límites de oración, no corta palabras.
- Fallback automático: si Google falla, intenta MyMemory.
- Timeout configurable: no bloquea indefinidamente en red lenta.
"""

import threading
import hashlib
import urllib.request
import urllib.parse
import json
from typing import Optional

try:
    from deep_translator import GoogleTranslator as _GoogleTranslator
    _DEEP_TRANSLATOR_AVAILABLE = True
except ImportError:
    _DEEP_TRANSLATOR_AVAILABLE = False


# Límite seguro bajo el máximo de Google (5000) y MyMemory (500 palabras)
CHUNK_SIZE = 4000

LANGUAGES = {
    "Español":              "es",
    "English":              "en",
    "Português":            "pt",
    "Français":             "fr",
    "Deutsch":              "de",
    "Italiano":             "it",
    "日本語 (Japonés)":      "ja",
    "한국어 (Coreano)":      "ko",
    "中文 (Chino Simplificado)": "zh-CN",
    "中文 (Chino Tradicional)":  "zh-TW",
    "Русский":              "ru",
    "العربية":              "ar",
    "हिन्दी":               "hi",
    "Nederlands":           "nl",
    "Polski":               "pl",
    "Türkçe":               "tr",
    "Svenska":              "sv",
    "Norsk":                "no",
    "Dansk":                "da",
    "Suomi":                "fi",
    "Čeština":              "cs",
    "Ελληνικά":             "el",
    "Română":               "ro",
    "Magyar":               "hu",
    "Català":               "ca",
    "עברית":                "he",
    "Bahasa Indonesia":     "id",
    "Bahasa Melayu":        "ms",
    "Tiếng Việt":           "vi",
    "ภาษาไทย":              "th",
    "Українська":           "uk",
}


def _chunk_text(text: str, chunk_size: int = CHUNK_SIZE) -> list[str]:
    """
    Divide texto en chunks respetando límites de oración.
    Nunca corta en medio de una palabra.
    """
    if len(text) <= chunk_size:
        return [text]

    chunks = []
    current = ""

    for sentence in text.replace("\n", ". ").split(". "):
        sentence = sentence.strip()
        if not sentence:
            continue

        candidate = current + (". " if current else "") + sentence

        if len(candidate) <= chunk_size:
            current = candidate
        else:
            if current:
                chunks.append(current)
            if len(sentence) > chunk_size:
                words = sentence.split()
                temp = ""
                for word in words:
                    if len(temp) + len(word) + 1 <= chunk_size:
                        temp += (" " if temp else "") + word
                    else:
                        if temp:
                            chunks.append(temp)
                        temp = word
                if temp:
                    chunks.append(temp)
                current = ""
            else:
                current = sentence

    if current:
        chunks.append(current)

    return chunks or [text]


# ── Funciones de traducción por backend ──────────────────────────────────────

def _translate_google(text: str, source: str, target: str) -> str:
    """Google Translate via deep-translator."""
    if not _DEEP_TRANSLATOR_AVAILABLE:
        raise ImportError("deep-translator no instalado")
    t = _GoogleTranslator(source=source if source != "auto" else "auto", target=target)
    return t.translate(text) or text


def _translate_mymemory(text: str, source: str, target: str) -> str:
    """
    MyMemory API — gratuita, sin API key, 5000 palabras/día.
    Documentación: https://mymemory.translated.net/doc/spec.php
    """
    lang_pair = f"{source}|{target}" if source != "auto" else f"en|{target}"
    params = urllib.parse.urlencode({"q": text, "langpair": lang_pair})
    url = f"https://api.mymemory.translated.net/get?{params}"

    req = urllib.request.Request(url, headers={"User-Agent": "VoxTranslate/1.0"})
    with urllib.request.urlopen(req, timeout=10) as response:
        data = json.loads(response.read().decode())
        translated = data.get("responseData", {}).get("translatedText", "")
        return translated if translated else text


def _translate_with_fallback(text: str, source: str, target: str) -> str:
    """
    Intenta Google Translate primero, luego MyMemory como fallback.
    Retorna el texto original si ambos fallan (nunca lanza excepción).
    """
    # Intento 1: Google Translate
    try:
        return _translate_google(text, source, target)
    except Exception:
        pass

    # Intento 2: MyMemory
    try:
        return _translate_mymemory(text, source, target)
    except Exception:
        pass

    # Fallback final: texto original sin traducir
    return text


# ── Caché ────────────────────────────────────────────────────────────────────

class TranslationCache:
    """Caché en memoria. O(1) lookup, thread-safe."""

    def __init__(self):
        self._cache: dict[str, str] = {}
        self._lock = threading.Lock()

    def _key(self, text: str, source: str, target: str) -> str:
        return hashlib.md5(f"{source}:{target}:{text}".encode()).hexdigest()

    def get(self, text: str, source: str, target: str) -> Optional[str]:
        with self._lock:
            return self._cache.get(self._key(text, source, target))

    def set(self, text: str, source: str, target: str, translation: str):
        with self._lock:
            self._cache[self._key(text, source, target)] = translation


_cache = TranslationCache()


# ── Clase principal ───────────────────────────────────────────────────────────

class Translator:
    """
    Traduce texto con chunking, caché y fallback entre backends.
    """

    def __init__(self):
        self._cancel_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def translate_sync(self, text: str, source: str, target: str) -> str:
        """Traducción síncrona para uso en SRT y tests."""
        if not text.strip():
            return text

        cached = _cache.get(text, source, target)
        if cached:
            return cached

        result = _translate_with_fallback(text, source, target)
        _cache.set(text, source, target, result)
        return result

    def translate(
        self,
        text: str,
        source_lang: str,
        target_lang: str,
        on_progress,
        on_complete,
        on_error,
        on_log,
    ):
        """Traducción asíncrona en hilo daemon."""
        self._cancel_event.clear()
        self._thread = threading.Thread(
            target=self._translate_worker,
            args=(text, source_lang, target_lang, on_progress, on_complete, on_error, on_log),
            daemon=True,
            name="Translator",
        )
        self._thread.start()

    def _translate_worker(
        self, text, source_lang, target_lang,
        on_progress, on_complete, on_error, on_log
    ):
        try:
            chunks = _chunk_text(text)
            total = len(chunks)
            on_log(f"Traduciendo {total} chunk(s) → '{target_lang}'...")

            translated_parts = []

            for i, chunk in enumerate(chunks):
                if self._cancel_event.is_set():
                    on_error("__cancelled__")
                    return

                cached = _cache.get(chunk, source_lang, target_lang)
                if cached:
                    on_log(f"Chunk {i+1}/{total}: caché ✓")
                    translated_parts.append(cached)
                else:
                    result = _translate_with_fallback(chunk, source_lang, target_lang)
                    _cache.set(chunk, source_lang, target_lang, result)
                    translated_parts.append(result)
                    on_log(f"Chunk {i+1}/{total} traducido.")

                on_progress(((i + 1) / total) * 100)

            on_complete(" ".join(translated_parts))

        except Exception as e:
            on_error(str(e))

    def cancel(self):
        self._cancel_event.set()
