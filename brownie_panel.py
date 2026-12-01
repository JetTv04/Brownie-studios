import json
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
import customtkinter as ctk
from tkinter import filedialog

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
    HAS_DND = True
except ImportError:
    HAS_DND = False

APP_NAME = "Brownie Studio"
DEFAULT_PROJECT_DIR = Path(r"C:\IA\PremiereOrdenes")
CONFIG_STATE_FILE = Path.home() / ".brownie_studio_ui.json"

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("dark-blue")

BaseWindow = TkinterDnD.Tk if HAS_DND else ctk.CTk


class BrownieStudioApp(BaseWindow):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("960x760")
        self.minsize(880, 700)
        if HAS_DND:
            self.configure(bg="#1a1a1a")

        self.project_dir = self._load_project_dir()
        self.file_paths = []
        self.mg_items = []

        self._apply_icon()
        self._init_vars()
        self._build_ui()
        self._sync_duracion_entry()

    def _load_project_dir(self) -> Path:
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            if (exe_dir / "ordenar.py").exists():
                return exe_dir
        here = Path(__file__).resolve().parent
        if (here / "ordenar.py").exists():
            return here
        if CONFIG_STATE_FILE.exists():
            try:
                data = json.loads(CONFIG_STATE_FILE.read_text(encoding="utf-8"))
                saved = Path(data.get("project_dir", ""))
                if (saved / "ordenar.py").exists():
                    return saved
            except Exception:
                pass
        return DEFAULT_PROJECT_DIR

    def _save_project_dir(self, path: Path):
        try:
            CONFIG_STATE_FILE.write_text(
                json.dumps({"project_dir": str(path)}, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

    def _apply_icon(self):
        candidates = [
            self.project_dir / "assets" / "icon.ico",
            Path(__file__).resolve().parent / "assets" / "icon.ico",
        ]
        for ico in candidates:
            if ico.exists():
                try:
                    self.iconbitmap(str(ico))
                    break
                except Exception:
                    pass

    def _init_vars(self):
        self.modo_var = ctk.StringVar(value="Resumen inteligente")
        self.formato_var = ctk.StringVar(value="Horizontal (16:9)")
        self.perfil_var = ctk.StringVar(value="gaming_dinamico")
        self.duracion_var = ctk.StringVar(value="60")
        self.subtitulos_var = ctk.StringVar(value="Con subtítulos (.srt)")
        self.intro_var = ctk.StringVar(value="Buscar y respetar intro")
        self.tracking_var = ctk.StringVar(value="Sin seguimiento")

        self.sin_silencios_var = ctk.BooleanVar(value=True)
        self.diarizar_var = ctk.BooleanVar(value=False)
        self.muletillas_var = ctk.BooleanVar(value=True)
        self.instruccion_extra_var = ctk.StringVar(value="")

        self.mg_tipo_var = ctk.StringVar(value="Lower Third / Rótulo")
        self.mg_texto_var = ctk.StringVar(value="¡Suscríbete al canal!")
        self.mg_subtexto_var = ctk.StringVar(value="Nuevo video cada semana")
        self.mg_anim_var = ctk.StringVar(value="Deslizar desde izquierda")
        self.mg_pos_var = ctk.StringVar(value="Inferior izquierda")
        self.mg_duracion_var = ctk.StringVar(value="4.0")
        self.mg_formato_var = ctk.StringVar(value="Horizontal 1920x1080 (60 fps)")
        self.mg_color_var = ctk.StringVar(value="Crema & Café Brownie")

    def _sync_duracion_entry(self):
        self.entry_duracion.delete(0, "end")
        self.entry_duracion.insert(0, self.duracion_var.get() or "60")

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, padx=20, pady=(14, 6), sticky="ew")
        header.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text="BROWNIE STUDIO",
            font=("Segoe UI", 22, "bold"),
            text_color="#E8D8C4",
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkLabel(
            header,
            text="Automatización de montaje, subtítulos y Motion Graphics para Premiere Pro",
            font=("Segoe UI", 12),
            text_color="#A0A0A0",
        ).grid(row=1, column=0, sticky="w")

        ruta_frame = ctk.CTkFrame(header, fg_color="transparent")
        ruta_frame.grid(row=0, column=1, rowspan=2, sticky="e")

        self.lbl_ruta_motor = ctk.CTkLabel(
            ruta_frame,
            text=f"Motor: {self.project_dir}",
            font=("Consolas", 11),
            text_color="#8FBC8F" if (self.project_dir / "ordenar.py").exists() else "#F08080",
        )
        self.lbl_ruta_motor.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            ruta_frame,
            text="Cambiar carpeta",
            width=115,
            height=28,
            command=self._change_project_dir,
        ).pack(side="left")

        self.tabs = ctk.CTkTabview(
            self,
            segmented_button_selected_color="#6F4E37",
            segmented_button_selected_hover_color="#5A3E2B",
        )
        self.tabs.grid(row=1, column=0, padx=20, pady=(4, 8), sticky="nsew")

        tab_video = self.tabs.add("  Edición de Video  ")
        tab_mg = self.tabs.add("  Motion Graphics XML  ")

        self._build_video_tab(tab_video)
        self._build_mg_tab(tab_mg)

        bottom = ctk.CTkFrame(self)
        bottom.grid(row=2, column=0, padx=20, pady=(0, 16), sticky="nsew")
        bottom.grid_columnconfigure(0, weight=1)
        bottom.grid_rowconfigure(1, weight=1)

        top_console = ctk.CTkFrame(bottom, fg_color="transparent")
        top_console.grid(row=0, column=0, padx=12, pady=(8, 4), sticky="ew")
        top_console.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(top_console, text="Registro de actividad", font=("Segoe UI", 12, "bold")).grid(
            row=0, column=0, sticky="w"
        )
        ctk.CTkButton(
            top_console,
            text="Abrir carpeta de salida",
            width=160,
            height=26,
            fg_color="#3A3A3A",
            hover_color="#4A4A4A",
            command=self._open_output_folder,
        ).grid(row=0, column=1, sticky="e")

        self.console = ctk.CTkTextbox(bottom, font=("Consolas", 11), height=150, state="disabled")
        self.console.grid(row=1, column=0, padx=12, pady=(0, 8), sticky="nsew")

        self.progress = ctk.CTkProgressBar(bottom, mode="indeterminate", progress_color="#8B5A2B")
        self.progress.grid(row=2, column=0, padx=12, pady=(0, 10), sticky="ew")
        self.progress.set(0)

    def _build_video_tab(self, parent):
        parent.grid_columnconfigure(0, weight=1)

        drop_box = ctk.CTkFrame(parent, fg_color="#232323", corner_radius=10)
        drop_box.grid(row=0, column=0, padx=10, pady=(8, 10), sticky="ew")
        drop_box.grid_columnconfigure(0, weight=1)

        self.drop_label = ctk.CTkLabel(
            drop_box,
            text="Arrastra aquí tus videos o carpeta completa (o usa los botones)",
            font=("Segoe UI", 13),
            height=56,
            text_color="#CCCCCC",
        )
        self.drop_label.grid(row=0, column=0, padx=12, pady=(8, 4), sticky="ew")

        if HAS_DND:
            self.drop_label.drop_target_register(DND_FILES)
            self.drop_label.dnd_bind("<<Drop>>", self._on_drop)

        btn_row = ctk.CTkFrame(drop_box, fg_color="transparent")
        btn_row.grid(row=1, column=0, pady=(0, 8))

        ctk.CTkButton(btn_row, text="Elegir videos", width=130, command=self._pick_files).pack(side="left", padx=5)
        ctk.CTkButton(btn_row, text="Elegir carpeta", width=130, command=self._pick_folder).pack(side="left", padx=5)
        ctk.CTkButton(
            btn_row, text="Limpiar", width=90, fg_color="#444444", hover_color="#555555", command=self._clear_files
        ).pack(side="left", padx=5)

        grid = ctk.CTkFrame(parent, fg_color="transparent")
        grid.grid(row=1, column=0, padx=10, pady=4, sticky="ew")
        grid.grid_columnconfigure((0, 1, 2), weight=1)

        self._add_selector(
            grid, 0, 0, "Modo / Tipo de Resumen", self.modo_var,
            ["Resumen inteligente", "Cortes y eliminar silencios", "Extraer Shorts destacados"],
            command=self._on_modo_change,
        )

        self._add_selector(
            grid, 0, 1, "Formato de Secuencia", self.formato_var,
            ["Horizontal (16:9)", "Vertical (9:16)"],
        )

        dur_card = ctk.CTkFrame(grid, fg_color="#252525", corner_radius=8)
        dur_card.grid(row=0, column=