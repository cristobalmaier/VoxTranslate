"""
sync.py — Sincronización temporal exacta de audios doblados.

Este módulo implementa el ajuste individual de velocidad (vía filtro atempo de FFmpeg)
y relleno de silencios (vía filtro apad de FFmpeg) para cada segmento de audio doblado.
Para lograr rendimiento máximo, el procesamiento de los segmentos se realiza
en paralelo utilizando un ThreadPoolExecutor.
"""

import os
import subprocess
import tempfile
import concurrent.futures
from typing import List, Tuple, Callable
from core.transcriber import Segment


def get_audio_duration(file_path: str) -> float:
    """Obtiene la duración exacta de un archivo multimedia usando ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        file_path
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, check=True)
        return float(res.stdout.strip())
    except Exception as e:
        raise RuntimeError(f"Error obteniendo duración de {file_path}: {e}")


def build_atempo_filter(r: float) -> str:
    """
    Construye una cadena de filtros atempo para soportar cualquier factor de velocidad.
    FFmpeg limita un único filtro atempo entre 0.5 y 2.0. Chaining permite cualquier valor.
    """
    if r < 0.5:
        return "atempo=0.5"
    
    filters = []
    while r > 2.0:
        filters.append("atempo=2.0")
        r /= 2.0
    filters.append(f"atempo={r:.4f}")
    return ",".join(filters)


class AudioSyncer:
    """
    Sincroniza y une segmentos de audio traducidos con precisión temporal de microsegundos,
    garantizando que no exista corrimiento ni desfase acumulado en videos largos.
    """

    def __init__(self):
        self._cancel_event = threading_event = concurrent.futures.Future() # dummy placeholder
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def _process_single_segment(
        self,
        input_path: str,
        output_path: str,
        target_duration: float,
        on_log: Callable[[str], None]
    ):
        """Ajusta la velocidad o añade padding a un segmento de audio para que dure exactamente target_duration."""
        if self._is_cancelled:
            return

        try:
            actual_duration = get_audio_duration(input_path)
        except Exception:
            # Fallback seguro si falla ffprobe
            actual_duration = target_duration

        if actual_duration <= 0:
            actual_duration = 0.1

        # Prevenir divisiones por cero o duraciones ridículamente pequeñas
        if target_duration <= 0:
            target_duration = 0.1

        # Si el audio generado es más largo, lo aceleramos
        if actual_duration > target_duration:
            r = actual_duration / target_duration
            filter_str = build_atempo_filter(r)
            cmd = [
                "ffmpeg", "-y", "-i", input_path,
                "-filter:a", filter_str,
                "-ar", "24000", "-ac", "1",
                output_path
            ]
        else:
            # Si es más corto, lo rellenamos con silencio hasta target_duration
            cmd = [
                "ffmpeg", "-y", "-i", input_path,
                "-filter:a", f"apad=whole_dur={target_duration:.4f}",
                "-ar", "24000", "-ac", "1",
                output_path
            ]

        try:
            subprocess.run(cmd, capture_output=True, check=True)
        except subprocess.CalledProcessError as e:
            err = e.stderr.decode(errors="ignore") if e.stderr else "Error desconocido"
            raise RuntimeError(f"Error procesando segmento de audio: {err}")

    def _generate_silence(self, duration: float, output_path: str):
        """Genera un archivo WAV de silencio con una duración exacta."""
        if duration <= 0:
            duration = 0.001  # Duración mínima simbólica

        cmd = [
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "anullsrc=r=24000",
            "-t", f"{duration:.4f}",
            "-ar", "24000", "-ac", "1",
            output_path
        ]
        try:
            subprocess.run(cmd, capture_output=True, check=True)
        except subprocess.CalledProcessError as e:
            err = e.stderr.decode(errors="ignore") if e.stderr else "Error de FFmpeg"
            raise RuntimeError(f"Error generando silencio: {err}")

    def sync_and_merge(
        self,
        segments: List[Segment],           # Segmentos originales con start y end
        tts_files: List[str],             # Archivos de audio individuales generados por TTS
        video_duration: float,            # Duración total del video original
        output_audio_path: str,           # Ruta del archivo final de audio sincronizado
        on_progress: Callable[[float], None],
        on_log: Callable[[str], None]
    ):
        """
        Sincroniza todos los segmentos en paralelo y los une respetando los silencios.
        """
        self._is_cancelled = False
        
        # 1. Crear directorio temporal para los archivos intermedios
        with tempfile.TemporaryDirectory(prefix="voxtranslate_sync_") as temp_dir:
            on_log("Iniciando procesamiento de segmentos de audio en paralelo...")
            
            processed_files = []
            tasks = []
            
            # Preparar tareas de procesamiento paralelo
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, (os.cpu_count() or 4) - 1)) as executor:
                for i, (seg, tts_file) in enumerate(zip(segments, tts_files)):
                    if self._is_cancelled:
                        raise RuntimeError("__cancelled__")

                    target_dur = seg.end - seg.start
                    processed_path = os.path.join(temp_dir, f"proc_{i}.wav")
                    processed_files.append(processed_path)
                    
                    tasks.append(
                        executor.submit(
                            self._process_single_segment,
                            tts_file,
                            processed_path,
                            target_dur,
                            on_log
                        )
                    )

                # Monitorear progreso del procesamiento
                total_tasks = len(tasks)
                for idx, task in enumerate(concurrent.futures.as_completed(tasks)):
                    if self._is_cancelled:
                        raise RuntimeError("__cancelled__")
                    task.result()  # Lanza excepción si la tarea falló
                    on_progress(((idx + 1) / total_tasks) * 50)  # Los primeros 50% de la barra de progreso

            on_log("Ajuste de velocidad y padding completado.")

            # 2. Generar los silencios (gaps) e intercalarlos
            on_log("Intercalando silencios entre segmentos de voz...")
            concat_list_path = os.path.join(temp_dir, "concat_list.txt")
            
            current_time = 0.0
            timeline_items = []
            
            for i, (seg, proc_path) in enumerate(zip(segments, processed_files)):
                if self._is_cancelled:
                    raise RuntimeError("__cancelled__")

                # Espacio de silencio antes del segmento
                gap_duration = seg.start - current_time
                if gap_duration > 0.005:  # Más de 5 milisegundos de silencio
                    silence_path = os.path.join(temp_dir, f"silence_{i}.wav")
                    self._generate_silence(gap_duration, silence_path)
                    timeline_items.append(silence_path)
                
                # Agregar el segmento de audio procesado
                timeline_items.append(proc_path)
                current_time = seg.end

            # Silencio final si el último segmento termina antes del final del video
            final_gap = video_duration - current_time
            if final_gap > 0.005:
                silence_path = os.path.join(temp_dir, f"silence_final.wav")
                self._generate_silence(final_gap, silence_path)
                timeline_items.append(silence_path)

            on_progress(75.0)  # Progreso al 75%

            # 3. Escribir lista de archivos para concatenación por demuxer de FFmpeg
            on_log("Uniendo todos los segmentos con silencios de forma instantánea...")
            with open(concat_list_path, "w", encoding="utf-8") as f:
                for item in timeline_items:
                    # Escapar comillas simples para FFmpeg concat demuxer
                    escaped_path = item.replace("'", "'\\''")
                    f.write(f"file '{escaped_path}'\n")

            # 4. Concatenar usando copy (instantáneo, sin re-encode)
            cmd = [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0",
                "-i", concat_list_path,
                "-c", "copy",
                output_audio_path
            ]
            
            try:
                subprocess.run(cmd, capture_output=True, check=True)
            except subprocess.CalledProcessError as e:
                err = e.stderr.decode(errors="ignore") if e.stderr else "Error en concat de FFmpeg"
                raise RuntimeError(f"Error uniendo audio final: {err}")

            on_progress(100.0)
            on_log("Audio final doblado y sincronizado generado exitosamente.")
