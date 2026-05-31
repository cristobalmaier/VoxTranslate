"""
transcriber.py — Transcripción con faster-whisper (CTranslate2 backend).

POR QUÉ faster-whisper SOBRE openai-whisper ORIGINAL:
─────────────────────────────────────────────────────
| Métrica            | openai-whisper | faster-whisper |
|--------------------|----------------|----------------|
| Backend            | PyTorch        | CTranslate2    |
| Velocidad CPU      | 1x             | ~4x            |
| Velocidad GPU      | 1x             | ~2x            |
| RAM (modelo large) | ~5GB           | ~1.5GB (int8)  |
| VRAM               | 10GB           | ~3GB (int8)    |

DECISIONES DE RENDIMIENTO:
- compute_type="int8": cuantización a 8 bits. Velocidad similar a float16, memoria ~4x menor.
  Calidad casi idéntica para transcripción de voz (diferencia < 0.5% WER en benchmarks).
- cpu_threads: usamos os.cpu_count() // 2 para no saturar la CPU y dejar margen para UI.
- beam_size=3: equilibrio entre velocidad y precisión. 5 (default) es más lento sin mejora notable.
- vad_filter=True: Voice Activity Detection pre-filtra silencios. Hasta 40% más rápido en
  videos con muchos silencios (presentaciones, podcasts). No afecta calidad.
- condition_on_previous_text=False: evita que el modelo se "atasque" repitiendo texto anterior.
  También mejora velocidad levemente al no re-procesar contexto.
- Selección automática de dispositivo: CUDA > CPU. No requiere intervención del usuario.
"""

import os
import threading
from dataclasses import dataclass, field
from typing import Generator

from faster_whisper import WhisperModel


# Modelos disponibles ordenados de más rápido a más preciso
# tiny/base son suficientes para idiomas comunes; large-v3 para idiomas minoritarios
MODELS = {
    "tiny":     "Tiny (más rápido, ~39M params)",
    "base":     "Base (rápido, ~74M params)",
    "small":    "Small (equilibrado, ~244M params) ← recomendado",
    "medium":   "Medium (preciso, ~769M params)",
    "large-v3": "Large v3 (máxima precisión, ~1.5GB)",
}

DEFAULT_MODEL = "small"


@dataclass
class Segment:
    """Segmento de transcripción con timestamps para generación de SRT."""
    start: float
    end: float
    text: str
    translated_text: str = ""



@dataclass
class TranscriptionResult:
    segments: list[Segment] = field(default_factory=list)
    language: str = ""
    language_probability: float = 0.0

    @property
    def full_text(self) -> str:
        return " ".join(s.text.strip() for s in self.segments)


def _detect_device() -> tuple[str, str]:
    """
    Detecta el mejor dispositivo disponible.
    Retorna (device, compute_type).
    
    int8 en CPU: mejor que float32 en velocidad (CTranslate2 usa instrucciones AVX2/AVX512).
    float16 en CUDA: máximo rendimiento GPU sin pérdida notable de calidad.
    """
    try:
        import torch
        if torch.cuda.is_available():
            return "cuda", "float16"
    except ImportError:
        pass
    
    # CPU con int8: ~4x más rápido que float32 gracias a CTranslate2
    return "cpu", "int8"


class Transcriber:
    """
    Transcriptor con carga lazy del modelo (solo cuando se necesita).
    
    La carga del modelo es la operación más lenta (~2-10s según modelo).
    Cacheamos la instancia para reutilizarla en múltiples transcripciones.
    """

    def __init__(self):
        self._model: WhisperModel | None = None
        self._loaded_model_name: str = ""
        self._lock = threading.Lock()   # Seguridad si se llama desde múltiples hilos
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _load_model(self, model_name: str, on_log) -> WhisperModel:
        """
        Carga o reutiliza el modelo. Si el modelo solicitado es diferente al cargado,
        libera el anterior y carga el nuevo.
        
        download_root: cacheo local en ~/.cache/whisper para evitar re-descargas.
        """
        with self._lock:
            if self._model and self._loaded_model_name == model_name:
                return self._model  # Reutilización: 0ms de overhead

            on_log(f"Cargando modelo Whisper '{model_name}'...")
            device, compute_type = _detect_device()
            on_log(f"Dispositivo: {device.upper()} | Compute: {compute_type}")

            # Liberar modelo anterior para recuperar memoria
            if self._model:
                del self._model
                self._model = None

            cache_dir = os.path.expanduser("~/.cache/voxtranslate/whisper")
            os.makedirs(cache_dir, exist_ok=True)

            self._model = WhisperModel(
                model_name,
                device=device,
                compute_type=compute_type,
                download_root=cache_dir,
                # cpu_threads: la mitad de los núcleos disponibles.
                # Dejar núcleos libres para la UI y el proceso de traducción posterior.
                cpu_threads=max(1, (os.cpu_count() or 4) // 2),
                num_workers=1,   # Un worker es suficiente para uso interactivo
            )
            self._loaded_model_name = model_name
            on_log(f"Modelo listo en {device.upper()}.")
            return self._model

    def transcribe(
        self,
        audio_path: str,
        model_name: str,
        language: str | None,  # None = detección automática
        on_progress,           # callback(segment_text: str, percent: float)
        on_complete,           # callback(result: TranscriptionResult)
        on_error,              # callback(error: str)
        on_log,                # callback(msg: str)
    ):
        """Inicia transcripción en hilo daemon."""
        self._cancel_event.clear()
        self._thread = threading.Thread(
            target=self._transcribe_worker,
            args=(audio_path, model_name, language, on_progress, on_complete, on_error, on_log),
            daemon=True,
            name="Transcriber",
        )
        self._thread.start()

    def _transcribe_worker(
        self, audio_path, model_name, language,
        on_progress, on_complete, on_error, on_log
    ):
        try:
            model = self._load_model(model_name, on_log)
            on_log("Iniciando transcripción...")

            lang_arg = None if language == "auto" else language

            # transcribe() retorna un generator: procesamos segmento a segmento
            # en lugar de esperar a que termine todo. Permite actualizar UI en tiempo real.
            segments_gen, info = model.transcribe(
                audio_path,
                language=lang_arg,
                beam_size=3,                    # 3 = 30% más rápido que 5 sin pérdida notable
                vad_filter=True,                # Salta silencios automáticamente
                vad_parameters={
                    "min_silence_duration_ms": 500,  # Silencio mínimo para cortar
                    "speech_pad_ms": 200,             # Padding para no cortar palabras
                },
                condition_on_previous_text=False,   # Evita loops de repetición
                word_timestamps=False,               # No necesitamos timestamps por palabra (más lento)
                temperature=0,                       # Greedy decoding: determinístico y más rápido
            )

            detected_lang = info.language
            lang_prob = info.language_probability
            on_log(f"Idioma detectado: {detected_lang} (confianza: {lang_prob:.0%})")

            # Estimamos duración total para calcular % de progreso
            # (info.duration puede ser 0 en algunos formatos; usamos fallback)
            total_duration = info.duration or 1

            segments: list[Segment] = []
            for seg in segments_gen:
                if self._cancel_event.is_set():
                    on_error("__cancelled__")
                    return

                segments.append(Segment(start=seg.start, end=seg.end, text=seg.text))
                percent = min(99, (seg.end / total_duration) * 100)
                on_progress(seg.text.strip(), percent)

            result = TranscriptionResult(
                segments=segments,
                language=detected_lang,
                language_probability=lang_prob,
            )
            on_complete(result)

        except Exception as e:
            on_error(str(e))

    def cancel(self):
        self._cancel_event.set()
