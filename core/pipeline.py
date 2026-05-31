"""
pipeline.py — Orquestador del pipeline completo de doblaje con sincronización automática.

Encadena todas las fases del procesamiento de forma no bloqueante y altamente concurrente:
Descarga → Transcripción → Traducción → Generación de Voz → Sincronización → Exportación
"""

import os
import threading
import tempfile
import shutil
import concurrent.futures
from enum import Enum, auto
from dataclasses import dataclass
from pathlib import Path

from core.downloader import VideoDownloader, detect_platform
from core.transcriber import Transcriber, TranscriptionResult, Segment, DEFAULT_MODEL
from core.translator import Translator
from core.tts import TTSGenerator
from core.sync import AudioSyncer, get_audio_duration
from core.exporter import VideoExporter
from utils.srt_generator import generate_srt, save_srt


class Stage(Enum):
    IDLE             = auto()
    DOWNLOADING      = auto()
    TRANSCRIBING     = auto()
    TRANSLATING      = auto()
    GENERATING_VOICE = auto()
    SYNCHRONIZING    = auto()
    EXPORTING        = auto()
    DONE             = auto()
    ERROR            = auto()
    CANCELLED        = auto()


@dataclass
class PipelineConfig:
    url: str
    target_language: str          # Código ISO (ej: "es")
    voice: str                    # Nombre de la voz de edge-tts
    source_language: str = "auto"
    whisper_model: str = DEFAULT_MODEL
    output_dir: str = ""          # Vacío = directorio del usuario
    generate_srt: bool = True


@dataclass
class PipelineCallbacks:
    """Todos los callbacks que la UI puede registrar."""
    on_stage_change:    callable = None   # (stage: Stage, label: str)
    on_progress:        callable = None   # (percent: float)
    on_log:             callable = None   # (message: str)
    on_complete:        callable = None   # (output_path: str, srt_path: str | None)
    on_error:           callable = None   # (error: str)


