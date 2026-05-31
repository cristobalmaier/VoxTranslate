"""
main.py — Punto de entrada de VoxTranslate.

Verifica dependencias antes de lanzar la UI para dar mensajes de error claros.
"""

import sys
import os


# Agregar el directorio raíz al path para imports relativos
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def check_dependencies():
    """Verifica que las dependencias críticas estén instaladas."""
    missing = []

    try:
        import faster_whisper
    except ImportError:
        missing.append("faster-whisper")

    try:
        import yt_dlp
    except ImportError:
        missing.append("yt-dlp")

    try:
        import deep_translator
    except ImportError:
        missing.append("deep-translator")

    if missing:
        print("❌ Dependencias faltantes. Instalá con:")
        print(f"   pip install {' '.join(missing)}")
        sys.exit(1)

    # Tkinter puede no estar disponible en algunas instalaciones mínimas
    try:
        import tkinter
    except ImportError:
        print("❌ Tkinter no está disponible.")
        print("   En Ubuntu/Debian: sudo apt install python3-tk")
        print("   En Windows/macOS: viene incluido con Python.")
        sys.exit(1)


if __name__ == "__main__":
    check_dependencies()
    from ui.app import main
    main()
