from __future__ import annotations
import json, os, shutil, subprocess, sys, tempfile, threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
import customtkinter as ctk

APP_NAME = "Brownie Studio"
DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "Brownie Studio Proyectos"
VIDEO_TYPES = (".mp4", ".mkv", ".mov", ".webm", ".m4v", ".avi")

def app_home() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent

APP_DIR = app_home()
PATHS_FILE = APP_DIR / "user_paths.json"
CONFIG_FILE = APP_DIR / "config.json"
ENV_FILE = APP_DIR / ".env"

def read_json(path: Path, fallback):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, type(fallback)) else fallback
    except (OSError, ValueError, TypeError):
        return fallback


def write_json_safely(path: Path, data):
    """Guarda JSON atómicamente y conserva respaldo antes de reemplazarlo."""
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        backup = path.with_suffix(path.suffix + ".bak")
        if backup.exists():
            n = 1
            while path.with_suffix(path.suffix + f".bak.{n}").exists():
                n += 1
            backup = path.with_suffix(path.suffix + f".bak.{n}")
        shutil.copy2(path, backup)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

def load_env_file():
    result = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                result[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return result

class BrownieStudioApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        self.title(APP_NAME)
        self.geometry("1240x820")
        self.minsize(980, 620)

        self.paths = read_json(PATHS_FILE, {})
        self.config_data = read_json(CONFIG_FILE, {})
        configured = (
            os.environ.get("BROWNIE_OUTPUT_DIR")
            or self.paths.get("projects_dir")
            or self.config_data.get("rutas", {}).get("base_dir")
            or str(DEFAULT_OUTPUT_DIR)
        )
        self.output_dir = Path(configured).expanduser().resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.videos = []
        self.process = None
        self.process_lock = threading.Lock()
        self.vars = {}
        self.task_file = None
        self.iteration_state_dir = None
        self.scroll_canvases = {}

        self._build_ui()
        self._bind_global_mousewheel()
        self._refresh_environment()
        self._refresh_iteration_choices()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._log("Brownie Studio listo. Configura la automatización con controles visuales.")

    def var(self, key, default="", kind="str"):
        if key not in self.vars:
            self.vars[key] = (tk.BooleanVar if kind == "bool" else tk.StringVar)(value=default)
        return self.vars[key]

    def _field(self, parent, label, key, default, width=120, kind="str", label_width=210):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=4, pady=3)
        ctk.CTkLabel(row, text=label, width=label_width, anchor="w").pack(side="left")
        w = (
            ctk.CTkCheckBox(row, text="Activado", variable=self.var(key, default, "bool"))
            if kind == "bool"
            else ctk.CTkEntry(row, textvariable=self.var(key, default), width=width)
        )
        w.pack(side="left", padx=5)
        return w

    def _choice(self, parent, label, key, options, default, label_width=210, menu_width=220):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=4, pady=3)
        ctk.CTkLabel(row, text=label, width=label_width, anchor="w").pack(side="left")
        w = ctk.CTkOptionMenu(row, values=options, variable=self.var(key, default), width=menu_width)
        w.pack(side="left", padx=5)
        return w

    def _section(self, parent, title):
        frame = ctk.CTkFrame(parent, corner_radius=10)
        frame.pack(fill="x", padx=6, pady=6)
        ctk.CTkLabel(frame, text=title, font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=12, pady=(9, 4))
        body = ctk.CTkFrame(frame, fg_color="transparent")
        body.pack(fill="x", padx=8, pady=(0, 8))
        return body

    def _make_scrollable_tab(self, tab_name):
        tab = self.tabs.tab(tab_name)
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)

        canvas = tk.Canvas(tab, bg="#212121", highlightthickness=0, bd=0)
        scrollbar = ctk.CTkScrollbar(tab, orientation="vertical", command=canvas.yview)
        inner = ctk.CTkFrame(canvas, fg_color="transparent")

        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)

        def _on_inner_configure(event):
            canvas.configure(scrollregion=canvas.bbox("all"))

        def _on_canvas_configure(event):
            canvas.itemconfigure(window_id, width=event.width)

        inner.bind("<Configure>", _on_inner_configure)
        canvas.bind("<Configure>", _on_canvas_configure)

        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns", padx=(2, 0))
        self.scroll_canvases[tab_name] = canvas
        return inner

    def _bind_global_mousewheel(self):
        def _on_mousewheel(event):
            try:
                current = self.tabs.get()
                canvas = self.scroll_canvases.get(current)
                if canvas and canvas.winfo_exists():
                    if canvas.yview() != (0.0, 1.0):
                        delta = int(-1 * (event.delta / 120)) if event.delta else 0
                        if delta != 0:
                            canvas.yview_scroll(delta, "units")
            except Exception:
                pass

        self.bind_all("<MouseWheel>", _on_mousewheel)

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, padx=18, pady=(10, 2), sticky="ew")
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="BROWNIE STUDIO", font=("Segoe UI", 24, "bold"), text_color="#E8D8C4").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(head, text="Edición asistida · Premiere Pro · Subtítulos · Shorts", text_color="#AAAAAA").grid(row=1, column=0, sticky="w")

        top = ctk.CTkFrame(self)
        top.grid(row=1, column=0, padx=18, pady=4, sticky="ew")
        top.grid_columnconfigure(0, weight=1)
        self.output_label = ctk.CTkLabel(top, text="", anchor="w")
        self.output_label.grid(row=0, column=0, padx=12, pady=6, sticky="w")
        ctk.CTkButton(top, text="Elegir carpeta...", width=130, command=self._choose_output_dir).grid(row=0, column=1, padx=6)
        ctk.CTkButton(top, text="Abrir salida", width=110, command=lambda: self._open_path(self.output_dir)).grid(row=0, column=2, padx=(0, 10))
        self.status_label = ctk.CTkLabel(top, text="Comprobando entorno...")
        self.status_label.grid(row=1, column=0, columnspan=3, padx=12, pady=(0, 6), sticky="w")
        self._refresh_output_label()

        self.tabs = ctk.CTkTabview(self)
        self.tabs.grid(row=2, column=0, padx=18, pady=4, sticky="nsew")
        for n in ["Edición", "Subtítulos y motor", "Iteración", "Registro"]:
            self.tabs.add(n)

        self._build_edit_tab(self._make_scrollable_tab("Edición"))
        self._build_subtitle_tab(self._make_scrollable_tab("Subtítulos y motor"))
        self._build_iteration_tab(self._make_scrollable_tab("Iteración"))
        self._build_log_tab(self.tabs.tab("Registro"))

        footer = ctk.CTkFrame(self, corner_radius=10)
        footer.grid(row=3, column=0, padx=18, pady=(4, 12), sticky="ew")
        self.run_button = ctk.CTkButton(
            footer,
            text="▶ Ejecutar automatización",
            height=42,
            width=230,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color="#6F4E37",
            hover_color="#5A3E2B",
            command=self._run_task,
        )
        self.run_button.pack(side="left", padx=10, pady=8)

        self.cancel_button = ctk.CTkButton(
            footer,
            text="Detener trabajo",
            height=42,
            width=140,
            fg_color="#8B3030",
            hover_color="#6E2424",
            command=self._stop_process,
            state="disabled",
        )
        self.cancel_button.pack(side="left", padx=4, pady=8)

        ctk.CTkButton(
            footer,
            text="Abrir carpeta de salida",
            height=38,
            command=self._open_output_result,
        ).pack(side="right", padx=10, pady=8)

    def _build_edit_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1, uniform="edit_cols")
        tab.grid_columnconfigure(1, weight=1, uniform="edit_cols")

        left_col = ctk.CTkFrame(tab, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        right_col = ctk.CTkFrame(tab, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        # Columna izquierda: origen, modo/perfil y formato/video
        src = self._section(left_col, "1 · Material de origen")
        row_btn_1 = ctk.CTkFrame(src, fg_color="transparent")
        row_btn_1.pack(fill="x", pady=2)
        ctk.CTkButton(row_btn_1, text="Elegir video", width=125, command=self._choose_one).pack(side="left", padx=3)
        ctk.CTkButton(row_btn_1, text="Elegir varios", width=125, command=self._choose_many).pack(side="left", padx=3)

        row_btn_2 = ctk.CTkFrame(src, fg_color="transparent")
        row_btn_2.pack(fill="x", pady=2)
        ctk.CTkButton(row_btn_2, text="Elegir carpeta", width=125, command=self._choose_video_folder).pack(side="left", padx=3)
        ctk.CTkButton(row_btn_2, text="Quitar selección", width=125, command=self._clear_videos).pack(side="left", padx=3)

        self.video_label = ctk.CTkLabel(src, text="Sin videos seleccionados", anchor="w", justify="left", wraplength=480)
        self.video_label.pack(fill="x", padx=6, pady=4)
        self.metadata_label = ctk.CTkLabel(src, text="", anchor="w", text_color="#B8B8B8", wraplength=480)
        self.metadata_label.pack(fill="x", padx=6)

        mode = self._section(left_col, "2 · Modo y perfil")
        self._choice(
            mode,
            "Modo / tipo de salida",
            "mode",
            ["Shorts", "Resumen", "Gameplay / Edición completa", "Solo Subtítulos", "Preparar / Cortar silencios"],
            "Shorts",
            label_width=190,
            menu_width=220,
        )
        profile_row = ctk.CTkFrame(mode, fg_color="transparent")
        profile_row.pack(fill="x", padx=4, pady=3)
        ctk.CTkLabel(profile_row, text="Perfil de contenido", width=190, anchor="w").pack(side="left")
        self.profile_menu = ctk.CTkOptionMenu(
            profile_row,
            values=["Ninguno", "Gaming", "Prédica / Charla", "Podcast"],
            variable=self.var("profile", "Ninguno"),
            width=220,
            command=self._apply_profile,
        )
        self.profile_menu.pack(side="left", padx=5)

        fmt = self._section(left_col, "3 · Formato y video")
        self._choice(fmt, "Orientación / aspecto", "aspect", ["Vertical (9:16)", "Horizontal (16:9)", "Formato original"], "Vertical (9:16)", label_width=190, menu_width=220)
        self._choice(fmt, "FPS de salida", "fps", ["Original", "30 FPS", "60 FPS"], "Original", label_width=190, menu_width=220)
        self._field(fmt, "Duración objetivo (s)", "duration", "35", label_width=190)
        self._field(fmt, "Cantidad de clips / shorts", "count", "3", label_width=190)

        # Columna derecha: cortes/ritmo y salida/archivos
        cuts = self._section(right_col, "4 · Cortes, ritmo y momentos destacados")
        self._field(cuts, "Cortar silencios", "cut_silence", True, kind="bool", label_width=230)
        self._field(cuts, "Margen de corte (s)", "margin", "0.25", label_width=230)
        self._field(cuts, "Umbral de silencio (%)", "threshold", "4", label_width=230)
        self._field(cuts, "Detectar momentos destacados", "highlights", True, kind="bool", label_width=230)
        self._field(cuts, "Seguimiento inteligente / Reencuadre", "tracking", False, kind="bool", label_width=230)
        self._field(cuts, "Agregar fades de audio/video", "fade", False, kind="bool", label_width=230)
        self._field(cuts, "Duración del fade (s)", "fade_duration", "0.25", label_width=230)

        outputs = self._section(right_col, "5 · Archivos a generar y destino")
        self._field(outputs, "Generar video MP4", "make_mp4", True, kind="bool", label_width=230)
        self._field(outputs, "Exportar XML para Premiere Pro", "make_xml", True, kind="bool", label_width=230)
        self._field(outputs, "Exportar subtítulos .SRT", "make_srt", True, kind="bool", label_width=230)
        self._field(outputs, "Subcarpeta por proyecto/video", "project_subfolder", True, kind="bool", label_width=230)

        out_row = ctk.CTkFrame(outputs, fg_color="transparent")
        out_row.pack(fill="x", padx=4, pady=5)
        ctk.CTkLabel(out_row, text="Carpeta de salida", width=140, anchor="w").pack(side="left")
        self.output_path_var = self.var("custom_output", str(self.output_dir))
        self.output_path_entry = ctk.CTkEntry(out_row, textvariable=self.output_path_var, width=220)
        self.output_path_entry.pack(side="left", padx=4, fill="x", expand=True)
        ctk.CTkButton(out_row, text="Elegir...", width=90, command=self._choose_custom_output).pack(side="left", padx=4)

    def _apply_profile(self, profile):
        presets = {
            "Gaming": {"margin": "0.12", "threshold": "6", "words": "3", "subtitle_style": "Dinámico", "aspect": "Vertical (9:16)", "highlight": True},
            "Prédica / Charla": {"margin": "0.45", "threshold": "2.8", "words": "6", "subtitle_style": "Normal / Limpio", "aspect": "Formato original", "highlight": False},
            "Podcast": {"margin": "0.35", "threshold": "3.5", "words": "6", "subtitle_style": "Normal / Limpio", "aspect": "Formato original", "highlight": False},
        }
        for key, value in presets.get(profile, {}).items():
            self.var(key).set(value)
        self._log(f"[PERFIL] Ajustes iniciales aplicados: {profile}")

    def _build_subtitle_tab(self, tab):
        b = self._section(tab, "Subtítulos")
        master_row = ctk.CTkFrame(b, fg_color="transparent")
        master_row.pack(fill="x", padx=4, pady=3)
        self.include_subtitles_toggle = ctk.CTkCheckBox(
            master_row,
            text="Incluir subtítulos",
            variable=self.var("include_subtitles", True, "bool"),
            command=self._toggle_subtitle_options,
        )
        self.include_subtitles_toggle.pack(side="left")
        self.subtitle_option_widgets = []
        self.subtitle_option_widgets.append(self._choice(b, "Estilo", "subtitle_style", ["Dinámico", "Normal / Limpio"], "Dinámico"))
        self.subtitle_option_widgets.append(self._field(b, "Resaltar palabra activa", "highlight", True, kind="bool"))
        self.subtitle_option_widgets.append(self._choice(b, "Palabras por bloque", "words", ["1", "2", "3", "6"], "3"))
        self.subtitle_option_widgets.append(self._choice(b, "Idioma", "language", ["Español", "Inglés", "Auto"], "Español"))
        self._toggle_subtitle_options()

        w = self._section(tab, "Motor / rendimiento Whisper")
        self._choice(w, "Dispositivo", "device", ["Auto (CUDA si está disponible, si no CPU)", "Forzar CUDA (GPU)", "Forzar CPU"], "Auto (CUDA si está disponible, si no CPU)")
        self._choice(w, "Modelo Whisper", "model", ["tiny", "base", "small", "medium"], "small")

    def _toggle_subtitle_options(self):
        enabled = self.var("include_subtitles", True, "bool").get()
        for widget in getattr(self, "subtitle_option_widgets", []):
            try:
                widget.configure(state="normal" if enabled else "disabled")
            except Exception:
                pass

    def _build_iteration_tab(self, tab):
        b = self._section(tab, "Ajustar y regenerar un short de la sesión anterior")
        self.iteration_menu = self._choice(b, "Short generado", "iteration_index", ["1"], "1")
        self._field(b, "Cambiar duración (segundos; vacío = mantener)", "iteration_duration", "")
        self._choice(b, "Estilo de subtítulos", "iteration_style", ["Sin cambios", "Dinámico", "Normal / Limpio"], "Sin cambios")
        self._field(b, "Modificar seguimiento en este short", "iteration_change_tracking", False, kind="bool")
        self._field(b, "Seguimiento inteligente activo", "iteration_tracking", False, kind="bool")

        btn_row = ctk.CTkFrame(b, fg_color="transparent")
        btn_row.pack(fill="x", padx=4, pady=8)
        ctk.CTkButton(btn_row, text="Actualizar lista de shorts", command=self._refresh_iteration_choices).pack(side="left", padx=4)
        ctk.CTkButton(btn_row, text="Regenerar short seleccionado", fg_color="#6F4E37", hover_color="#5A3E2B", command=self._apply_iteration).pack(side="left", padx=6)

    def _build_log_tab(self, tab):
        tab.grid_columnconfigure(0, weight=1)
        tab.grid_rowconfigure(0, weight=1)
        self.console = ctk.CTkTextbox(tab, font=("Consolas", 11), wrap="word")
        self.console.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        ctk.CTkButton(tab, text="Limpiar registro", command=lambda: self.console.delete("1.0", "end")).grid(row=1, column=0, sticky="e", padx=8, pady=4)

    def _engine_script(self):
        base = Path(getattr(sys, "_MEIPASS", APP_DIR)) if getattr(sys, "frozen", False) else APP_DIR
        p = base / "ordenar.py"
        if not p.is_file():
            raise FileNotFoundError(f"No se encontró el motor: {p}")
        return p

    def _python_executable(self):
        configured = self.paths.get("python_exe")
        if configured and Path(configured).is_file():
            return [configured]
        if getattr(sys, "frozen", False):
            for p in [APP_DIR / ".venv" / "Scripts" / "python.exe", APP_DIR / ".venv" / "bin" / "python"]:
                if p.is_file():
                    return [str(p)]
        return [sys.executable]

    def _environment(self):
        env = os.environ.copy()
        env["BROWNIE_OUTPUT_DIR"] = str(self.output_dir)
        env["BROWNIE_USE_CURRENT_PYTHON"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        prefixes = [str(p) for p in [APP_DIR / ".venv" / "Scripts", APP_DIR / ".venv" / "bin"] if p.is_dir()]
        ff = self.paths.get("ffmpeg_dir")
        if ff and Path(ff).is_dir():
            prefixes.append(str(ff))
        if prefixes:
            env["PATH"] = os.pathsep.join(prefixes) + os.pathsep + env.get("PATH", "")
        for k, v in load_env_file().items():
            env.setdefault(k, v)
        return env

    def _refresh_environment(self):
        py = self._python_executable()[0]
        tools = self.config_data.get("herramientas", {})
        self.status_label.configure(
            text=f"Python: {Path(py).name} · FFmpeg: {'OK' if shutil.which(tools.get('ffmpeg', 'ffmpeg')) else 'FALTA'} · FFprobe: {'OK' if shutil.which(tools.get('ffprobe', 'ffprobe')) else 'FALTA'}"
        )

    def _probe(self, path):
        ff = self.config_data.get("herramientas", {}).get("ffprobe", "ffprobe")
        try:
            r = subprocess.run(
                [ff, "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height,r_frame_rate", "-of", "json", str(path)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            d = json.loads(r.stdout or "{}")
            v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), {})
            aud = any(s.get("codec_type") == "audio" for s in d.get("streams", []))
            return f"{float(d.get('format', {}).get('duration', 0)):.1f}s · {v.get('width', '?')}×{v.get('height', '?')} · {v.get('r_frame_rate', '?')} FPS · Audio: {'sí' if aud else 'no'}"
        except Exception as e:
            return f"Metadatos no disponibles: {e}"

    def _update_videos(self):
        self.video_label.configure(text="\n".join(map(str, self.videos)) if self.videos else "Sin videos seleccionados")
        self.metadata_label.configure(text=f"{self.videos[0].name}: {self._probe(self.videos[0])}" if self.videos else "")
        self._refresh_iteration_choices()

    def _choose_one(self):
        p = filedialog.askopenfilename(filetypes=[("Videos", "*.mp4 *.mkv *.mov *.webm *.m4v *.avi")])
        if p:
            self.videos = [Path(p).resolve()]
            self._update_videos()

    def _choose_many(self):
        ps = filedialog.askopenfilenames(filetypes=[("Videos", "*.mp4 *.mkv *.mov *.webm *.m4v *.avi")])
        if ps:
            self.videos = [Path(p).resolve() for p in ps]
            self._update_videos()

    def _choose_video_folder(self):
        p = filedialog.askdirectory()
        if p:
            self.videos = sorted(x.resolve() for x in Path(p).iterdir() if x.is_file() and x.suffix.lower() in VIDEO_TYPES)
            self._update_videos()

    def _clear_videos(self):
        self.videos = []
        self._update_videos()

    def _choose_output_dir(self):
        p = filedialog.askdirectory(initialdir=str(self.output_dir))
        if p:
            self.output_dir = Path(p).resolve()
            self.output_dir.mkdir(parents=True, exist_ok=True)
            self._save_paths()
            self._refresh_output_label()

    def _choose_custom_output(self):
        p = filedialog.askdirectory(initialdir=self.output_path_var.get() or str(self.output_dir))
        if p:
            self.output_path_var.set(p)

    def _save_paths(self):
        self.paths["projects_dir"] = str(self.output_dir)
        write_json_safely(PATHS_FILE, self.paths)

    def _refresh_output_label(self):
        self.output_label.configure(text=f"Carpeta predeterminada: {self.output_dir}")

    def _open_path(self, path):
        path = Path(path)
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == "nt":
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:
            self._log(f"[ERROR] No se pudo abrir carpeta: {e}")

    def _open_output_result(self):
        p = Path(self.output_path_var.get() or self.output_dir)
        if self.var("project_subfolder", True, "bool").get() and self.videos:
            p = p / self.videos[0].stem
        self._open_path(p)

    def _save_engine_config(self):
        cfg = read_json(CONFIG_FILE, {})
        cfg.setdefault("whisper", {}).update({
            "modelo": self.var("model", "small").get(),
            "idioma": {"Español": "es", "Inglés": "en", "Auto": ""}[self.var("language", "Español").get()],
            "device": {"Auto (CUDA si está disponible, si no CPU)": "auto", "Forzar CUDA (GPU)": "cuda", "Forzar CPU": "cpu"}[
                self.var("device", "Auto (CUDA si está disponible, si no CPU)").get()
            ],
        })
        cfg.setdefault("cortes", {}).update({"generar_video_fade": self.var("make_mp4", True, "bool").get()})
        cfg.setdefault("cortes", {}).update({
            "margen": f"{float(self.var('margin', '0.25').get())}s",
            "umbral": f"{float(self.var('threshold', '4').get())}%",
            "fade": self.var("fade", False, "bool").get(),
            "fade_duracion": f"{float(self.var('fade_duration', '0.25').get())}s",
        })
        cfg.setdefault("subtitulos", {}).update({
            "palabras_por_bloque": int(self.var("words", "3").get()),
            "estilo": "dinamico" if self.var("subtitle_style", "Dinámico").get() == "Dinámico" else "normal",
        })
        cfg.setdefault("seguimiento", {}).update({"activo": self.var("tracking", False, "bool").get()})
        aspect = self.var("aspect", "Vertical (9:16)").get()
        cfg.setdefault("shorts", {}).update({
            "cantidad": int(self.var("count", "3").get()),
            "duracion": float(self.var("duration", "35").get()),
            "formato": {"Vertical (9:16)": "vertical", "Horizontal (16:9)": "horizontal", "Formato original": "original"}[aspect],
            "ancho": 1920 if aspect == "Horizontal (16:9)" else 1080,
            "alto": 1080 if aspect == "Horizontal (16:9)" else 1920,
        })
        write_json_safely(CONFIG_FILE, cfg)
        self.config_data = cfg

    def _task_payload(self):
        if not self.videos:
            raise ValueError("Selecciona al menos un video.")
        mode = self.var("mode", "Shorts").get()
        profile = {"Ninguno": None, "Gaming": "gaming_dinamico", "Prédica / Charla": "predica", "Podcast": "podcast"}[
            self.var("profile", "Ninguno").get()
        ]
        action = {
            "Shorts": "shorts",
            "Resumen": "resumen",
            "Gameplay / Edición completa": "preparar",
            "Solo Subtítulos": "subtitular",
            "Preparar / Cortar silencios": "cortar",
        }[mode]
        if len(self.videos) > 1 and action != "resumen":
            raise ValueError("Selecciona un solo video para este modo. Para Resumen puedes seleccionar varios.")
        if action == "shorts" and not self.var("make_mp4", True, "bool").get():
            raise ValueError("El MP4 es el archivo principal de cada short; activa 'Generar video MP4' para este modo.")
        if action == "resumen" and profile is None:
            profile = "predica"
        fmt = {"Vertical (9:16)": "vertical", "Horizontal (16:9)": "horizontal", "Formato original": "original"}[
            self.var("aspect", "Vertical (9:16)").get()
        ]
        device = {"Auto (CUDA si está disponible, si no CPU)": "auto", "Forzar CUDA (GPU)": "cuda", "Forzar CPU": "cpu"}[
            self.var("device", "Auto (CUDA si está disponible, si no CPU)").get()
        ]
        return {
            "action": action,
            "files": [str(p) for p in self.videos],
            "file": str(self.videos[0]),
            "profile": profile,
            "summary_duration": float(self.var("duration", "35").get()),
            "margin": f"{float(self.var('margin', '0.25').get())}s",
            "threshold": f"{float(self.var('threshold', '4').get())}%",
            "count": int(self.var("count", "3").get()),
            "clip_len": float(self.var("duration", "35").get()),
            "fade": self.var("fade", False, "bool").get(),
            "fade_duration": f"{float(self.var('fade_duration', '0.25').get())}s",
            "max_words": int(self.var("words", "3").get()),
            "sub_style": "dinamico" if self.var("subtitle_style", "Dinámico").get() == "Dinámico" else "normal",
            "formato": fmt,
            "seguimiento": self.var("tracking", False, "bool").get(),
            "resaltar": self.var("highlight", True, "bool").get(),
            "include_subtitles": self.var("include_subtitles", True, "bool").get(),
            "cut_silence": self.var("cut_silence", True, "bool").get(),
            "make_mp4": self.var("make_mp4", True, "bool").get(),
            "make_xml": self.var("make_xml", True, "bool").get(),
            "make_srt": self.var("make_srt", True, "bool").get(),
            "project_subfolder": self.var("project_subfolder", True, "bool").get(),
            "output_dir": self.var("custom_output", str(self.output_dir)).get(),
            "fps": self.var("fps", "Original").get(),
            "highlights": self.var("highlights", True, "bool").get(),
            "whisper_device": device,
        }

    def _run_task(self):
        if self.process and self.process.poll() is None:
            messagebox.showinfo(APP_NAME, "Ya hay un trabajo en ejecución.")
            return
        try:
            payload = self._task_payload()
            self._save_engine_config()
            dest = Path(payload["output_dir"]).expanduser().resolve()
            if not dest.is_absolute():
                raise ValueError("La carpeta de salida debe ser una ruta válida.")
            dest.mkdir(parents=True, exist_ok=True)
            self.output_dir = dest
            self._save_paths()
            payload["output_dir"] = str(dest)
            if payload["project_subfolder"]:
                payload["output_dir"] = str(dest / Path(payload["file"]).stem)
            payload["project_subfolder"] = False
            fd, name = tempfile.mkstemp(prefix="brownie_task_", suffix=".json", dir=str(dest))
            os.close(fd)
            self.task_file = Path(name)
            self.task_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            engine = self._engine_script()
            cmd = self._python_executable() + ["-u", str(engine), "--task-json", str(self.task_file)]
            env = self._environment()
            env["BROWNIE_OUTPUT_DIR"] = payload["output_dir"]
            self.run_button.configure(state="disabled", text="Ejecutando...")
            self.cancel_button.configure(state="normal")
            self.tabs.set("Registro")
            self._log("\n[INICIO] Automatización estructurada enviada al motor (JSON); no se interpreta texto libre.")
        except Exception as e:
            messagebox.showerror(APP_NAME, str(e))
            return

        def worker():
            try:
                with self.process_lock:
                    self.process = subprocess.Popen(
                        cmd,
                        cwd=str(engine.parent),
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                for line in self.process.stdout:
                    self.after(0, self._log, line.rstrip())
                code = self.process.wait()
                self.after(0, self._log, f"[FIN] código {code}")
                if code == 0:
                    self.after(0, self._refresh_iteration_choices)
            except Exception as e:
                self.after(0, self._log, f"[ERROR] {e}")
            finally:
                if self.task_file:
                    try:
                        self.task_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                self.process = None
                self.after(0, lambda: self.run_button.configure(state="normal", text="▶ Ejecutar automatización"))
                self.after(0, lambda: self.cancel_button.configure(state="disabled"))

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_iteration_choices(self):
        try:
            base = Path(self.output_path_var.get() if hasattr(self, "output_path_var") else self.output_dir)
            state_files = list(base.rglob(".session_state.json")) if base.exists() else []
            shorts = []
            for f in sorted(state_files, key=lambda p: p.stat().st_mtime, reverse=True):
                d = json.loads(f.read_text(encoding="utf-8"))
                shorts = d.get("last_shorts") or []
                if shorts:
                    self.iteration_state_dir = f.parent
                    break
            self.iteration_short_count = len(shorts)
            vals = [str(i) for i in range(1, len(shorts) + 1)] or ["1"]
            if hasattr(self, "iteration_menu"):
                self.iteration_menu.configure(values=vals)
                if self.var("iteration_index", "1").get() not in vals:
                    self.var("iteration_index").set(vals[0])
        except Exception:
            self.iteration_short_count = 0

    def _apply_iteration(self):
        if not self.videos and not self.iteration_short_count:
            messagebox.showerror(APP_NAME, "No hay una sesión anterior con shorts para iterar.")
            return
        try:
            idx = int(self.var("iteration_index", "1").get())
            duration = self.var("iteration_duration", "").get().strip()
            if duration and float(duration) <= 0:
                raise ValueError("La duración debe ser mayor que cero.")
            style = self.var("iteration_style", "Sin cambios").get()
            tracking = self.var("iteration_tracking", False, "bool").get()
            change_tracking = self.var("iteration_change_tracking", False, "bool").get()
            payload = {
                "action": "iterar",
                "idx": idx,
                "clip_len": float(duration) if duration else None,
                "sub_style": None if style == "Sin cambios" else ("dinamico" if style == "Dinámico" else "normal"),
                "seguimiento": tracking if change_tracking else None,
            }
            dest = Path(self.output_path_var.get()).expanduser().resolve()
            fd, name = tempfile.mkstemp(prefix="brownie_iteration_", suffix=".json", dir=str(dest))
            os.close(fd)
            p = Path(name)
            p.write_text(json.dumps(payload), encoding="utf-8")
            engine = self._engine_script()
            cmd = self._python_executable() + ["-u", str(engine), "--task-json", str(p)]
            env = self._environment()
            if self.iteration_state_dir:
                env["BROWNIE_OUTPUT_DIR"] = str(self.iteration_state_dir)
            self.run_button.configure(state="disabled")
            self.tabs.set("Registro")

            def worker():
                try:
                    self.process = subprocess.Popen(
                        cmd,
                        cwd=str(engine.parent),
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    for line in self.process.stdout:
                        self.after(0, self._log, line.rstrip())
                    code = self.process.wait()
                    self.after(0, self._log, f"[FIN ITERACIÓN] código {code}")
                finally:
                    p.unlink(missing_ok=True)
                    self.process = None
                    self.after(0, lambda: self.run_button.configure(state="normal"))
                    self.after(0, self._refresh_iteration_choices)

            threading.Thread(target=worker, daemon=True).start()
        except Exception as e:
            messagebox.showerror(APP_NAME, str(e))

    def _stop_process(self):
        proc = self.process
        if proc and proc.poll() is None:
            self._log("[AVISO] Solicitando cierre del proceso y sus procesos hijos...")
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10)
                else:
                    proc.terminate()
            except Exception as e:
                self._log(f"[ERROR] No se pudo detener limpiamente: {e}")

    def _on_close(self):
        proc = self.process
        if proc and proc.poll() is None:
            if not messagebox.askyesno(APP_NAME, "Hay un trabajo en ejecución. ¿Detenerlo y salir?"):
                return
            self._stop_process()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.destroy()

    def _log(self, line):
        if hasattr(self, "console"):
            self.console.insert("end", str(line) + "\n")
            self.console.see("end")

if __name__ == "__main__":
    BrownieStudioApp().mainloop()