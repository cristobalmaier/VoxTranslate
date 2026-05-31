"""
tts.py — Generación de voz utilizando edge-tts con soporte concurrente.

El rendimiento es crítico, por lo que este módulo realiza descargas de voz
en paralelo utilizando asyncio.gather y semáforos para evitar saturación de red.
"""

import os
import asyncio
import threading
from typing import List, Dict, Tuple, Callable
import edge_tts

# Voces de alta calidad predefinidas por idioma para carga instantánea
PREDEFINED_VOICES = {
    "es": [
        ("es-ES-AlvaroNeural (Hombre - España)", "es-ES-AlvaroNeural"),
        ("es-ES-ElviraNeural (Mujer - España)", "es-ES-ElviraNeural"),
        ("es-MX-DaliaNeural (Mujer - México)", "es-MX-DaliaNeural"),
        ("es-MX-JorgeNeural (Hombre - México)", "es-MX-JorgeNeural"),
        ("es-AR-TomasNeural (Hombre - Argentina)", "es-AR-TomasNeural"),
        ("es-AR-ElenaNeural (Mujer - Argentina)", "es-AR-ElenaNeural"),
        ("es-CO-SalomeNeural (Mujer - Colombia)", "es-CO-SalomeNeural"),
    ],
    "en": [
        ("en-US-AriaNeural (Mujer - EE.UU.)", "en-US-AriaNeural"),
        ("en-US-GuyNeural (Hombre - EE.UU.)", "en-US-GuyNeural"),
        ("en-GB-SoniaNeural (Mujer - Reino Unido)", "en-GB-SoniaNeural"),
        ("en-GB-RyanNeural (Hombre - Reino Unido)", "en-GB-RyanNeural"),
        ("en-AU-NatashaNeural (Mujer - Australia)", "en-AU-NatashaNeural"),
    ],
    "pt": [
        ("pt-BR-FranciscaNeural (Mujer - Brasil)", "pt-BR-FranciscaNeural"),
        ("pt-BR-AntonioNeural (Hombre - Brasil)", "pt-BR-AntonioNeural"),
        ("pt-PT-RaquelNeural (Mujer - Portugal)", "pt-PT-RaquelNeural"),
    ],
    "fr": [
        ("fr-FR-DeniseNeural (Mujer - Francia)", "fr-FR-DeniseNeural"),
        ("fr-FR-HenriNeural (Hombre - Francia)", "fr-FR-HenriNeural"),
        ("fr-CA-SylvieNeural (Mujer - Canadá)", "fr-CA-SylvieNeural"),
    ],
    "de": [
        ("de-DE-AmalaNeural (Mujer - Alemania)", "de-DE-AmalaNeural"),
        ("de-DE-KillianNeural (Hombre - Alemania)", "de-DE-KillianNeural"),
    ],
    "it": [
        ("it-IT-ElisaNeural (Mujer - Italia)", "it-IT-ElisaNeural"),
        ("it-IT-DiegoNeural (Hombre - Italia)", "it-IT-DiegoNeural"),
    ],
    "ja": [
        ("ja-JP-NanamiNeural (Mujer - Japón)", "ja-JP-NanamiNeural"),
        ("ja-JP-KeitaNeural (Hombre - Japón)", "ja-JP-KeitaNeural"),
    ],
    "ko": [
        ("ko-KR-SunHiNeural (Mujer - Corea)", "ko-KR-SunHiNeural"),
        ("ko-KR-InJoonNeural (Hombre - Corea)", "ko-KR-InJoonNeural"),
    ],
    "zh": [
        ("zh-CN-XiaoxiaoNeural (Mujer - China)", "zh-CN-XiaoxiaoNeural"),
        ("zh-CN-YunxiNeural (Hombre - China)", "zh-CN-YunxiNeural"),
    ]
}


def get_voices_for_lang(lang_code: str) -> List[Tuple[str, str]]:
    """
    Retorna la lista de voces predefinidas (Nombre descriptivo, Código)
    para el código de idioma dado (ej: 'es', 'zh-CN').
    """
    # Normalizar código de idioma (ej: zh-CN -> zh)
    base_code = lang_code.split("-")[0].lower()
    return PREDEFINED_VOICES.get(base_code, PREDEFINED_VOICES.get("en"))


def get_default_voice(lang_code: str) -> str:
    """Retorna la voz predeterminada para el idioma."""
    voices = get_voices_for_lang(lang_code)
    return voices[0][1] if voices else "en-US-AriaNeural"


class TTSGenerator:
    """
    Módulo encargado de generar los audios traducidos en paralelo.
    """

    def __init__(self):
        self._cancel_event = threading.Event()

    async def _generate_single_segment(
        self,
        text: str,
        voice: str,
        output_path: str,
        semaphore: asyncio.Semaphore
    ):
        """Genera un archivo de audio para un único segmento respetando el semáforo."""
        if self._cancel_event.is_set():
            return

        async with semaphore:
            try:
                communicate = edge_tts.Communicate(text, voice)
                await communicate.save(output_path)
            except Exception as e:
                # Si hay error, intentar con texto limpio o relanzar
                raise RuntimeError(f"Error generando TTS para '{text[:30]}...': {str(e)}")

    async def _generate_batch(
        self,
        tasks_data: List[Tuple[str, str]],  # List of (text, output_path)
        voice: str,
        on_progress: Callable[[float], None]
    ):
        """Ejecuta la generación en lote de forma concurrente."""
        # Semáforo de 8 descargas simultáneas para evitar ser bloqueados por rate-limits
        semaphore = asyncio.Semaphore(8)
        tasks = []

        for text, path in tasks_data:
            tasks.append(self._generate_single_segment(text, voice, path, semaphore))

        total = len(tasks)
        completed = 0

        # Envolver tareas para reportar progreso individual
        async def wrapped_task(task):
            nonlocal completed
            await task
            completed += 1
            if on_progress:
                on_progress((completed / total) * 100)

        await asyncio.gather(*(wrapped_task(t) for t in tasks))

    def generate_all(
        self,
        segments_data: List[Tuple[str, str]],  # Lista de (texto_traducido, ruta_salida)
        voice: str,
        on_progress: Callable[[float], None],
        on_log: Callable[[str], None]
    ):
        """
        Método síncrono bloqueante para iniciar el procesamiento asíncrono
        desde un hilo de trabajo del pipeline.
        """
        self._cancel_event.clear()
        on_log(f"Generando {len(segments_data)} archivos de voz sintética en paralelo...")
        
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            loop.run_until_complete(self._generate_batch(segments_data, voice, on_progress))
            on_log("Generación de voz sintética completada.")
        except Exception as e:
            raise e
        finally:
            loop.close()

    def cancel(self):
        """Cancela la generación de voz en curso."""
        self._cancel_event.set()
