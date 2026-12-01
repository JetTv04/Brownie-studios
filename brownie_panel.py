from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk

APP_NAME = "Brownie Studio"
DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "Brownie Studio Proyectos"
VIDEO_TYPES = (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi")


def app_home() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = app_home()
PATHS_FILE = APP_DIR / "user_paths.json"
CONFIG_FILE = APP_DIR / "config.json"
ENV_FILE = APP_DIR / ".env"


def read_json(path: Path, fallback):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, type(fallback)) else fallback
    except (OSError, ValueError, TypeError):
        return fallback


def load_paths() -> dict:
    return read_json(PATHS_FILE, {})


def load_config() -> dict:
    return read_json(CONFIG_FILE, {})


def load_env_file() -> dict[str, str]:
    values = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


class Section(ctk.CTkFrame):
    """Panel plegable sencillo, con contenido persistente."""
    def __init__(self, master, title: str, *, expanded=True):
        super().__init__(master, corner_radius=10)
        self._expanded = expanded
        self.header = ctk.CTkButton(
            self, text=("▼  " if expanded else "▶  ") + title,
            anchor="w", fg_color="transparent", hover_color=("gray25", "gray25"),
            text_color=("gray10", "gray90"), command=self.toggle
        )
        self.header.pack(fill="x", padx=7, pady=(6, 2))
        self.body = ctk.CTkFrame(self, fg_color="transparent")
        if expanded:
            self.body.pack(fill="x", padx=10, pady=(2, 10))

    def toggle(self):
        self._expanded = not self._expanded
        label = self.header.cget("text")
        title = label[3:] if label.startswith(("▼  ", "▶  ")) else label
        self.header.configure(text=("▼  " if self._expanded else "▶  ") + title)
        if self._expanded:
            self.body.pack(fill="x", padx=10, pady=(2, 10))
        else:
            self.body.pack_forget()


class BrownieStudioApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1180x900")
        self.minsize(940, 700)
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        self.paths = load_paths()
        self.config_data = load_config()
        configured = os.environ.get("BROWNIE_OUTPUT_DIR") or self.paths.get("projects_dir")
        if not configured:
            configured = self.config_data.get("rutas", {}).get("base_dir") or str(DEFAULT_OUTPUT_DIR)
        self.output_dir = Path(configured).expanduser().resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.videos: list[Path] = []
        self.process = None
        self.vars: dict[str, tk.Variable] = {}
        self._build_ui()
        self._refresh_environment()
        self._log("Brownie Studio listo. Selecciona el material y configura la edición.")

    def var(self, key, default="", kind="str"):
        if key not in self.vars:
            cls = tk.BooleanVar if kind == "bool" else tk.StringVar
            self.vars[key] = cls(value=default)
        return self.vars[key]

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, padx=18, pady=(12, 4), sticky="ew")
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="BROWNIE STUDIO", font=("Segoe UI", 25, "bold"),
                     text_color="#E8D8C4").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(head, text="Edición asistida · Premiere Pro · Subtítulos · Shorts",
                     text_color="#AAAAAA").grid(row=1, column=0, sticky="w")

        top = ctk.CTkFrame(self)
        top.grid(row=1, column=0, padx=18, pady=5, sticky="ew")
        top.grid_columnconfigure(0, weight=1)
        self.output_label = ctk.CTkLabel(top, text="", anchor="w", justify="left")
        self.output_label.grid(row=0, column=0, padx=12, pady=8, sticky="w")
        ctk.CTkButton(top, text="Cambiar carpeta...", width=150,
                      command=self._choose_output_dir).grid(row=0, column=1, padx=8, pady=8)
        ctk.CTkButton(top, text="config.json", width=100, fg_color="#444444",
                      command=lambda: self._open_path(CONFIG_FILE)).grid(row=0, column=2, padx=5)
        ctk.CTkButton(top, text="Instalación", width=100, fg_color="#444444",
                      command=lambda: self._open_path(APP_DIR)).grid(row=0, column=3, padx=(5, 10))
        self.status_label = ctk.CTkLabel(top, text="Comprobando entorno...", anchor="w")
        self.status_label.grid(row=1, column=0, columnspan=4, padx=12, pady=(0, 8), sticky="ew")
        self._refresh_output_label()

        self.tabs = ctk.CTkTabview(self)
        self.tabs.grid(row=2, column=0, padx=18, pady=8, sticky="nsew")
        names = ["Edición", "Shorts y audio", "Subtítulos", "Iteración", "Configuración y registro"]
        for name in names:
            self.tabs.add(name)
        self._build_edit_tab(self.tabs.tab("Edición"))
        self._build_shorts_tab(self.tabs.tab("Shorts y audio"))
        self._build_subtitle_tab(self.tabs.tab("Subtítulos"))
        self._build_iteration_tab(self.tabs.tab("Iteración"))
        self._build_config_tab(self.tabs.tab("Configuración y registro"))

    def _section(self, parent, title, expanded=True):
        section = Section(parent, title, expanded=expanded)
        section.pack(fill="x", padx=8, pady=6)
        return section.body

    def _field(self, parent, label, key, default, width=130, kind="str"):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=4, pady=3)
        ctk.CTkLabel(row, text=label, width=210, anchor="w").pack(side="left")
        if kind == "bool":
            widget = ctk.CTkSwitch(row, text="", variable=self.var(key, default, "bool"))
        else:
            widget = ctk.CTkEntry(row, textvariable=self.var(key, default), width=width)
        widget.pack(side="left", padx=5)
        return widget

    def _choice(self, parent, label, key, options, default):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=4, pady=3)
        ctk.CTkLabel(row, text=label, width=210, anchor="w").pack(side="left")
        widget = ctk.CTkOptionMenu(row, values=options, variable=self.var(key, default))
        widget.pack(side="left", padx=5)
        return widget

    def _build_edit_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        source = self._section(tab, "Fuente de video y orden de edición")
        row = ctk.CTkFrame(source, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkButton(row, text="Elegir un video...", command=self._choose_one).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Elegir varios videos...", command=self._choose_many).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Elegir carpeta...", command=self._choose_video_folder).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Quitar selección", fg_color="#555555",
                      command=self._clear_videos).pack(side="left", padx=4)
        self.video_label = ctk.CTkLabel(source, text="Sin videos seleccionados", anchor="w", justify="left")
        self.video_label.pack(fill="x", padx=6, pady=5)
        self.metadata_label = ctk.CTkLabel(source, text="Metadatos: se consultan con FFprobe al seleccionar el video.",
                                           anchor="w", justify="left")
        self.metadata_label.pack(fill="x", padx=6, pady=2)
        self._field(source, "Orden en lenguaje natural", "order", "preparar video", 430)
        presets = ctk.CTkFrame(source, fg_color="transparent")
        presets.pack(fill="x", pady=5)
        for caption, order in [("Preparar", "prepara el video"), ("Cortar silencios", "corta silencios"),
                               ("Subtitular", "subtitula"), ("Shorts", "hazme 3 shorts dinámicos"),
                               ("Resumen", "haz un resumen gaming dinámico")]:
            ctk.CTkButton(presets, text=caption, width=115,
                          command=lambda v=order: self.var("order").set(v)).pack(side="left", padx=3)
        run = ctk.CTkFrame(source, fg_color="transparent")
        run.pack(fill="x", pady=6)
        self.run_button = ctk.CTkButton(run, text="▶  Ejecutar", width=160, height=38,
                                        fg_color="#6F4E37", hover_color="#5A3E2B",
                                        command=self._run_order)
        self.run_button.pack(side="left", padx=4)
        self._field(source, "Acción multipista", "multi_action", "resumen", 120)

        cuts = self._section(tab, "Cortes, ritmo y fades")
        self._field(cuts, "Margen de corte (ej. 0.25s)", "margin", "0.25s")
        self._field(cuts, "Umbral de silencio (ej. 4%)", "threshold", "4%")
        self._choice(cuts, "Ritmo", "pace", ["normal", "agresivo", "suave"], "normal")
        self._choice(cuts, "Perfil", "profile",
                     ["ninguno", "short_gaming", "gaming_dinamico", "podcast", "predica", "clip_limpio", "reel_vertical"],
                     "ninguno")
        self._field(cuts, "Generar fades", "fade", False, kind="bool")
        self._field(cuts, "Duración de fade (s)", "fade_duration", "0.25")
        self._field(cuts, "Generar video con fades", "fade_video", True, kind="bool")

    def _build_shorts_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        b = self._section(tab, "Shorts, formato y seguimiento")
        self._field(b, "Cantidad de shorts", "short_count", "3")
        self._field(b, "Duración objetivo (s)", "short_duration", "35")
        self._field(b, "Separación mínima (s)", "short_gap", "20")
        self._choice(b, "Formato", "format", ["original", "vertical", "vertical_blur"], "original")
        self._field(b, "Seguimiento activo", "tracking", False, kind="bool")
        self._choice(b, "Método", "tracking_method", ["auto", "cara", "movimiento", "centro"], "auto")
        self._field(b, "Zoom suave", "zoom", "1.08")
        layout = self._section(tab, "Layout / Facecam", expanded=False)
        self._choice(layout, "Diseño", "layout_mode", ["vertical_gameplay", "vertical_facecam"], "vertical_gameplay")
        self._field(layout, "Archivo de facecam", "facecam", "")
        self._choice(layout, "Posición", "facecam_position",
                     ["superior_derecha", "superior_izquierda", "inferior_derecha", "inferior_izquierda"], "superior_derecha")
        self._field(layout, "Ancho facecam", "facecam_width", "360")
        audio = self._section(tab, "Audio / Ducking", expanded=False)
        self._field(audio, "Normalización LUFS", "lufs", "-14")
        self._field(audio, "Crossfade (s)", "crossfade", "0.12")
        self._field(audio, "Ducking activo", "ducking", False, kind="bool")
        self._field(audio, "Umbral sidechain", "duck_threshold", "0.035")
        self._field(audio, "Ratio sidechain", "duck_ratio", "8")

    def _build_subtitle_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        b = self._section(tab, "Subtítulos")
        self._field(b, "Palabras por bloque", "words_per_block", "6")
        self._choice(b, "Estilo", "subtitle_style", ["normal", "dinamico", "limpio"], "normal")
        self._field(b, "Resaltar palabra activa", "highlight", True, kind="bool")
        self._field(b, "Exportar SRT editable", "export_srt", True, kind="bool")
        self._field(b, "Renderizar subtítulos quemados", "burn_subtitles", False, kind="bool")
        vocab = self._section(tab, "Vocabulario y muletillas", expanded=False)
        self._field(vocab, "Vocabulario (separado por comas)", "vocabulary", "")
        self._field(vocab, "Muletillas (separadas por comas)", "fillers", "")

    def _build_iteration_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        b = self._section(tab, "Iteración rápida sobre .session_state.json")
        self._field(b, "Número de short (1 = último)", "iteration_index", "1")
        self._field(b, "Nueva duración (s, opcional)", "iteration_duration", "")
        row = ctk.CTkFrame(b, fg_color="transparent")
        row.pack(fill="x", pady=5)
        for label, delta in [("Más largo (+10s)", "alarga el short"), ("Más corto (-10s)", "acorta el short")]:
            ctk.CTkButton(row, text=label, command=lambda d=delta: self._iteration(d)).pack(side="left", padx=4)
        self._choice(b, "Estilo de subtítulos", "iteration_style", ["sin_cambio", "normal", "dinamico", "limpio"], "sin_cambio")
        self._choice(b, "Seguimiento", "iteration_tracking", ["sin_cambio", "activo", "inactivo"], "sin_cambio")
        ctk.CTkButton(b, text="Aplicar cambios", command=self._apply_iteration).pack(anchor="w", padx=4, pady=8)

    def _build_config_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        cfg = self._section(tab, "Configuración clave de config.json", expanded=False)
        self._field(cfg, "FFmpeg", "cfg_ffmpeg", self.config_data.get("herramientas", {}).get("ffmpeg", "ffmpeg"), 280)
        self._field(cfg, "FFprobe", "cfg_ffprobe", self.config_data.get("herramientas", {}).get("ffprobe", "ffprobe"), 280)
        self._field(cfg, "Auto-Editor", "cfg_auto_editor", self.config_data.get("herramientas", {}).get("auto_editor", "auto-editor"), 280)
        self._field(cfg, "Python Whisper", "cfg_whisper_python",
                    " ".join(self.config_data.get("herramientas", {}).get("whisper_python", ["py", "-3.12"])), 280)
        self._field(cfg, "Modelo Whisper", "cfg_whisper_model", self.config_data.get("whisper", {}).get("modelo", "small"))
        self._field(cfg, "Idioma Whisper", "cfg_whisper_language", self.config_data.get("whisper", {}).get("idioma", "es"))
        row = ctk.CTkFrame(cfg, fg_color="transparent")
        row.pack(fill="x", pady=5)
        ctk.CTkButton(row, text="Guardar ajustes", command=self._save_config).pack(side="left", padx=4)
        ctk.CTkButton(row, text="Validar config.json", command=self._validate_config).pack(side="left", padx=4)
        log = self._section(tab, "Registro de actividad", expanded=True)
        self.console = ctk.CTkTextbox(log, height=240, font=("Consolas", 11), wrap="word")
        self.console.pack(fill="both", expand=True, padx=4, pady=4)
        ctk.CTkButton(log, text="Limpiar registro", fg_color="#555555",
                      command=lambda: self.console.delete("1.0", "end")).pack(anchor="e", padx=4, pady=4)

    def _refresh_output_label(self):
        self.output_label.configure(text=f"Carpeta de proyectos configurada: {self.output_dir}")

    def _save_paths(self):
        self.paths["projects_dir"] = str(self.output_dir)
        PATHS_FILE.write_text(json.dumps(self.paths, ensure_ascii=False, indent=2), encoding="utf-8")
        os.environ["BROWNIE_OUTPUT_DIR"] = str(self.output_dir)

    def _choose_output_dir(self):
        chosen = filedialog.askdirectory(title="Elige dónde guardar los proyectos", initialdir=str(self.output_dir))
        if not chosen:
            return
        try:
            self.output_dir = Path(chosen).expanduser().resolve()
            self.output_dir.mkdir(parents=True, exist_ok=True)
            self._save_paths()
            self._refresh_output_label()
            self._log(f"[OK] Carpeta de proyectos actualizada: {self.output_dir}")
        except OSError as exc:
            messagebox.showerror(APP_NAME, f"No se pudo usar esa carpeta:\n{exc}")

    def _open_path(self, path: Path):
        if not path.exists():
            messagebox.showwarning(APP_NAME, f"No existe: {path}")
            return
        try:
            if os.name == "nt":
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except OSError as exc:
            self._log(f"[ERROR] No se pudo abrir {path}: {exc}")

    def _engine_script(self):
        base = Path(getattr(sys, "_MEIPASS", APP_DIR)) if getattr(sys, "frozen", False) else APP_DIR
        engine = base / "ordenar.py"
        if not engine.is_file():
            raise FileNotFoundError(f"No se encontró el motor de Brownie: {engine}")
        return engine

    def _python_executable(self):
        configured = self.paths.get("python_exe")
        if configured and Path(configured).is_file():
            return [configured]
        if getattr(sys, "frozen", False):
            candidates = [APP_DIR / ".venv" / "Scripts" / "python.exe",
                          APP_DIR / ".venv" / "bin" / "python"]
            for candidate in candidates:
                if candidate.is_file():
                    return [str(candidate)]
        # En ejecución desde fuente, reutiliza exactamente el intérprete del panel.
        return [sys.executable]

    def _environment(self):
        env = os.environ.copy()
        env["BROWNIE_OUTPUT_DIR"] = str(self.output_dir)
        env["BROWNIE_USE_CURRENT_PYTHON"] = "1"
        prefixes = []
        for candidate in [APP_DIR / ".venv" / "Scripts", APP_DIR / ".venv" / "bin"]:
            if candidate.is_dir():
                prefixes.append(str(candidate))
        ffmpeg_dir = self.paths.get("ffmpeg_dir")
        if ffmpeg_dir and Path(ffmpeg_dir).is_dir():
            prefixes.append(str(ffmpeg_dir))
        if prefixes:
            env["PATH"] = os.pathsep.join(prefixes) + os.pathsep + env.get("PATH", "")
        for key, value in load_env_file().items():
            env.setdefault(key, value)
        return env

    def _refresh_environment(self):
        python = self._python_executable()[0]
        venv = "OK" if ".venv" in python.lower() or (APP_DIR / ".venv").exists() else "Python actual"
        ffmpeg = shutil.which(self.config_data.get("herramientas", {}).get("ffmpeg", "ffmpeg"))
        ffprobe = shutil.which(self.config_data.get("herramientas", {}).get("ffprobe", "ffprobe"))
        worker = (Path(getattr(sys, "_MEIPASS", APP_DIR)) / "whisper_worker.py").exists()
        token = bool(os.environ.get("HF_TOKEN") or load_env_file().get("HF_TOKEN"))
        state = (f"Python: {Path(python).name} ({venv})  ·  "
                 f"FFmpeg: {'OK' if ffmpeg else 'FALTA'}  ·  "
                 f"FFprobe: {'OK' if ffprobe else 'FALTA'}  ·  "
                 f"Whisper worker: {'OK' if worker else 'FALTA'}  ·  "
                 f"HF_TOKEN: {'configurado' if token else 'no configurado (opcional)'}")
        self.status_label.configure(text=state)

    def _probe(self, path: Path):
        ffprobe = self.config_data.get("herramientas", {}).get("ffprobe", "ffprobe")
        try:
            result = subprocess.run([ffprobe, "-v", "error", "-show_entries",
                                     "format=duration:stream=codec_type,width,height,r_frame_rate",
                                     "-of", "json", str(path)], capture_output=True, text=True, timeout=20)
            data = json.loads(result.stdout or "{}")
            streams = data.get("streams", [])
            video = next((x for x in streams if x.get("codec_type") == "video"), {})
            audio = any(x.get("codec_type") == "audio" for x in streams)
            fps = video.get("r_frame_rate", "?")
            return (f"{float(data.get('format', {}).get('duration', 0)):.1f}s · "
                    f"{video.get('width', '?')}×{video.get('height', '?')} · "
                    f"{fps} FPS · Audio: {'sí' if audio else 'no'}")
        except Exception as exc:
            return f"Metadatos no disponibles: {exc}"

    def _update_videos(self):
        self.video_label.configure(text="\n".join(str(x) for x in self.videos) if self.videos else "Sin videos seleccionados")
        if self.videos:
            self.metadata_label.configure(text=f"{self.videos[0].name}: {self._probe(self.videos[0])}")
        else:
            self.metadata_label.configure(text="Metadatos: sin fuente seleccionada.")

    def _choose_one(self):
        name = filedialog.askopenfilename(filetypes=[("Videos", "*.mp4 *.mkv *.mov *.webm *.m4v *.avi")])
        if name:
            self.videos = [Path(name).resolve()]
            self._update_videos()

    def _choose_many(self):
        names = filedialog.askopenfilenames(filetypes=[("Videos", "*.mp4 *.mkv *.mov *.webm *.m4v *.avi")])
        if names:
            self.videos = [Path(x).resolve() for x in names]
            self._update_videos()

    def _choose_video_folder(self):
        name = filedialog.askdirectory(title="Selecciona carpeta que contiene videos")
        if name:
            self.videos = sorted(p.resolve() for p in Path(name).iterdir()
                                 if p.is_file() and p.suffix.lower() in VIDEO_TYPES)
            self._update_videos()

    def _clear_videos(self):
        self.videos = []
        self._update_videos()

    def _save_config(self):
        cfg = load_config()
        cfg.setdefault("herramientas", {}).update({
            "ffmpeg": self.var("cfg_ffmpeg").get(),
            "ffprobe": self.var("cfg_ffprobe").get(),
            "auto_editor": self.var("cfg_auto_editor").get(),
            "whisper_python": self.var("cfg_whisper_python").get().split(),
        })
        cfg.setdefault("whisper", {}).update({
            "modelo": self.var("cfg_whisper_model").get(),
            "idioma": self.var("cfg_whisper_language").get(),
        })
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        self.config_data = cfg
        self._log(f"[OK] config.json guardado: {CONFIG_FILE}")
        self._refresh_environment()

    def _validate_config(self):
        self._save_config()
        engine = self._engine_script()
        command = self._python_executable() + [str(engine), "--validar-config"]
        result = subprocess.run(command, cwd=engine.parent, env=self._environment(), capture_output=True, text=True)
        self._log((result.stdout or "") + (result.stderr or ""))
        if result.returncode == 0:
            messagebox.showinfo(APP_NAME, "config.json válido.")
        else:
            messagebox.showerror(APP_NAME, "La validación falló. Consulta el registro.")

    def _compose_order(self):
        order = self.var("order", "prepara el video").get().strip()
        if not self.videos:
            raise ValueError("Selecciona al menos un video.")
        profile = self.var("profile", "ninguno").get()
        if profile != "ninguno":
            order += f" perfil {profile}"
        order += f" margen {self.var('margin','0.25s').get()} umbral {self.var('threshold','4%').get()}"
        pace = self.var("pace", "normal").get()
        if pace != "normal":
            order += " ritmo " + pace
        if self.var("fade", False, "bool").get():
            order += f" con fade de {self.var('fade_duration','0.25').get()}s"
        else:
            order += " sin fade"
        if "short" in order.lower() or "resumen" in order.lower():
            order += (f" {self.var('short_count','3').get()} shorts de "
                      f"{self.var('short_duration','35').get()}s formato {self.var('format','original').get()}")
        if self.var("tracking", False, "bool").get():
            order += " con seguimiento"
        else:
            order += " sin seguimiento"
        style = self.var("subtitle_style", "normal").get()
        order += f" subtítulos estilo {style}"
        if self.var("highlight", True, "bool").get():
            order += " resalta palabra activa"
        order += f" {self.var('words_per_block','6').get()} palabras por bloque"
        if len(self.videos) > 1:
            # CLI multipista real; no se incrustan múltiples rutas en una orden ambigua.
            return None
        return f'{order} "{self.videos[0]}"'

    def _run_order(self):
        if self.process and self.process.poll() is None:
            messagebox.showinfo(APP_NAME, "Ya hay un trabajo en ejecución.")
            return
        try:
            order = self._compose_order()
            if order is None:
                if self.var("multi_action", "resumen").get() != "resumen":
                    raise ValueError("La selección múltiple está soportada para resumen multipista.")
                engine = self._engine_script()
                command = self._python_executable() + [str(engine), "--resumir",
                    *[str(p) for p in self.videos], "--perfil-resumen", self.var("profile", "predica").get()
                    if self.var("profile", "ninguno").get() in ("gaming_dinamico", "short_gaming", "predica", "podcast")
                    else "predica"]
            else:
                engine = self._engine_script()
                command = self._python_executable() + [str(engine), order]
            self._save_config_from_controls()
            engine = self._engine_script()
            env = self._environment()
            self.run_button.configure(state="disabled", text="Ejecutando...")
            self._log(f"\n[INICIO] {' '.join(command)}")
        except Exception as exc:
            messagebox.showerror(APP_NAME, str(exc))
            return

        def worker():
            try:
                self.process = subprocess.Popen(command, cwd=str(engine.parent), env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                    encoding="utf-8", errors="replace", bufsize=1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                assert self.process.stdout is not None
                for line in self.process.stdout:
                    self.after(0, self._log, line.rstrip())
                code = self.process.wait()
                self.after(0, self._log, f"[FIN] código {code}")
            except Exception as exc:
                self.after(0, self._log, f"[ERROR] {exc}")
            finally:
                self.after(0, lambda: self.run_button.configure(state="normal", text="▶  Ejecutar"))
        threading.Thread(target=worker, daemon=True).start()

    def _save_config_from_controls(self):
        cfg = load_config()
        cfg.setdefault("cortes", {}).update({
            "margen": self.var("margin", "0.25s").get(),
            "umbral": self.var("threshold", "4%").get(),
            "fade": bool(self.var("fade", False, "bool").get()),
            "fade_duracion": self.var("fade_duration", "0.25").get() + "s",
            "generar_video_fade": bool(self.var("fade_video", True, "bool").get()),
        })
        cfg.setdefault("shorts", {}).update({
            "cantidad": int(self.var("short_count", "3").get()),
            "duracion": float(self.var("short_duration", "35").get()),
            "separacion_min": float(self.var("short_gap", "20").get()),
            "formato": self.var("format", "original").get(),
            "normalizar_lufs": float(self.var("lufs", "-14").get()),
            "crossfade_seg": float(self.var("crossfade", "0.12").get()),
            "exportar_quemado": bool(self.var("burn_subtitles", False, "bool").get()),
        })
        cfg.setdefault("seguimiento", {}).update({
            "activo": bool(self.var("tracking", False, "bool").get()),
            "metodo": self.var("tracking_method", "auto").get(),
        })
        cfg.setdefault("layout", {}).update({
            "modo": self.var("layout_mode", "vertical_gameplay").get(),
            "facecam": self.var("facecam", "").get() or None,
            "facecam_posicion": self.var("facecam_position", "superior_derecha").get(),
            "facecam_ancho": int(self.var("facecam_width", "360").get()),
            "zoom_suave": float(self.var("zoom", "1.08").get()),
        })
        cfg.setdefault("audio", {}).update({
            "ducking": bool(self.var("ducking", False, "bool").get()),
            "duck_threshold": float(self.var("duck_threshold", "0.035").get()),
            "duck_ratio": float(self.var("duck_ratio", "8").get()),
        })
        cfg.setdefault("subtitulos", {}).update({
            "palabras_por_bloque": int(self.var("words_per_block", "6").get()),
            "estilo": self.var("subtitle_style", "normal").get(),
        })
        cfg.setdefault("whisper", {}).update({
            "vocabulario": [x.strip() for x in self.var("vocabulary", "").get().split(",") if x.strip()],
            "muletillas": [x.strip() for x in self.var("fillers", "").get().split(",") if x.strip()],
        })
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        self.config_data = cfg

    def _iteration(self, phrase):
        idx = self.var("iteration_index", "1").get()
        self.var("order").set(f"{phrase} {idx}")
        self.tabs.set("Edición")
        self._log(f"[ITERACIÓN] Orden preparada: {self.var('order').get()}")

    def _apply_iteration(self):
        idx = self.var("iteration_index", "1").get()
        duration = self.var("iteration_duration", "").get().strip()
        style = self.var("iteration_style", "sin_cambio").get()
        tracking = self.var("iteration_tracking", "sin_cambio").get()
        phrase = f"cambia el short {idx}"
        if duration:
            phrase += f" a {duration}s"
        if style != "sin_cambio":
            phrase += f" subtítulos estilo {style}"
        if tracking != "sin_cambio":
            phrase += " con seguimiento" if tracking == "activo" else " sin seguimiento"
        self.var("order").set(phrase)
        self.tabs.set("Edición")
        self._log(f"[ITERACIÓN] Ejecutando: {phrase}")
        self._run_order()

    def _log(self, line):
        if hasattr(self, "console"):
            self.console.insert("end", str(line) + "\n")
            self.console.see("end")


if __name__ == "__main__":
    BrownieStudioApp().mainloop()
