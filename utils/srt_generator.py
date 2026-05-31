"""
srt_generator.py — Generación de archivos SRT con timestamps precisos.

El formato SRT es el más universal: soportado por VLC, mpv, YouTube, Premiere, etc.
Usamos los timestamps de faster-whisper directamente (segundos float) y los
convertimos al formato HH:MM:SS,mmm requerido por el estándar SRT.

OPTIMIZACIÓN: traducimos cada segmento individualmente en vez de traducir el texto
completo y luego intentar re-segmentar. Esto preserva los timestamps correctamente.
"""

from dataclasses import dataclass
from core.transcriber import Segment
from core.translator import Translator


def _seconds_to_srt_time(seconds: float) -> str:
    """Convierte segundos a formato SRT: HH:MM:SS,mmm"""
    ms = int((seconds % 1) * 1000)
    s = int(seconds)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def generate_srt(
    segments: list[Segment],
    target_lang: str,
    source_lang: str = "auto",
    on_progress=None,   # callback(percent: float) opcional
) -> str:
    """
    Genera contenido SRT traducido.
    
    Traduce cada segmento por separado para mantener la sincronización temporal.
    Usa la caché de traducción para acelerar segmentos repetidos.
    """
    translator = Translator()
    lines = []
    total = len(segments)

    for i, seg in enumerate(segments):
        # Saltar segmentos muy cortos (ruido)
        text = seg.text.strip()
        if not text or len(text) < 2:
            continue

        # Usar traducción pre-procesada si existe para evitar llamadas repetidas de red
        translated = seg.translated_text
        if not translated:
            translated = translator.translate_sync(text, source_lang, target_lang)

        start = _seconds_to_srt_time(seg.start)
        end = _seconds_to_srt_time(seg.end)

        lines.append(f"{i + 1}")
        lines.append(f"{start} --> {end}")
        lines.append(translated)
        lines.append("")  # Línea en blanco separadora requerida por el estándar

        if on_progress:
            on_progress(((i + 1) / total) * 100)

    return "\n".join(lines)


def save_srt(content: str, output_path: str) -> None:
    """Guarda el SRT con encoding UTF-8 con BOM para máxima compatibilidad."""
    with open(output_path, "w", encoding="utf-8-sig") as f:
        f.write(content)
