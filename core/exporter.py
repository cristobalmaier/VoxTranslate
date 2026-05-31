"""
exporter.py — Fusión ultra-rápida de video y audio traducido con FFmpeg.

DECISIÓN DE RENDIMIENTO CRÍTICA:
- Se utiliza el codificador de copia de video `-c:v copy` para transferir directamente
  los frames de video originales al archivo final sin decodificar ni re-codificar.
  Esto reduce el tiempo de renderizado de horas a menos de 1 segundo (velocidad instantánea),
  además de conservar la calidad del video original al 100% y utilizar 0% de CPU/GPU para video.
- Solo la pista de audio traducida se codifica en formato AAC (códec de alta compatibilidad).
"""

import subprocess
from typing import Callable


class VideoExporter:
    """
    Fusiona la pista de video original con el audio doblado
    para exportar un MP4 final reproducible en cualquier dispositivo.
    """

    def merge_video_audio(
        self,
        video_path: str,
        audio_path: str,
        output_path: str,
        on_log: Callable[[str], None]
    ):
        """
        Fusiona el video original y el audio sincronizado de forma instantánea.
        """
        on_log("Fusionando pista de video original con el nuevo audio doblado...")

        # -map 0:v toma el canal de video del primer input (video original)
        # -map 1:a toma el canal de audio del segundo input (audio doblado)
        # -c:v copy realiza un remux de video sin re-codificación (0s de overhead)
        # -c:a aac codifica el audio sincronizado en formato AAC universal
        # -shortest asegura que termine si hay una pequeña diferencia de duración
        cmd = [
            "ffmpeg", "-y",
            "-i", video_path,
            "-i", audio_path,
            "-map", "0:v",
            "-map", "1:a",
            "-c:v", "copy",
            "-c:a", "aac",
            "-shortest",
            output_path
        ]

        try:
            res = subprocess.run(cmd, capture_output=True, check=True)
            on_log(f"¡Video exportado exitosamente!: {output_path}")
        except subprocess.CalledProcessError as e:
            err = e.stderr.decode(errors="ignore") if e.stderr else "Error en FFmpeg"
            raise RuntimeError(f"Error exportando el video doblado: {err}")
