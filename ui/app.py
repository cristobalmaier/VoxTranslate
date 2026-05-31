"""
app.py — Interfaz gráfica minimalista con Tkinter.

POR QUÉ TKINTER Y NO PYSIDE6/WXPYTHON:
- Tkinter viene incluido en Python: cero dependencias adicionales, 0ms de overhead de instalación.
- PySide6 es excelente pero pesa ~60MB+ de instalación. Para UI mínima no vale la pena.
- El objetivo es que la UI sea un wrapper delgado, no el foco del proyecto.

DISEÑO DE LA UI:
- Toda la lógica de negocio está en core/. La UI solo maneja eventos y actualiza widgets.
- Los callbacks del pipeline llegan desde hilos de trabajo. Usamos after(0, ...) de Tkinter
  para programar actualizaciones en el hilo principal (el único que puede tocar widgets).
- No usamos tkinter.messagebox.showinfo bloqueante durante el proceso (bloquea el hilo de UI).

THREAD SAFETY:
- NUNCA modificar widgets directamente desde hilos de trabajo.
- Siempre usar: self.after(0, lambda: widget.config(...))
"""

import os
import platform
import subprocess
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from core.pipeline import Pipeline, PipelineConfig, PipelineCallbacks, Stage
from core.transcriber import MODELS, DEFAULT_MODEL
from core.translator import LANGUAGES
from core.downloader import detect_platform


# ── Paleta de colores (monocromo, minimal) ────────────────────────────────
# Usamos solo tonos de gris para mantener un aspecto monocromático
BG           = "#0f0f0f"
BG_SECONDARY = "#1a1a1a"
FG           = "#efefef"
FG_DIM       = "#9a9a9a"
ACCENT       = "#bdbdbd"  # Gris claro (para énfasis sutil)
ACCENT_HOVER = "#dcdcdc"  # Hover sutil
SUCCESS      = "#bdbdbd"
ERROR_COLOR  = "#bdbdbd"
FONT_MONO    = ("DejaVu Sans Mono", "Courier New", "monospace")
FONT_UI      = ("Inter", "Segoe UI", "Arial")


