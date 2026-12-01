from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk

APP_NAME = "Brownie Studio"
DEFAULT_OUTPUT_DIR = Path.home() / "Documents" / "Brownie Studio Proyectos"


def app_home() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = app_home()
PATHS_FILE = APP_DIR / "user_paths.json"
ENV_FILE = APP_DIR / ".env"


def load_paths() -> dict:
    try:
        data = json.loads(PATHS_FILE.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def load_env_file() -> dict[str, str]:
    values = {}
    try:
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


class BrownieStudioApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("900x650")
        self.minsize(760, 560)
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        self.paths = load_paths()
        configured = os.environ.get("BROWNIE_OUTPUT_DIR") or self.paths.get("projects_dir")
        self.output_dir = Path(configured).expanduser() if configured else DEFAULT_OUTPUT_DIR
        self.output_dir = self.output_dir.resolve()
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.process = None
        self._build_ui()
        self._refresh_output_label()
        self._log("Brownie Studio listo.")
        self._log(f"Proyectos: {self.output_dir}")
        self._log("Selecciona un video, escribe una orden y pulsa Ejecutar.")

    def _build_ui(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(3, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, padx=20, pady=(18, 8), sticky="ew")
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(header, text="BROWNIE STUDIO", font=("Segoe UI", 25, "bold"),
                     text_color="#E8D8C4").grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(header, text="Automatización de montaje, subtítulos y Shorts para Premiere Pro",
                     text_color="#AAAAAA").grid(row=1, column=0, sticky="w")

        output = ctk.CTkFrame(self)
        output.grid(row=1, column=0, padx=20, pady=8, sticky="ew")
        output.grid_columnconfigure(0, weight=1)
        self.output_label = ctk.CTkLabel(output, text="", anchor="w", justify="left",
                                         wraplength=620)
        self.output_label.grid(row=0, column=0, padx=12, pady=10, sticky="ew")
        ctk.CTkButton(output, text="Cambiar carpeta…", width=145,
                      command=self._choose_output_dir).grid(row=0, column=1, padx=6, pady=8)
        ctk.CTkButton(output, text="Abrir carpeta", width=120,
                      fg_color="#444444", command=self._open_output_dir).grid(
                          row=0, column=2, padx=(0, 10), pady=8)

        order_frame = ctk.CTkFrame(self)
        order_frame.grid(row=2, column=0, padx=20, pady=8, sticky="ew")
        order_frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(order_frame, text="Orden de edición", font=("Segoe UI", 13, "bold")).grid(
            row=0, column=0, padx=12, pady=(10, 4), sticky="w")
        self.order_var = tk.StringVar(value="hazme 3 shorts dinámicos")
        self.order_entry = ctk.CTkEntry(order_frame, textvariable=self.order_var,
                                        placeholder_text="Ej.: hazme 3 shorts dinámicos")
        self.order_entry.grid(row=1, column=0, padx=12, pady=(0, 8), sticky="ew")
        ctk.CTkButton(order_frame, text="Elegir video…", width=130,
                      command=self._choose_video).grid(row=1, column=1, padx=6, pady=(0, 8))
        self.run_button = ctk.CTkButton(order_frame, text="Ejecutar", width=110,
                                        fg_color="#6F4E37", hover_color="#5A3E2B",
                                        command=self._run_order)
        self.run_button.grid(row=1, column=2, padx=(0, 12), pady=(0, 8))

        log_frame = ctk.CTkFrame(self)
        log_frame.grid(row=3, column=0, padx=20, pady=(8, 16), sticky="nsew")
        log_frame.grid_columnconfigure(0, weight=1)
        log_frame.grid_rowconfigure(1, weight=1)
        ctk.CTkLabel(log_frame, text="Registro de actividad", font=("Segoe UI", 13, "bold")).grid(
            row=0, column=0, padx=12, pady=(10, 4), sticky="w")
        self.console = ctk.CTkTextbox(log_frame, font=("Consolas", 11), wrap="word")
        self.console.grid(row=1, column=0, padx=12, pady=(0, 8), sticky="nsew")
        actions = ctk.CTkFrame(log_frame, fg_color="transparent")
        actions.grid(row=2, column=0, padx=10, pady=(0, 10), sticky="ew")
        ctk.CTkButton(actions, text="Limpiar registro", width=130, fg_color="#444444",
                      command=lambda: self.console.delete("1.0", "end")).pack(side="left", padx=4)
        ctk.CTkButton(actions, text="Abrir instalación", width=130, fg_color="#444444",
                      command=lambda: os.startfile(str(APP_DIR)) if os.name == "nt" else None
                      ).pack(side="left", padx=4)

    def _refresh_output_label(self):
        self.output_label.configure(text=f"Carpeta de proyectos:\n{self.output_dir}")

    def _save_paths(self):
        self.paths["projects_dir"] = str(self.output_dir)
        PATHS_FILE.write_text(json.dumps(self.paths, ensure_ascii=False, indent=2), encoding="utf-8")
        os.environ["BROWNIE_OUTPUT_DIR"] = str(self.output_dir)

    def _choose_output_dir(self):
        chosen = filedialog.askdirectory(title="Elige dónde guardar los proyectos",
                                         initialdir=str(self.output_dir), mustexist=False)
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

    def _open_output_dir(self):
        self.output_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(self.output_dir))
        else:
            subprocess.Popen(["xdg-open", str(self.output_dir)])

    def _choose_video(self):
        selected = filedialog.askopenfilename(
            title="Selecciona un video",
            filetypes=[("Videos", "*.mp4 *.mkv *.mov *.webm *.m4v"), ("Todos", "*.*")]
        )
        if not selected:
            return
        current = self.order_var.get().strip()
        self.order_var.set(f'{current} "{Path(selected).resolve()}"'.strip())
        self._log(f"Video seleccionado: {selected}")

    def _python_executable(self):
        configured = self.paths.get("python_exe")
        if configured and Path(configured).is_file():
            return [configured]
        if getattr(sys, "frozen", False):
            candidate = APP_DIR / ".venv" / "Scripts" / "python.exe"
            if candidate.is_file():
                return [str(candidate)]
        return ["py", "-3.12"]

    def _engine_script(self):
        if getattr(sys, "frozen", False):
            candidate = Path(getattr(sys, "_MEIPASS", APP_DIR)) / "ordenar.py"
        else:
            candidate = APP_DIR / "ordenar.py"
        if not candidate.is_file():
            raise FileNotFoundError(f"No se encontró el motor de Brownie: {candidate}")
        return candidate

    def _environment(self):
        env = os.environ.copy()
        env["BROWNIE_OUTPUT_DIR"] = str(self.output_dir)
        env["BROWNIE_USE_CURRENT_PYTHON"] = "1"
        path_prefixes = []
        venv_scripts = APP_DIR / ".venv" / "Scripts"
        if venv_scripts.is_dir():
            path_prefixes.append(str(venv_scripts))
        ffmpeg_dir = self.paths.get("ffmpeg_dir")
        if ffmpeg_dir and Path(ffmpeg_dir).is_dir():
            path_prefixes.append(str(ffmpeg_dir))
        if path_prefixes:
            env["PATH"] = os.pathsep.join(path_prefixes) + os.pathsep + env.get("PATH", "")
        for key, value in load_env_file().items():
            env.setdefault(key, value)
        return env

    def _log(self, line):
        self.console.insert("end", line + "\n")
        self.console.see("end")

    def _run_order(self):
        if self.process and self.process.poll() is None:
            messagebox.showinfo(APP_NAME, "Ya hay un trabajo en ejecución.")
            return
        order = self.order_var.get().strip()
        if not order:
            messagebox.showwarning(APP_NAME, "Escribe una orden de edición.")
            return
        try:
            engine = self._engine_script()
            command = self._python_executable() + [str(engine), order]
            env = self._environment()
            self.output_dir.mkdir(parents=True, exist_ok=True)
            self.run_button.configure(state="disabled", text="Ejecutando…")
            self._log(f"\n[INICIO] {order}")
            self._log(f"[SALIDA] {self.output_dir}")
        except Exception as exc:
            messagebox.showerror(APP_NAME, str(exc))
            self.run_button.configure(state="normal", text="Ejecutar")
            return

        def worker():
            try:
                self.process = subprocess.Popen(
                    command, cwd=str(engine.parent), env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    bufsize=1, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                )
                assert self.process.stdout is not None
                for line in self.process.stdout:
                    self.after(0, self._log, line.rstrip())
                code = self.process.wait()
                self.after(0, self._log, f"[FIN] Proceso terminado (código {code}).")
            except Exception as exc:
                self.after(0, self._log, f"[ERROR] {exc}")
            finally:
                self.after(0, lambda: self.run_button.configure(state="normal", text="Ejecutar"))

        threading.Thread(target=worker, daemon=True).start()


if __name__ == "__main__":
    BrownieStudioApp().mainloop()