class Pipeline:
    """
    Orquesta el pipeline completo de traducción y doblaje de video de forma asíncrona.
    
    Instanciar una vez y llamar run() para cada video.
    Todos los sub-módulos se reutilizan y las etapas intensivas en red y CPU
    están altamente paralelizadas para máxima eficiencia.
    """

    def __init__(self):
        self._downloader   = VideoDownloader()
        self._transcriber  = Transcriber()
        self._translator   = Translator()
        self._tts          = TTSGenerator()
        self._syncer       = AudioSyncer()
        self._exporter     = VideoExporter()
        
        self._stage        = Stage.IDLE
        self._video_path   = ""
        self._audio_path   = ""
        self._dubbed_audio_path = ""
        self._temp_tts_dir = ""
        self._tts_paths    = []
        
        self._result: TranscriptionResult | None = None
        self._callbacks: PipelineCallbacks | None = None
        self._config: PipelineConfig | None = None
        
        self._is_cancelled = False

    # ── API pública ──────────────────────────────────────────────────────────

    def run(self, config: PipelineConfig, callbacks: PipelineCallbacks):
        """Inicia el pipeline completo. Retorna inmediatamente (no bloquea)."""
        self._config = config
        self._callbacks = callbacks
        self._stage = Stage.DOWNLOADING
        self._is_cancelled = False
        
        self._video_path = ""
        self._audio_path = ""
        self._dubbed_audio_path = ""
        self._temp_tts_dir = ""
        self._tts_paths = []
        self._result = None
        
        self._start_download()

    def cancel(self):
        """Cancela la ejecución de cualquier etapa activa y aborta de forma segura."""
        self._is_cancelled = True
        self._downloader.cancel()
        self._transcriber.cancel()
        self._translator.cancel()
        self._tts.cancel()
        self._syncer.cancel()

    @property
    def stage(self) -> Stage:
        return self._stage

    # ── Etapa 1: Descarga ────────────────────────────────────────────────────

    def _start_download(self):
        self._emit_stage(Stage.DOWNLOADING, "Descargando video y extrayendo audio...")
        self._log(f"Plataforma detectada: {detect_platform(self._config.url)}")

        self._downloader.download(
            url=self._config.url,
            on_progress=self._on_download_progress,
            on_complete=self._on_download_complete,
            on_error=self._on_stage_error,
        )

    def _on_download_progress(self, percent: float, speed: str, eta: str):
        self._emit_progress(percent)
        self._log(f"Descargando video: {percent:.0f}% | {speed} | ETA: {eta}")

    def _on_download_complete(self, video_path: str, audio_path: str):
        self._video_path = video_path
        self._audio_path = audio_path
        
        v_size_mb = os.path.getsize(video_path) / 1024 / 1024
        self._log(f"Video descargado: {Path(video_path).name} ({v_size_mb:.1f} MB)")
        self._log("Audio original extraído correctamente a WAV de 24kHz.")
        
        if self._is_cancelled:
            self._on_stage_error("__cancelled__")
            return
            
        self._start_transcription()

    # ── Etapa 2: Transcripción ───────────────────────────────────────────────

    def _start_transcription(self):
        self._emit_stage(Stage.TRANSCRIBING, "Analizando y transcribiendo diálogo...")
        self._emit_progress(0)

        self._transcriber.transcribe(
            audio_path=self._audio_path,
            model_name=self._config.whisper_model,
            language=self._config.source_language,
            on_progress=self._on_transcription_progress,
            on_complete=self._on_transcription_complete,
            on_error=self._on_stage_error,
            on_log=self._log,
        )

    def _on_transcription_progress(self, segment_text: str, percent: float):
        self._emit_progress(percent)
        if segment_text:
            preview = segment_text[:80] + ("..." if len(segment_text) > 80 else "")
            self._log(f"[{percent:.0f}%] Transcripción: {preview}")

    def _on_transcription_complete(self, result: TranscriptionResult):
        self._result = result
        word_count = len(result.full_text.split())
        self._log(f"Transcripción completa: ~{word_count} palabras detectadas | Idioma: {result.language}")
        
        if self._is_cancelled:
            self._on_stage_error("__cancelled__")
            return
            
        self._start_translation()

    # ── Etapa 3: Traducción ──────────────────────────────────────────────────

    def _start_translation(self):
        self._emit_stage(Stage.TRANSLATING, "Traduciendo segmentos en paralelo...")
        self._emit_progress(0)
        
        # Hilo daemon para no congelar la lógica de callbacks
        threading.Thread(target=self._translate_segments_worker, daemon=True).start()

    def _translate_segments_worker(self):
        try:
            segments = self._result.segments
            total = len(segments)
            
            if total == 0:
                raise RuntimeError("No se detectó diálogo ni voz en el video.")
                
            self._log(f"Traduciendo {total} segmentos de diálogo de forma concurrente...")
            
            completed = 0
            
            def _translate_one(seg: Segment):
                nonlocal completed
                if self._is_cancelled:
                    return
                
                text = seg.text.strip()
                if text:
                    seg.translated_text = self._translator.translate_sync(
                        text, self._result.language, self._config.target_language
                    )
                else:
                    seg.translated_text = ""
                
                completed += 1
                self._emit_progress((completed / total) * 100)

            # Traducir segmentos en paralelo usando un ThreadPool para máxima rapidez
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(10, total)) as executor:
                list(executor.map(_translate_one, segments))

            if self._is_cancelled:
                self._on_stage_error("__cancelled__")
                return

            self._log("Traducción de todos los segmentos completada exitosamente.")
            self._start_voice_generation()
        except Exception as e:
            self._on_stage_error(str(e))

    # ── Etapa 4: Generación de Voz ───────────────────────────────────────────

    def _start_voice_generation(self):
        self._emit_stage(Stage.GENERATING_VOICE, "Generando voz sintética doblada...")
        self._emit_progress(0)
        
        threading.Thread(target=self._voice_generation_worker, daemon=True).start()

    def _voice_generation_worker(self):
        try:
            segments = self._result.segments
            self._temp_tts_dir = tempfile.mkdtemp(prefix="voxtranslate_tts_")
            
            tasks_data = []
            self._tts_paths = []
            
            for i, seg in enumerate(segments):
                tts_path = os.path.join(self._temp_tts_dir, f"tts_{i}.mp3")
                self._tts_paths.append(tts_path)
                
                # Fallback al texto original si no hay traducción
                text_to_speak = seg.translated_text or seg.text
                tasks_data.append((text_to_speak, tts_path))

            # Ejecutar TTS asíncrono y concurrente
            self._tts.generate_all(
                tasks_data,
                self._config.voice,
                on_progress=self._emit_progress,
                on_log=self._log
            )

            if self._is_cancelled:
                self._on_stage_error("__cancelled__")
                return

            self._start_synchronization()
        except Exception as e:
            self._on_stage_error(str(e))

    # ── Etapa 5: Sincronización Temporal ─────────────────────────────────────

    def _start_synchronization(self):
        self._emit_stage(Stage.SYNCHRONIZING, "Ajustando velocidades y silencios...")
        self._emit_progress(0)
        
        threading.Thread(target=self._synchronization_worker, daemon=True).start()

    def _synchronization_worker(self):
        try:
            # Obtener duración del video original usando ffprobe
            video_dur = get_audio_duration(self._video_path)
            self._dubbed_audio_path = os.path.join(self._temp_tts_dir, "dubbed_audio.wav")
            
            self._syncer.sync_and_merge(
                segments=self._result.segments,
                tts_files=self._tts_paths,
                video_duration=video_dur,
                output_audio_path=self._dubbed_audio_path,
                on_progress=self._emit_progress,
                on_log=self._log
            )

            if self._is_cancelled:
                self._on_stage_error("__cancelled__")
                return

            self._start_exporting()
        except Exception as e:
            self._on_stage_error(str(e))

    # ── Etapa 6: Exportación Final ───────────────────────────────────────────

    def _start_exporting(self):
        self._emit_stage(Stage.EXPORTING, "Fusión final de audio y video...")
        self._emit_progress(0)
        
        threading.Thread(target=self._exporting_worker, daemon=True).start()

    def _exporting_worker(self):
        try:
            output_dir = self._config.output_dir or str(Path.home() / "Downloads")
            os.makedirs(output_dir, exist_ok=True)
            
            # Nombre de salida descriptivo para evitar sobrescribir otros proyectos
            output_video_name = f"doblado_video_{self._config.target_language}.mp4"
            final_video_path = os.path.join(output_dir, output_video_name)
            
            self._exporter.merge_video_audio(
                video_path=self._video_path,
                audio_path=self._dubbed_audio_path,
                output_path=final_video_path,
                on_log=self._log
            )
            
            self._emit_progress(50)
            
            srt_path = None
            # Generar subtítulos si está configurado (instantáneo ya que usamos traducción pre-procesada)
            if self._config.generate_srt and self._result and self._result.segments:
                self._log("Generando subtítulos SRT en base a la traducción...")
                srt_content = generate_srt(
                    segments=self._result.segments,
                    target_lang=self._config.target_language,
                    source_lang=self._result.language,
                )
                srt_path = os.path.join(output_dir, f"subtitulos_{self._config.target_language}.srt")
                save_srt(srt_content, srt_path)
                self._log(f"Subtítulos guardados: {srt_path}")

            self._emit_progress(100)
            self._emit_stage(Stage.DONE, "¡Completado exitosamente!")
            
            # Limpieza inmediata de archivos temporales
            self._cleanup_temp_files()
            
            if self._callbacks and self._callbacks.on_complete:
                self._callbacks.on_complete(final_video_path, srt_path)

        except Exception as e:
            self._on_stage_error(str(e))

    # ── Manejo de errores y limpieza ─────────────────────────────────────────

    def _cleanup_temp_files(self):
        """Elimina todos los recursos temporales y de red creados para este proceso."""
        try:
            self._downloader.cleanup(self._video_path, self._audio_path)
            
            # Eliminar la carpeta temporal de clips de voz
            if self._temp_tts_dir and os.path.exists(self._temp_tts_dir):
                shutil.rmtree(self._temp_tts_dir, ignore_errors=True)
                
            self._log("Limpieza de archivos temporales finalizada.")
        except Exception as e:
            self._log(f"Advertencia en limpieza: {e}")

    def _on_stage_error(self, error: str):
        self._cleanup_temp_files()
        
        if error == "__cancelled__":
            self._emit_stage(Stage.CANCELLED, "Cancelado")
            self._log("Proceso cancelado por el usuario de manera segura.")
            return

        self._emit_stage(Stage.ERROR, "Error")
        self._log(f"ERROR EN EL PIPELINE: {error}")
        if self._callbacks and self._callbacks.on_error:
            self._callbacks.on_error(error)

    # ── Helpers de callbacks (thread-safe) ────────────────────────────────────

    def _emit_stage(self, stage: Stage, label: str):
        self._stage = stage
        if self._callbacks and self._callbacks.on_stage_change:
            self._callbacks.on_stage_change(stage, label)

    def _emit_progress(self, percent: float):
        if self._callbacks and self._callbacks.on_progress:
            self._callbacks.on_progress(percent)

    def _log(self, message: str):
        if self._callbacks and self._callbacks.on_log:
            self._callbacks.on_log(message)