class VideoTransApp(tk.Tk):
    """
    Ventana principal. Toda la lógica de layout y eventos.
    
    Patrón: la UI es reactiva a los eventos del pipeline.
    Nunca llama a blocking code directamente.
    """

    def __init__(self):
        super().__init__()

        # ── Configuración de la ventana ─────────────────────────────────────
        self.title("VoxTranslate — Traductor y Doblador de Video")
        self.geometry("700x580")
        self.minsize(600, 500)
        self.configure(bg=BG)
        self.resizable(True, True)

        # ── Estado ──────────────────────────────────────────────────────────
        self._pipeline = Pipeline()
        self._output_path: str = ""
        self._srt_path: str = ""
        self._running = False
        self._voice_mapping = {}

        # ── Estilos ttk ─────────────────────────────────────────────────────
        self._setup_styles()

        # ── Layout ──────────────────────────────────────────────────────────
        self._build_ui()

        # Cargar voces iniciales para el idioma seleccionado por defecto
        self._on_lang_change()

        # Interceptar cierre para cancelar procesos en curso
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ── Setup ────────────────────────────────────────────────────────────────

    def _setup_styles(self):
        style = ttk.Style(self)
        style.theme_use("clam")

        style.configure(".",
            background=BG,
            foreground=FG,
            fieldbackground=BG_SECONDARY,
            troughcolor=BG_SECONDARY,
            selectbackground=ACCENT,
            selectforeground=BG,
            font=(FONT_UI[0], 10),
        )
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("Dim.TLabel", background=BG, foreground=FG_DIM, font=(FONT_UI[0], 9))
        style.configure("TEntry", fieldbackground=BG_SECONDARY, foreground=FG, insertcolor=FG)
        style.configure("TCombobox",
            fieldbackground=BG_SECONDARY,
            background=BG_SECONDARY,
            foreground=FG,
            arrowcolor=ACCENT,
        )
        style.map("TCombobox", fieldbackground=[("readonly", BG_SECONDARY)])
        # Botones planos y monocromáticos
        style.configure("Accent.TButton",
            background=BG_SECONDARY,
            foreground=FG,
            relief="flat",
            borderwidth=0,
            font=(FONT_UI[0], 10),
            padding=(8, 6),
        )
        style.map("Accent.TButton",
            background=[("active", ACCENT_HOVER), ("disabled", "#111")],
            foreground=[("disabled", FG_DIM)],
        )
        style.configure("Cancel.TButton",
            background=BG_SECONDARY,
            foreground=FG,
            relief="flat",
            borderwidth=0,
            padding=(8, 6),
        )
        style.map("Cancel.TButton", background=[("active", BG_SECONDARY)])
        style.configure("TProgressbar",
            troughcolor=BG_SECONDARY,
            background=ACCENT,
            thickness=8,
        )

    def _build_ui(self):
        pad = {"padx": 16, "pady": 6}

        # ── Título ────────────────────────────────────────────────────────
        header = tk.Frame(self, bg=BG)
        header.pack(fill="x", padx=16, pady=(16, 8))

        tk.Label(header, text="VoxTranslate", font=(FONT_UI[0], 18, "bold"),
             bg=BG, fg=FG).pack(side="left")

        ttk.Separator(self, orient="horizontal").pack(fill="x", padx=16, pady=4)

        # ── URL ───────────────────────────────────────────────────────────
        url_frame = tk.Frame(self, bg=BG)
        url_frame.pack(fill="x", **pad)

        ttk.Label(url_frame, text="URL del video").pack(anchor="w")

        url_inner = tk.Frame(url_frame, bg=BG)
        url_inner.pack(fill="x", pady=(2, 0))

        self._url_var = tk.StringVar()
        self._url_var.trace_add("write", self._on_url_change)
        self._url_entry = ttk.Entry(url_inner, textvariable=self._url_var, font=(FONT_UI[0], 11))
        self._url_entry.pack(side="left", fill="x", expand=True)

        self._platform_label = ttk.Label(url_inner, text="", style="Dim.TLabel")
        self._platform_label.pack(side="left", padx=(8, 0))

        # ── Configuración (fila) ──────────────────────────────────────────
        config_frame = tk.Frame(self, bg=BG)
        config_frame.pack(fill="x", **pad)

        # Idioma destino
        lang_col = tk.Frame(config_frame, bg=BG)
        lang_col.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Label(lang_col, text="Idioma destino").pack(anchor="w")
        self._lang_var = tk.StringVar(value="Español")
        self._lang_combo = ttk.Combobox(lang_col, textvariable=self._lang_var,
                                   values=list(LANGUAGES.keys()), state="readonly",
                                   font=(FONT_UI[0], 10))
        self._lang_combo.pack(fill="x", pady=(2, 0))
        self._lang_combo.bind("<<ComboboxSelected>>", self._on_lang_change)

        # Voz de Doblaje
        voice_col = tk.Frame(config_frame, bg=BG)
        voice_col.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Label(voice_col, text="Voz de doblaje").pack(anchor="w")
        self._voice_var = tk.StringVar()
        self._voice_combo = ttk.Combobox(voice_col, textvariable=self._voice_var,
                                    state="readonly", font=(FONT_UI[0], 10))
        self._voice_combo.pack(fill="x", pady=(2, 0))

        # Modelo Whisper
        model_col = tk.Frame(config_frame, bg=BG)
        model_col.pack(side="left", fill="x", expand=True)
        ttk.Label(model_col, text="Modelo Whisper").pack(anchor="w")
        self._model_var = tk.StringVar(value="small")
        model_combo = ttk.Combobox(model_col, textvariable=self._model_var,
                                    values=list(MODELS.keys()), state="readonly",
                                    font=(FONT_UI[0], 10))
        model_combo.pack(fill="x", pady=(2, 0))

        # ── Opciones ──────────────────────────────────────────────────────
        opts_frame = tk.Frame(self, bg=BG)
        opts_frame.pack(fill="x", padx=16, pady=(0, 4))

        self._srt_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts_frame, text="Generar subtítulos",
                variable=self._srt_var).pack(side="left")

        # Selector de carpeta de salida
        output_col = tk.Frame(opts_frame, bg=BG)
        output_col.pack(side="right")
        ttk.Label(output_col, text="Guardar en:", style="Dim.TLabel").pack(side="left")
        self._output_dir_var = tk.StringVar(value=str(os.path.expanduser("~/Downloads")))
        ttk.Button(output_col, text="▩ Cambiar",
               command=self._pick_output_dir).pack(side="left", padx=(4, 0))

        # ── Botones principales ────────────────────────────────────────────
        btn_frame = tk.Frame(self, bg=BG)
        btn_frame.pack(fill="x", padx=16, pady=8)

        self._translate_btn = ttk.Button(btn_frame, text="▸ Traducir",
                          style="Accent.TButton",
                          command=self._start_pipeline)
        self._translate_btn.pack(side="left")

        self._cancel_btn = ttk.Button(btn_frame, text="✕ Cancelar",
                                       style="Cancel.TButton",
                                       command=self._cancel_pipeline,
                                       state="disabled")
        self._cancel_btn.pack(side="left", padx=(8, 0))

        self._open_btn = ttk.Button(btn_frame, text="⤓ Abrir resultado",
                                     command=self._open_result,
                                     state="disabled")
        self._open_btn.pack(side="right")

        # ── Progreso ──────────────────────────────────────────────────────
        progress_frame = tk.Frame(self, bg=BG)
        progress_frame.pack(fill="x", padx=16, pady=(0, 4))

        self._stage_label = ttk.Label(progress_frame, text="Listo", style="Dim.TLabel")
        self._stage_label.pack(anchor="w")

        self._progress_var = tk.DoubleVar(value=0)
        self._progress = ttk.Progressbar(progress_frame, variable=self._progress_var,
                                          maximum=100, mode="determinate")
        self._progress.pack(fill="x", pady=(2, 0))

        # ── Log ────────────────────────────────────────────────────────────
        log_frame = tk.Frame(self, bg=BG)
        log_frame.pack(fill="both", expand=True, padx=16, pady=(4, 16))

        ttk.Label(log_frame, text="Log", style="Dim.TLabel").pack(anchor="w")

        text_container = tk.Frame(log_frame, bg=BG_SECONDARY, bd=1, relief="flat")
        text_container.pack(fill="both", expand=True, pady=(2, 0))

        self._log_text = tk.Text(text_container,
                                  font=(FONT_MONO[0], 9),
                                  bg=BG_SECONDARY, fg=FG_DIM,
                                  insertbackground=FG,
                                  wrap="word",
                                  relief="flat",
                                  state="disabled",
                                  height=10)
        scrollbar = ttk.Scrollbar(text_container, command=self._log_text.yview)
        self._log_text.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self._log_text.pack(fill="both", expand=True, padx=4, pady=4)

        # Tags de color para el log
        # Log tags remain monochrome; emphasis via bold and dim
        self._log_text.tag_config("error", foreground=FG, font=(FONT_MONO[0], 9, "bold"))
        self._log_text.tag_config("success", foreground=FG, font=(FONT_MONO[0], 9))
        self._log_text.tag_config("accent", foreground=FG, font=(FONT_MONO[0], 9, "italic"))

        # Atajos de teclado
        self.bind("<Return>", lambda e: self._start_pipeline() if not self._running else None)
        self.bind("<Escape>", lambda e: self._cancel_pipeline())
        self._url_entry.bind("<Control-a>", lambda e: (self._url_entry.select_range(0, "end"), "break"))

    # ── Eventos de UI ────────────────────────────────────────────────────────

    def _on_url_change(self, *args):
        url = self._url_var.get().strip()
        if url:
            platform = detect_platform(url)
            self._platform_label.configure(text=f"[{platform}]")
        else:
            self._platform_label.configure(text="")

    def _on_lang_change(self, event=None):
        from core.tts import get_voices_for_lang
        target_lang_name = self._lang_var.get()
        target_lang_code = LANGUAGES.get(target_lang_name, "es")
        
        voices = get_voices_for_lang(target_lang_code)
        if voices:
            self._voice_combo.configure(values=[v[0] for v in voices])
            self._voice_var.set(voices[0][0])
            self._voice_mapping = {v[0]: v[1] for v in voices}
        else:
            self._voice_combo.configure(values=[])
            self._voice_var.set("")
            self._voice_mapping = {}

    def _pick_output_dir(self):
        d = filedialog.askdirectory(initialdir=self._output_dir_var.get())
        if d:
            self._output_dir_var.set(d)

    def _start_pipeline(self):
        url = self._url_var.get().strip()
        if not url:
            messagebox.showwarning("URL requerida", "Por favor pegá la URL del video.")
            self._url_entry.focus()
            return

        if not url.startswith(("http://", "https://")):
            messagebox.showwarning("URL inválida", "La URL debe comenzar con http:// o https://")
            return

        self._running = True
        self._output_path = ""
        self._srt_path = ""

        self._translate_btn.configure(state="disabled")
        self._cancel_btn.configure(state="normal")
        self._open_btn.configure(state="disabled")
        self._progress_var.set(0)
        self._clear_log()

        target_lang_name = self._lang_var.get()
        target_lang_code = LANGUAGES.get(target_lang_name, "es")
        
        selected_voice_name = self._voice_var.get()
        voice_code = self._voice_mapping.get(selected_voice_name, "es-ES-AlvaroNeural")

        config = PipelineConfig(
            url=url,
            target_language=target_lang_code,
            voice=voice_code,
            whisper_model=self._model_var.get(),
            output_dir=self._output_dir_var.get(),
            generate_srt=self._srt_var.get(),
        )

        callbacks = PipelineCallbacks(
            on_stage_change=self._on_stage_change,
            on_progress=self._on_progress,
            on_log=self._on_log,
            on_complete=self._on_complete,
            on_error=self._on_error,
        )

        self._pipeline.run(config, callbacks)

    def _cancel_pipeline(self):
        if self._running:
            self._pipeline.cancel()
            self._cancel_btn.configure(state="disabled")

    def _open_result(self):
        if self._output_path and os.path.exists(self._output_path):
            _open_file(self._output_path)

    # ── Callbacks del pipeline (llegan desde hilos de trabajo) ───────────────
    # CRÍTICO: usar self.after(0, ...) para actualizar widgets en el hilo principal.

    def _on_stage_change(self, stage: Stage, label: str):
        self.after(0, lambda: self._stage_label.configure(text=label))

        if stage in (Stage.DONE, Stage.ERROR, Stage.CANCELLED):
            self.after(0, self._reset_buttons)

    def _on_progress(self, percent: float):
        self.after(0, lambda: self._progress_var.set(percent))

    def _on_log(self, message: str):
        def _update():
            tag = ""
            if "error" in message.lower() or "ERROR" in message:
                tag = "error"
            elif "completa" in message.lower() or "guardado" in message.lower() or "✓" in message:
                tag = "success"
            elif "modelo" in message.lower() or "detectado" in message.lower():
                tag = "accent"

            self._log_text.configure(state="normal")
            self._log_text.insert("end", f"▸ {message}\n", tag)
            self._log_text.see("end")
            self._log_text.configure(state="disabled")

        self.after(0, _update)

    def _on_complete(self, output_path: str, srt_path: str | None):
        self._output_path = output_path
        self._srt_path = srt_path or ""

        def _update():
            self._open_btn.configure(state="normal")
            self._stage_label.configure(text="✓ Completado")

        self.after(0, _update)

    def _on_error(self, error: str):
        def _update():
            self._stage_label.configure(text=f"Error")
            self._on_log(f"Error: {error}")

        self.after(0, _update)

    # ── Helpers ──────────────────────────────────────────────────────────────

    def _reset_buttons(self):
        self._running = False
        self._translate_btn.configure(state="normal")
        self._cancel_btn.configure(state="disabled")

    def _clear_log(self):
        self._log_text.configure(state="normal")
        self._log_text.delete("1.0", "end")
        self._log_text.configure(state="disabled")

    def _on_close(self):
        self._pipeline.cancel()
        self.destroy()


# ── Utilidades de plataforma ──────────────────────────────────────────────────

def _open_file(path: str):
    """Abre el archivo con el programa predeterminado del sistema."""
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(path)
        elif system == "Darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass


# ── Punto de entrada ─────────────────────────────────────────────────────────

def main():
    app = VideoTransApp()
    app.mainloop()


if __name__ == "__main__":
    main()
