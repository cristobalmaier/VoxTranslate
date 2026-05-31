"""
downloader.py — Descarga de video y extracción de audio optimizada con yt-dlp y FFmpeg.

DECISIONES DE RENDIMIENTO:
- Se descarga el video limitando la resolución a un máximo de 720p. Esto ahorra 80%+ de ancho de banda y tiempo de descarga
  en comparación con resoluciones 1080p o 4K, y reduce significativamente el uso de memoria en el procesamiento de video.
- Se busca preferentemente un stream unificado de MP4 para evitar la lenta operación de unión de streams de video y audio.
- Se extrae el audio de forma instantánea en un formato WAV de 24kHz mono listo para Whisper, optimizando decodificación posterior.
- quiet=True + noprogress: evitamos overhead de I/O en stdout desde el hilo de descarga.
"""

import os
import re
import tempfile
import threading
import subprocess
from pathlib import Path
import yt_dlp

# Plataformas reconocidas para detección rápida (sin regex pesados)
PLATFORM_PATTERNS = {
    "YouTube":    ["youtube.com", "youtu.be"],
    "Twitter/X":  ["twitter.com", "x.com"],
    "Instagram":  ["instagram.com"],
    "TikTok":     ["tiktok.com"],
    "Facebook":   ["facebook.com", "fb.watch"],
    "Twitch":     ["twitch.tv"],
    "Vimeo":      ["vimeo.com"],
    "SoundCloud": ["soundcloud.com"],
}


def detect_platform(url: str) -> str:
    """Detección O(n) simple sin regex. Suficientemente rápido para una URL."""
    url_lower = url.lower()
    for platform, patterns in PLATFORM_PATTERNS.items():
        if any(p in url_lower for p in patterns):
            return platform
    return "Desconocida"


def _build_ydl_opts(output_path: str, progress_hook) -> dict:
    """
    Construye opciones de yt-dlp orientadas a la velocidad de descarga y compatibilidad.

    format: preferimos un stream de video MP4 pre-fusionado de 720p o menor
    para evitar el overhead de fusionar pistas de audio y video separadas con FFmpeg tras la descarga.
    """
    return {
        # ── Video + Audio unificados limitados a 720p ───────────────────────
        "format": "best[height<=720][ext=mp4]/best[height<=720]/best",
        # ── Salida ──────────────────────────────────────────────────────────
        "outtmpl": output_path,
        # ── Silencio (evita overhead de print en hilo de descarga) ──────────
        "quiet": True,
        "noprogress": False,           # Necesitamos el hook de progreso
        "progress_hooks": [progress_hook] if progress_hook else [],
        # ── Rendimiento de red ───────────────────────────────────────────────
        "concurrent_fragment_downloads": 4,   # Descarga de fragmentos en paralelo (HLS/DASH)
        "buffersize": 1024 * 64,              # 64KB buffer — reduce syscalls
        "http_chunk_size": 1024 * 1024 * 10, # Chunks de 10MB para reducir overhead HTTP
        # ── Miscelánea ──────────────────────────────────────────────────────
        "noplaylist": True,            # No descargar playlists completas por accidente
        "geo_bypass": True,            # Evitar bloqueos geográficos transparentemente
    }


class VideoDownloader:
    """
    Descarga el video de forma no bloqueante usando un hilo daemon,
    y extrae el audio de forma instantánea usando FFmpeg.
    """

    def __init__(self):
        self._cancel_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._temp_dir: str | None = None

    def download(
        self,
        url: str,
        on_progress,   # callback(percent: float, speed: str, eta: str)
        on_complete,   # callback(video_path: str, audio_path: str)
        on_error,      # callback(error: str)
    ):
        """Inicia la descarga y extracción en un hilo daemon (no bloquea la UI)."""
        self._cancel_event.clear()
        self._thread = threading.Thread(
            target=self._download_worker,
            args=(url, on_progress, on_complete, on_error),
            daemon=True,
            name="VideoDownloader",
        )
        self._thread.start()

    def _extract_audio(self, video_path: str, audio_path: str):
        """Extrae el audio a WAV mono de 24kHz de forma extremadamente rápida."""
        cmd = [
            "ffmpeg", "-y", "-i", video_path,
            "-vn", "-acodec", "pcm_s16le",
            "-ar", "24000", "-ac", "1",
            audio_path
        ]
        try:
            subprocess.run(cmd, capture_output=True, check=True)
        except subprocess.CalledProcessError as e:
            err = e.stderr.decode(errors="ignore") if e.stderr else "Error en FFmpeg"
            raise RuntimeError(f"Error extrayendo audio del video: {err}")

    def _download_worker(self, url, on_progress, on_complete, on_error):
        try:
            self._temp_dir = tempfile.mkdtemp(prefix="voxtranslate_")
            # Dejamos que yt-dlp determine la extensión pero el nombre base es video
            output_template = os.path.join(self._temp_dir, "video.%(ext)s")

            def progress_hook(d):
                if self._cancel_event.is_set():
                    raise yt_dlp.utils.DownloadCancelled("Cancelado por usuario")

                if d["status"] == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate", 0)
                    downloaded = d.get("downloaded_bytes", 0)
                    percent = (downloaded / total * 100) if total else 0

                    speed_raw = d.get("speed", 0) or 0
                    speed = f"{speed_raw / 1024 / 1024:.1f} MB/s" if speed_raw > 1024 * 1024 else f"{speed_raw / 1024:.0f} KB/s"
                    eta = d.get("eta", 0) or 0
                    on_progress(percent, speed, f"{eta}s")

            opts = _build_ydl_opts(output_template, progress_hook)

            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                video_file = self._find_video_file(self._temp_dir)
                
                if video_file:
                    audio_file = os.path.join(self._temp_dir, "extracted_audio.wav")
                    # Extraer el audio usando FFmpeg
                    on_progress(99.0, "0 KB/s", "Extrayendo audio...")
                    self._extract_audio(video_file, audio_file)
                    
                    on_complete(video_file, audio_file)
                else:
                    on_error("No se encontró el archivo de video descargado.")

        except yt_dlp.utils.DownloadCancelled:
            on_error("__cancelled__")
        except Exception as e:
            on_error(str(e))

    def _find_video_file(self, directory: str) -> str | None:
        """Busca el primer archivo de video en el directorio temporal."""
        video_exts = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv"}
        for f in Path(directory).iterdir():
            if f.suffix.lower() in video_exts:
                return str(f)
        return None

    def cancel(self):
        """Señaliza cancelación."""
        self._cancel_event.set()

    def cleanup(self, video_path: str, audio_path: str):
        """Elimina los archivos temporales de forma segura."""
        try:
            if video_path and os.path.exists(video_path):
                os.remove(video_path)
            if audio_path and os.path.exists(audio_path):
                os.remove(audio_path)
            if self._temp_dir and os.path.exists(self._temp_dir):
                # Eliminar cualquier otro archivo residual en la carpeta temporal
                for f in Path(self._temp_dir).iterdir():
                    try:
                        os.remove(f)
                    except OSError:
                        pass
                os.rmdir(self._temp_dir)
        except OSError:
            pass
