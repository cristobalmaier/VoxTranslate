import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core.pipeline import Pipeline, PipelineConfig, PipelineCallbacks, Stage

def on_stage_change(stage, label):
    print(f"[STAGE] {stage.name}: {label}")

def on_progress(percent):
    print(f"[PROGRESS] {percent:.1f}%")

def on_log(message):
    print(f"[LOG] {message}")

def on_complete(output_path, srt_path):
    print(f"\n[✓ COMPLETE] Output video: {output_path}, SRT: {srt_path}")
    sys.exit(0)

def on_error(error):
    print(f"\n[✗ ERROR] {error}")
    sys.exit(1)

if __name__ == "__main__":
    # Usamos un video corto de prueba de YouTube (10 segundos)
    # Título: "10 Second Timer"
    url = "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerBlazes.mp4"
    
    p = Pipeline()
    config = PipelineConfig(
        url=url,
        target_language="es",
        voice="es-ES-AlvaroNeural",
        whisper_model="tiny",  # tiny es ultra-rápido para pruebas
        output_dir=".",
        generate_srt=True
    )
    callbacks = PipelineCallbacks(
        on_stage_change=on_stage_change,
        on_progress=on_progress,
        on_log=on_log,
        on_complete=on_complete,
        on_error=on_error
    )
    
    print(f"Iniciando pipeline de prueba con URL: {url}...")
    p.run(config, callbacks)
    
    # Mantener el hilo principal vivo mientras corre el pipeline en hilos daemon
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        p.cancel()
        print("Prueba cancelada por el usuario.")
