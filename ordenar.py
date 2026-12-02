"""
ordenar.py — Asistente de órdenes de edición para Premiere Pro.

Recibe órdenes en texto ("hazme 3 shorts dinamicos del ultimo video", "corta silencios con fade
de 0.25s clip1.mp4", "perfil short_gaming a partida.mp4", "cambia el short 2 a 45s", ...) y genera
XML para Premiere (cortes con auto-editor, keyframes de seguimiento), subtítulos .srt
(faster-whisper, en whisper_worker.py) y subtítulos SRT editables independientes.

Archivos que acompañan a este script (misma carpeta):
    whisper_worker.py   transcripción con faster-whisper (se ejecuta con Python 3.12)
    config.json         ajustes (se crea con valores por defecto la primera vez)
"""
import json
import atexit
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
import wave
from collections import deque
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from xml.dom import minidom
from xml.etree.ElementTree import Element, SubElement, tostring

import numpy as np

from premiere_tools.config import validate_config
from premiere_tools.cache import fingerprint as cache_fingerprint, restore as cache_restore, store as cache_store
from premiere_tools.audio import master_filter, fade_filter
from premiere_tools.planning import make_plan
from premiere_tools.timeline import build_summary_xml, backup_file, atomic_write
from premiere_tools.visual import analyze_visual, visual_bins, select_scene_cut_points
from premiere_tools.subtitles import write_montage_srt
from premiere_tools.intro import detect_intro_end
from premiere_tools.diarization import diarize_video
from premiere_tools.motion_graphics import build_motion_graphics_xml
from premiere_tools.paths import resolve_projects_dir

BUNDLE_DIR = Path(__file__).resolve().parent
# En PyInstaller --onefile, los recursos se extraen en _MEIPASS (solo lectura).
# Los archivos editables/persistentes viven junto al ejecutable instalado.
SCRIPT_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else BUNDLE_DIR
CONFIG_FILE = SCRIPT_DIR / "config.json"
_LOCAL_WORKER = SCRIPT_DIR / "whisper_worker.py"
WORKER_FILE = _LOCAL_WORKER if _LOCAL_WORKER.is_file() else (BUNDLE_DIR / "whisper_worker.py")

# ---------------------------------------------------------------------------
# Configuración centralizada (config.json sobrescribe estos valores)
# ---------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "rutas": {
        "base_dir": r"C:\IA\PremiereOrdenes",
        "carpeta_premiere": "Listos_Premiere",
        "carpeta_shorts": "Shorts_Listos",
        "log": "ordenar.log",
        "carpeta_trabajos": "Trabajos",
        "carpeta_cache": "Cache",
    },
    "herramientas": {
        "ffmpeg": "ffmpeg",
        "ffprobe": "ffprobe",
        "auto_editor": "auto-editor",
        "whisper_python": ["py", "-3.12"],
    },
    "whisper": {
        "modelo": "small",
        "idioma": "es",
        "device": "auto",
        "word_timestamps": True,
        "max_seg_bloque": 2.5,
        "pausa_corte": 0.5,
        "min_dur_bloque": 0.35,
        "vocabulario": [],
        "muletillas": [],
    },
    "llm": {
        "usar": True,
        "modo": "ollama",
        "url": "http://127.0.0.1:11434/api/chat",
        "modelo": "qwen2.5:7b",
        "timeout_seg": 10.0,
        "usar_ranking": True,
        "timeout_ranking_seg": 40.0,
    },
    "cortes": {
        "margen": "0.25s",
        "umbral": "4%",
        "fade": False,
        "fade_duracion": "0.25s",
        "generar_video_fade": True,
    },
    "subtitulos": {
        "palabras_por_bloque": 6,
        "estilo": "normal",
        "estilo_shorts": "dinamico",
    },
    "shorts": {
        "cantidad": 3,
        "duracion": 35.0,
        "separacion_min": 20.0,
        "margen": "0.15s",
        "umbral": "4.5%",
        "palabras_por_bloque": 3,
        "fade_duracion": "0.20s",
        "recodificar": True,
        "formato": "original",
        "ancho": 1080,
        "alto": 1920,
        "encoder": "h264_nvenc",
        "calidad_cq": 19,
        "puntuacion_hibrida": True,
        "pesos": {"rms": 0.45, "habla": 0.40, "expresion": 0.15},
        "ajustar_pausas": True,
        "tolerancia_pausa": 2.5,
        "pausa_minima": 0.3,
        "candidatos_extra": 2,
        "generar_resumen": True,
        "exportar_quemado": False,
        "normalizar_lufs": -14.0,
        "true_peak_db": -1.5,
        "limiter": 0.95,
        "crossfade_seg": 0.12,
        "frases_clave": [],
        "chat_log": None,
    },
    "seguimiento": {
        "activo": False,
        "metodo": "auto",               # auto | cara | movimiento | centro
        "cada_n_frames": 6,
        "ancho_analisis": 320,
        "suavizado_seg": 1.2,
        "zona_muerta": 0.012,
        "keyframe_cada_seg": 0.4,
        "seguir_vertical": 0.6,
        "umbral_movimiento": 25,
        "min_fraccion_movimiento": 0.002,
        "escala": {"original": 1.2, "vertical": 1.3, "vertical_blur": 1.1},
    },
    "layout": {
        "modo": "vertical_gameplay",  # vertical_gameplay | vertical_facecam
        "facecam": None,
        "facecam_posicion": "superior_derecha",
        "facecam_ancho": 360,
        "zoom_suave": 1.08
    },
    "audio": {
        "ducking": False,
        "game_stream": 0,
        "voice_stream": 1,
        "duck_threshold": 0.035,
        "duck_ratio": 8.0,
        "duck_attack_ms": 20,
        "duck_release_ms": 350
    },
    "motion": {                          # CALIBRACIÓN de los tags Motion del XMEML
        "tiempo_keyframe": "clip",       # "clip" = when relativo al inicio del clip; "fuente" = frame del medio
        "centro_origen": 0.0,            # 0.0 = (0,0) es el centro; 0.5 = coordenadas 0..1 con centro en 0.5
        "centro_factor": 1.0,            # multiplicador del desplazamiento (fracción de pantalla)
        "invertir_h": False,
        "invertir_v": False,
        "escala_base": 100.0,            # 100 = 100 %
    },
    "analisis_visual": {"activo": True, "fps_muestreo": 1.0, "ancho": 256,
                        "peso_actividad": 0.10, "peso_cambio_escena": 0.05},
    "intro": {
        "activo": True, "max_analisis_seg": 50.0, "timeout_seg": 20.0,
        "margen_fin_seg": 1.0, "max_inicio_saludo_seg": 20.0,
        "frases_saludo": ["hola", "buenas", "qué tal", "bienvenidos", "bienvenidas"]
    },
    "diarizacion": {
        "activo": False, "modelo": "pyannote/speaker-diarization-3.1",
        "token_env": "HF_TOKEN", "min_turn_seg": 1.0, "margen_cambio_seg": 0.65
    },
    "limpieza_srt": {
        "activo": False,
        "por_perfil": {
            "gaming_dinamico": ["este", "eh", "mmm"],
            "predica": [], "podcast": []
        }
    },
    "perfiles": {
        "short_gaming": {
            "alias": ["short gaming", "perfil gaming"], "accion": "shorts",
            "margen": "0.12s", "umbral": "6%", "palabras_por_bloque": 3, "estilo": "dinamico",
            "formato": "vertical", "seguimiento": True, "resaltar_palabra": True,
            "cantidad": 3, "duracion": 30.0,
            "fragmento_resumen_seg": 18.0, "separacion_resumen_seg": 5.0,
            "candidatos_resumen": 30,
            "pesos_analisis": {"rms": 0.55, "habla": 0.25, "expresion": 0.20},
        },
        "gaming_dinamico": {
            "alias": ["gaming dinamico", "gaming dinámico", "gameplay dinámico"],
            "accion": "resumen", "margen": "0.12s", "umbral": "6%",
            "palabras_por_bloque": 3, "estilo": "dinamico", "formato": "original",
            "seguimiento": False, "resaltar_palabra": True,
            "fragmento_resumen_seg": 15.0, "separacion_resumen_seg": 4.0,
            "candidatos_resumen": 36,
            "pesos_analisis": {"rms": 0.55, "habla": 0.25, "expresion": 0.20},
        },
        "podcast": {
            "alias": ["podcast", "entrevista", "conversacion"],
            "accion": "resumen", "margen": "0.35s", "umbral": "3.5%",
            "palabras_por_bloque": 6, "estilo": "limpio", "formato": "original",
            "seguimiento": False, "resaltar_palabra": False,
            "fragmento_resumen_seg": 30.0, "separacion_resumen_seg": 8.0,
            "candidatos_resumen": 30,
            "pesos_analisis": {"rms": 0.25, "habla": 0.60, "expresion": 0.15}
        },
        "predica": {
            "alias": ["predica", "predicas", "iglesia", "sermon", "sermón", "perfil predica"],
            "accion": "resumen", "margen": "0.45s", "umbral": "2.8%",
            "palabras_por_bloque": 7, "estilo": "limpio", "formato": "original",
            "seguimiento": False, "resaltar_palabra": False,
            "fragmento_resumen_seg": 35.0, "separacion_resumen_seg": 12.0,
            "candidatos_resumen": 24,
            "pesos_analisis": {"rms": 0.20, "habla": 0.65, "expresion": 0.15},
        },
        "clip_limpio": {
            "alias": ["clip limpio", "perfil limpio"], "accion": "preparar",
            "margen": "0.35s", "umbral": "3%", "palabras_por_bloque": 6, "estilo": "limpio",
            "formato": "original", "seguimiento": False, "resaltar_palabra": False,
        },
        "reel_vertical": {
            "alias": ["reel", "reels"], "accion": "shorts",
            "margen": "0.15s", "umbral": "5%", "palabras_por_bloque": 4, "estilo": "normal",
            "formato": "vertical_blur", "seguimiento": True, "resaltar_palabra": True,
            "cantidad": 3, "duracion": 40.0,
        },
        "ritmo_rapido": {
            "alias": ["ritmo rapido", "ritmo rápido", "cortes rapidos", "cortes rápidos", "fast paced"],
            "accion": "shorts", "margen": "0.08s", "umbral": "5.5%",
            "palabras_por_bloque": 2, "estilo": "dinamico", "formato": "vertical",
            "seguimiento": True, "resaltar_palabra": True, "cantidad": 4, "duracion": 25.0,
            "fragmento_resumen_seg": 12.0, "separacion_resumen_seg": 3.0,
            "candidatos_resumen": 42,
            "pesos_analisis": {"rms": 0.45, "habla": 0.25, "expresion": 0.30},
        },
    },
    "estilos_subtitulos": {
        "normal": {
            "fuente": "Arial", "negrita": True,
            "tam_vertical": 0.085, "tam_horizontal": 0.075,
            "pos_vertical": 0.70, "pos_horizontal": 0.82,
            "mayusculas": False, "animacion": "pop",
            "color": "FFFFFF", "color_contorno": "000000", "contorno": 0.08,
            "resaltar": True, "color_resaltado": "FFD400",
        },
        "dinamico": {
            "fuente": "Arial", "negrita": True,
            "tam_vertical": 0.105, "tam_horizontal": 0.09,
            "pos_vertical": 0.62, "pos_horizontal": 0.78,
            "mayusculas": True, "animacion": "pop_fuerte",
            "color": "FFFFFF", "color_contorno": "000000", "contorno": 0.10,
            "resaltar": True, "color_resaltado": "FFE600",
        },
        "limpio": {
            "fuente": "Arial", "negrita": True,
            "tam_vertical": 0.065, "tam_horizontal": 0.06,
            "pos_vertical": 0.80, "pos_horizontal": 0.88,
            "mayusculas": False, "animacion": "ninguna",
            "color": "FFFFFF", "color_contorno": "000000", "contorno": 0.06,
            "resaltar": False, "color_resaltado": "FFD400",
        },
    },
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config() -> dict:
    user_cfg = {}
    if CONFIG_FILE.exists():
        try:
            user_cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            print(f"[AVISO] config.json no es válido ({exc}); uso valores por defecto.")
            user_cfg = {}
        if not isinstance(user_cfg, dict):
            print("[AVISO] La raíz de config.json debe ser un objeto JSON; uso valores por defecto.")
            user_cfg = {}
    else:
        try:
            atomic_write(CONFIG_FILE, json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2).encode("utf-8"), backup=True)
            print(f"[INFO] Creé {CONFIG_FILE} con los valores por defecto.")
        except Exception:
            pass
    return _deep_merge(DEFAULT_CONFIG, user_cfg)


CFG = load_config()
CONFIG_ERRORS = validate_config(CFG)
ACTIVE_RUN_DIR: Path | None = None


def _configured_output_dir() -> Path:
    """Resuelve la carpeta de proyectos: entorno > user_paths.json > config.json."""
    return resolve_projects_dir(CFG["rutas"]["base_dir"], SCRIPT_DIR / "user_paths.json")


BASE_DIR = _configured_output_dir()
BASE_DIR.mkdir(parents=True, exist_ok=True)
STATE_FILE = BASE_DIR / ".session_state.json"
FFMPEG = CFG["herramientas"]["ffmpeg"]
FFPROBE = CFG["herramientas"]["ffprobe"]
AUTO_EDITOR = CFG["herramientas"]["auto_editor"]


def _new_run_dirs(action: str, video: Path) -> tuple[Path, Path]:
    """Crea carpetas únicas por ejecución y separa entregables de shorts/trabajo."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    root = BASE_DIR / CFG["rutas"].get("carpeta_trabajos", "Trabajos") / f"{video.stem}_{stamp}"
    work = root / "work"
    short = root / "short"
    (short if action == "shorts" else work).mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    short.mkdir(parents=True, exist_ok=True)
    return work, short


def _active_work_dir() -> Path:
    p = (ACTIVE_RUN_DIR / "work") if ACTIVE_RUN_DIR else BASE_DIR / CFG["rutas"]["carpeta_premiere"]
    p.mkdir(parents=True, exist_ok=True)
    return p


def _active_short_dir() -> Path:
    p = (ACTIVE_RUN_DIR / "short") if ACTIVE_RUN_DIR else BASE_DIR / CFG["rutas"]["carpeta_shorts"]
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cache_dir() -> Path:
    p = BASE_DIR / CFG["rutas"].get("carpeta_cache", "Cache") / "transcripciones"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------------------
# Logging: consola (mensajes cortos) + archivo ordenar.log (con fecha y detalle)
# ---------------------------------------------------------------------------

def _setup_logging() -> logging.Logger:
    lg = logging.getLogger("ordenar")
    if lg.handlers:
        return lg
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(message)s"))
    lg.addHandler(console)
    try:
        fh = logging.FileHandler(BASE_DIR / CFG["rutas"]["log"], encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        lg.addHandler(fh)
    except Exception:
        pass
    return lg


log = _setup_logging()


# ---------------------------------------------------------------------------
# Utilidades generales
# ---------------------------------------------------------------------------

def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(state: dict):
    try:
        atomic_write(STATE_FILE, json.dumps(state, ensure_ascii=False, indent=2, default=str).encode("utf-8"), backup=True)
    except Exception as exc:
        log.debug(f"No se pudo guardar el estado: {exc}")


_CHILD_PROCESSES: set[subprocess.Popen] = set()


def _terminate_children():
    for child in list(_CHILD_PROCESSES):
        try:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
        except Exception:
            pass
    _CHILD_PROCESSES.clear()


atexit.register(_terminate_children)


def run_cmd(cmd: list, cwd: str | None = None, label: str | None = None, has_fallback: bool = False) -> bool:
    """Ejecuta un comando. La salida normal se ve en consola; stderr se guarda y, si falla,
    se muestran sus últimas líneas para saber el error real."""
    cmd = [str(c) for c in cmd]
    name = label or Path(cmd[0]).name
    log.info("[EJECUTANDO] " + " ".join(shlex.quote(c) for c in cmd))
    tail: deque[str] = deque(maxlen=25)
    try:
        child_env = os.environ.copy()
        child_env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(cmd, cwd=cwd, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", env=child_env)
        _CHILD_PROCESSES.add(proc)
    except FileNotFoundError:
        log.error(f"[ERROR] No encontré el programa '{cmd[0]}'. Revisa que esté instalado, "
                  f"en el PATH o con su ruta en config.json.")
        return False
    assert proc.stderr is not None
    for line in proc.stderr:
        line = line.rstrip()
        if line:
            tail.append(line)
            log.debug(f"[{name}] {line}")
    rc = proc.wait()
    _CHILD_PROCESSES.discard(proc)
    if rc != 0 and has_fallback:
        reason = next((ln for ln in tail if "nvenc" in ln.lower() or "cuda" in ln.lower()), tail[-1] if tail else "")
        log.warning(f"[AVISO] {name} falló (código {rc}): {reason}")
    elif rc != 0:
        log.error(f"[ERROR] {name} terminó con código {rc}")
        for ln in tail:
            log.error(f"    | {ln}")
    return rc == 0


def probe_media(path: Path) -> dict:
    """Ancho, alto, fps (fracción), duración y si tiene audio/video, usando ffprobe."""
    info = {"width": 1080, "height": 1920, "fps_num": 30, "fps_den": 1,
            "duration": 0.0, "has_audio": None, "has_video": None}
    try:
        res = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries",
             "stream=codec_type,width,height,r_frame_rate:format=duration",
             "-of", "json", str(path)],
            text=True, capture_output=True, encoding="utf-8", errors="replace",
        )
        if res.returncode != 0:
            log.warning(f"[AVISO] ffprobe no pudo leer '{path.name}': {res.stderr.strip()[-300:]}")
            return info
        data = json.loads(res.stdout or "{}")
        streams = data.get("streams") or []
        vids = [s for s in streams if s.get("codec_type") == "video"]
        info["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
        info["has_video"] = bool(vids)
        if vids:
            v = vids[0]
            info["width"] = int(v.get("width") or info["width"])
            info["height"] = int(v.get("height") or info["height"])
            num, _, den = str(v.get("r_frame_rate") or "30/1").partition("/")
            if int(num or 0) > 0:
                info["fps_num"], info["fps_den"] = int(num), int(den or 1) or 1
        info["duration"] = float((data.get("format") or {}).get("duration") or 0.0)
    except FileNotFoundError:
        log.warning(f"[AVISO] No encontré ffprobe ('{FFPROBE}'); uso valores por defecto.")
    except Exception as exc:
        log.warning(f"[AVISO] ffprobe falló con '{path}': {exc}")
    return info


def _safe_output(path: Path) -> Path:
    """Si el archivo existe y está bloqueado (p. ej. abierto en Premiere), devuelve un nombre
    alternativo con marca de tiempo para no fallar a mitad de un lote."""
    if not path.exists():
        return path
    try:
        with open(path, "r+b"):
            pass
        return path
    except OSError:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        alt = path.with_name(f"{path.stem}_{stamp}{path.suffix}")
        log.warning(f"[AVISO] '{path.name}' está en uso (¿abierto en Premiere?). Lo guardo como '{alt.name}'.")
        return alt


def _parse_sec_value(val, default: float = 0.25) -> float:
    if isinstance(val, (int, float)):
        return max(0.01, float(val))
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)", str(val))
    return max(0.01, float(m.group(1))) if m else default


def resolve_video_path(raw_name: str | None) -> Path | None:
    if raw_name:
        cleaned = raw_name.strip().strip('"').strip("'")
        low = cleaned.lower()
        if low in {"ultimo", "último", "el ultimo", "el último", "ultimo video", "último video", "mismo", "lo mismo"}:
            last_vid = load_state().get("last_video")
            if last_vid and Path(last_vid).exists():
                return Path(last_vid)
        p = Path(cleaned)
        if not p.is_absolute():
            p = BASE_DIR / p
        return p

    last_vid = load_state().get("last_video")
    if last_vid and Path(last_vid).exists():
        return Path(last_vid)

    candidates = [
        f for f in BASE_DIR.iterdir()
        if f.is_file() and f.suffix.lower() in {".mp4", ".mkv", ".mov", ".webm", ".m4v"}
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda f: f.stat().st_mtime)


def _xml_children(el, tag: str) -> list:
    return [c for c in el.childNodes if c.nodeType == c.ELEMENT_NODE and c.tagName == tag]


def _xml_text(el, tag: str, default: str | None = None) -> str | None:
    nodes = _xml_children(el, tag)
    if nodes and nodes[0].firstChild and nodes[0].firstChild.nodeValue is not None:
        return nodes[0].firstChild.nodeValue.strip()
    return default


def _clip_fps(clip, default: float = 30.0) -> float:
    rates = _xml_children(clip, "rate")
    if not rates:
        return default
    try:
        tb = float(_xml_text(rates[0], "timebase", str(default)))
    except ValueError:
        return default
    ntsc = (_xml_text(rates[0], "ntsc", "FALSE") or "").upper() == "TRUE"
    return max(1.0, tb * 1000 / 1001 if ntsc else tb)


def _video_tracks(dom) -> list:
    seqs = dom.getElementsByTagName("sequence")
    if not seqs:
        return []
    media = _xml_children(seqs[0], "media")
    if not media:
        return []
    video = _xml_children(media[0], "video")
    return _xml_children(video[0], "track") if video else []


def _fmt_mmss(t: float) -> str:
    t = max(0.0, float(t))
    return f"{int(t // 60):02d}:{t % 60:04.1f}"


# ---------------------------------------------------------------------------
# LLM local (Ollama / OpenAI-compatible) — helper único
# ---------------------------------------------------------------------------

def _llm_chat(system_prompt: str, user_text: str, timeout: float | None = None) -> str | None:
    """Devuelve el texto de la respuesta del LLM o None si está desactivado / no responde."""
    lcfg = CFG["llm"]
    if not lcfg.get("usar", False):
        return None
    try:
        import urllib.request
        messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_text}]
        if lcfg["modo"] == "openai":
            payload = {"model": lcfg["modelo"], "temperature": 0.1, "messages": messages}
        else:
            payload = {"model": lcfg["modelo"], "stream": False, "options": {"temperature": 0.1}, "messages": messages}
        req = urllib.request.Request(lcfg["url"], data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=float(timeout or lcfg["timeout_seg"])) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if lcfg["modo"] == "openai":
            return data.get("choices", [{}])[0].get("message", {}).get("content", "")
        return data.get("message", {}).get("content", "")
    except Exception as exc:
        log.debug(f"LLM no disponible o respuesta inválida ({exc}).")
        return None


# ---------------------------------------------------------------------------
# Seguimiento de sujeto -> keyframes Motion en XMEML
# ---------------------------------------------------------------------------

def _even(n) -> int:
    return max(2, int(n) // 2 * 2)


def _gray_frame_stream(video: Path, info: dict, every: int, width: int):
    """Devuelve (generador de fotogramas uint8 HxW, w, h, fps_muestreo)."""
    fps = info["fps_num"] / max(1, info["fps_den"])
    sample_fps = max(0.5, fps / max(1, every))
    w = _even(width)
    h = _even(round(w * info["height"] / max(1, info["width"])))
    cmd = [FFMPEG, "-v", "error", "-i", str(video), "-an", "-sn",
           "-vf", f"fps={sample_fps:.4f},scale={w}:{h},format=gray", "-f", "rawvideo", "-"]

    def gen():
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            _CHILD_PROCESSES.add(proc)
        except FileNotFoundError:
            log.error(f"[ERROR] No encontré ffmpeg ('{FFMPEG}') para el seguimiento.")
            return
        size = w * h
        try:
            while True:
                buf = proc.stdout.read(size)
                if len(buf) < size:
                    break
                yield np.frombuffer(buf, dtype=np.uint8).reshape(h, w)
        finally:
            try:
                proc.stdout.close()
                proc.kill()
            except Exception:
                pass
            proc.wait()
            _CHILD_PROCESSES.discard(proc)

    return gen(), w, h, sample_fps


def _fill_nan(a: np.ndarray):
    idx = np.arange(len(a))
    ok = ~np.isnan(a)
    if not ok.any():
        return None
    return np.interp(idx, idx[ok], a[ok])


def _moving_average(a: np.ndarray, win: int) -> np.ndarray:
    win = max(1, min(int(win), len(a)))
    if win <= 1 or len(a) < 2:
        return a.copy()
    pad = win // 2
    ap = np.pad(a, (pad, win - 1 - pad), mode="edge")
    return np.convolve(ap, np.ones(win) / win, mode="valid")


def _deadzone(a: np.ndarray, dz: float) -> np.ndarray:
    """Ignora movimientos menores a 'dz' (microtemblores) sin crear saltos."""
    out = a.copy()
    cur = float(a[0])
    for i, v in enumerate(a):
        d = float(v) - cur
        if abs(d) > dz:
            cur = float(v) - np.sign(d) * dz
        out[i] = cur
    return out


def _ema_zero_phase(a: np.ndarray, alpha: float = 0.3) -> np.ndarray:
    f, b = a.copy(), a.copy()
    for i in range(1, len(a)):
        f[i] = alpha * a[i] + (1 - alpha) * f[i - 1]
    for i in range(len(a) - 2, -1, -1):
        b[i] = alpha * a[i] + (1 - alpha) * b[i + 1]
    return (f + b) / 2


def analyze_subject_track(video: Path, info: dict | None = None) -> dict | None:
    """Trayectoria suavizada del sujeto: {"t","x","y" (0..1),"metodo"} o None (= sin keyframes)."""
    tc = CFG["seguimiento"]
    method = str(tc.get("metodo", "auto")).lower()
    if method == "centro":
        log.info("[SEGUIMIENTO] metodo=centro: no se generan keyframes (encuadre estático).")
        return None
    info = info or probe_media(video)
    if info.get("has_video") is False:
        return None

    cascade = None
    if method in ("auto", "cara"):
        try:
            import cv2
            cc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
            if not cc.empty():
                cascade = cc
        except Exception:
            cascade = None
        if cascade is None:
            log.info("[SEGUIMIENTO] OpenCV no disponible: uso diferencia de fotogramas (movimiento).")
    use_motion = method in ("auto", "movimiento") or (method == "cara" and cascade is None)

    frames, w, h, sample_fps = _gray_frame_stream(video, info, int(tc["cada_n_frames"]), int(tc["ancho_analisis"]))
    thr = int(tc["umbral_movimiento"])
    min_frac = float(tc["min_fraccion_movimiento"])
    xs, ys, prev = [], [], None
    n_face = n_motion = n_scene_jumps = 0
    for frame in frames:
        pos = None
        scene_jump = False
        frame_diff = None
        if prev is not None:
            frame_diff = np.abs(frame.astype(np.int16) - prev.astype(np.int16))
            scene_jump = float(frame_diff.mean()) / 255.0 >= 0.22
            if scene_jump:
                n_scene_jumps += 1
        # No fijar el sujeto ni generar zoom en el fotograma de un corte brusco.
        if cascade is not None and not scene_jump:
            rects = cascade.detectMultiScale(frame, 1.1, 5, minSize=(max(12, w // 24),) * 2)
            if len(rects):
                x, y, fw, fh = max(rects, key=lambda r: r[2] * r[3])
                pos = ((x + fw / 2) / w, (y + fh / 2) / h)
                n_face += 1
        if pos is None and use_motion and prev is not None and not scene_jump:
            diff = frame_diff > thr
            if diff.mean() >= min_frac:
                yy, xx = np.nonzero(diff)
                pos = (float(np.median(xx)) / w, float(np.median(yy)) / h)
                n_motion += 1
        prev = frame
        xs.append(pos[0] if pos else np.nan)
        ys.append(pos[1] if pos else np.nan)

    if not xs or (n_face + n_motion) == 0:
        log.warning("[AVISO] Seguimiento: no se detectó sujeto; se deja el encuadre estático (centro).")
        return None

    x = _fill_nan(np.array(xs, dtype=float))
    y = _fill_nan(np.array(ys, dtype=float))
    win = max(3, int(float(tc["suavizado_seg"]) * sample_fps)) | 1
    dz = float(tc["zona_muerta"])

    def smooth(a):
        return np.clip(_ema_zero_phase(_deadzone(_moving_average(a, win), dz)), 0.0, 1.0)

    t = np.arange(len(xs)) / sample_fps
    log.info(f"[SEGUIMIENTO] {len(xs)} muestras (caras={n_face}, movimiento={n_motion}, "
             f"cambios_escena={n_scene_jumps}) en {video.name}")
    return {"t": t, "x": smooth(x), "y": smooth(y), "metodo": "cara" if n_face >= n_motion else "movimiento"}


# ----- CALIBRACIÓN: coordenadas Premiere y estructura Motion (todo aislado aquí) -----

def motion_center_value(shift_x: float, shift_y: float) -> tuple[float, float]:
    m = CFG["motion"]
    h = float(m["centro_origen"]) + shift_x * float(m["centro_factor"]) * (-1 if m["invertir_h"] else 1)
    v = float(m["centro_origen"]) + shift_y * float(m["centro_factor"]) * (-1 if m["invertir_v"] else 1)
    return round(h, 5), round(v, 5)


def motion_scale_value(scale: float) -> float:
    return round(scale * float(CFG["motion"]["escala_base"]) / 1.0, 3)


def _txt(dom, tag: str, val) -> "minidom.Element":
    el = dom.createElement(tag)
    el.appendChild(dom.createTextNode(str(val)))
    return el


def build_motion_filter(dom, keyframes: list[dict]) -> "minidom.Element":
    filt = dom.createElement("filter")
    eff = dom.createElement("effect")
    for tag, val in [("name", "Basic Motion"), ("effectid", "basic"), ("effectcategory", "motion"),
                     ("effecttype", "motion"), ("mediatype", "video")]:
        eff.appendChild(_txt(dom, tag, val))

    first = keyframes[0]
    p_scale = dom.createElement("parameter")
    for tag, val in [("parameterid", "scale"), ("name", "Scale"), ("valuemin", 0), ("valuemax", 1000),
                     ("value", motion_scale_value(first["scale"]))]:
        p_scale.appendChild(_txt(dom, tag, val))
    for kf in keyframes:
        k = dom.createElement("keyframe")
        k.appendChild(_txt(dom, "when", kf["when"]))
        k.appendChild(_txt(dom, "value", motion_scale_value(kf["scale"])))
        p_scale.appendChild(k)
    eff.appendChild(p_scale)

    def center_value(sx, sy):
        hh, vv = motion_center_value(sx, sy)
        v = dom.createElement("value")
        v.appendChild(_txt(dom, "horiz", hh))
        v.appendChild(_txt(dom, "vert", vv))
        return v

    p_center = dom.createElement("parameter")
    p_center.appendChild(_txt(dom, "parameterid", "center"))
    p_center.appendChild(_txt(dom, "name", "Center"))
    p_center.appendChild(center_value(*first["shift"]))
    for kf in keyframes:
        k = dom.createElement("keyframe")
        k.appendChild(_txt(dom, "when", kf["when"]))
        k.appendChild(center_value(*kf["shift"]))
        p_center.appendChild(k)
    eff.appendChild(p_center)
    filt.appendChild(eff)
    return filt


def build_clip_keyframes(track: dict, scale: float, fps: float, in_f: int, out_f: int) -> list[dict]:
    tc = CFG["seguimiento"]
    mode = str(CFG["motion"]["tiempo_keyframe"]).lower()
    step = max(1, int(round(float(tc["keyframe_cada_seg"]) * fps)))
    frames = list(range(in_f, out_f + 1, step))
    if frames[-1] != out_f:
        frames.append(out_f)
    follow_v = float(tc["seguir_vertical"])
    kfs = []
    span = max(1, out_f - in_f)
    zoom_max = max(1.0, float(CFG.get("layout", {}).get("zoom_suave", 1.0)))
    for f in frames:
        t = f / fps
        nx = float(np.interp(t, track["t"], track["x"]))
        ny = float(np.interp(t, track["t"], track["y"]))
        progress = (f - in_f) / span
        dynamic_scale = scale * (1.0 + (zoom_max - 1.0) * np.sin(np.pi * progress))
        dynamic_lim = max(0.0, (dynamic_scale - 1.0) / 2.0)
        sx = float(np.clip((0.5 - nx) * dynamic_scale, -dynamic_lim, dynamic_lim))
        sy = float(np.clip((0.5 - ny) * dynamic_scale * follow_v, -dynamic_lim, dynamic_lim))
        kfs.append({"when": (f - in_f) if mode == "clip" else f, "scale": dynamic_scale, "shift": (sx, sy)})
    return kfs


def _commit_xmeml(xml_path: Path, data: bytes) -> str:
    """Valida el XML candidato en un temporal antes de reemplazar el archivo final."""
    xml_path = Path(xml_path).expanduser().resolve()
    xml_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{xml_path.stem}.check_", suffix=".xml", dir=str(xml_path.parent))
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        tmp.write_bytes(data)
        problems = validate_xmeml(tmp)
        if problems:
            raise ValueError("XMEML rechazado antes de guardar: " + "; ".join(problems))
    finally:
        tmp.unlink(missing_ok=True)
    return atomic_write(xml_path, data, backup=True)


def inject_motion_keyframes(xml_path: Path, track: dict, fmt: str = "original") -> bool:
    if not xml_path.exists() or not track:
        return False
    try:
        dom = minidom.parse(str(xml_path))
        main = None
        for tr in _video_tracks(dom):
            clips = _xml_children(tr, "clipitem")
            if clips and not all((c.getAttribute("id") or "").startswith("subs-") for c in clips):
                main = tr
                break
        if main is None:
            log.warning(f"[AVISO] No hay pista de video principal en {xml_path.name}; sin keyframes.")
            return False
        scale = float(CFG["seguimiento"]["escala"].get(fmt, CFG["seguimiento"]["escala"]["original"]))
        n = 0
        for clip in _xml_children(main, "clipitem"):
            for old in _xml_children(clip, "filter"):
                effs = _xml_children(old, "effect")
                if effs and _xml_text(effs[0], "effectid") == "basic":
                    clip.removeChild(old)
            try:
                in_f = int(float(_xml_text(clip, "in", "0")))
                out_f = int(float(_xml_text(clip, "out", "0")))
            except ValueError:
                continue
            if out_f <= in_f:
                continue
            kfs = build_clip_keyframes(track, scale, _clip_fps(clip), in_f, out_f)
            filt = build_motion_filter(dom, kfs)
            links = _xml_children(clip, "link")
            if links:
                clip.insertBefore(filt, links[0])
            else:
                clip.appendChild(filt)
            n += 1
        _commit_xmeml(xml_path, dom.toxml(encoding="utf-8"))
        log.info(f"[OK] Seguimiento ({track['metodo']}, escala {scale:.2f}): keyframes Motion en {n} clips de {xml_path.name}")
        return n > 0
    except Exception as exc:
        log.warning(f"[AVISO] No se pudieron inyectar keyframes en '{xml_path}': {exc}")
        return False


# ---------------------------------------------------------------------------
# Cortes de silencios (auto-editor) y fades
# ---------------------------------------------------------------------------

def _inject_fades_into_premiere_xml(xml_path: Path, fade_sec: float = 0.25) -> bool:
    if not xml_path.exists():
        return False
    try:
        dom = minidom.parse(str(xml_path))
        added = 0
        for track in _video_tracks(dom):
            if any((t.getAttribute("id") or "").startswith("fade-") for t in _xml_children(track, "transitionitem")):
                continue
            for clip in _xml_children(track, "clipitem"):
                try:
                    start = int(float(_xml_text(clip, "start", "-1")))
                    end = int(float(_xml_text(clip, "end", "-1")))
                except ValueError:
                    continue
                if start < 0 or end <= start:
                    continue
                fps = _clip_fps(clip)
                rates = _xml_children(clip, "rate")
                eff_f = min(max(1, int(round(fade_sec * fps))), max(1, (end - start) // 2))
                cid = clip.getAttribute("id") or str(id(clip))

                for alignment, t0, t1, where in [
                    ("start-black", start, start + eff_f, "before"),
                    ("end-black", end - eff_f, end, "after"),
                ]:
                    tr = dom.createElement("transitionitem")
                    tr.setAttribute("id", f"fade-{'in' if where == 'before' else 'out'}-{cid}")
                    for tag, val in [("start", t0), ("end", t1), ("alignment", alignment)]:
                        el = dom.createElement(tag)
                        el.appendChild(dom.createTextNode(str(val)))
                        tr.appendChild(el)
                    if rates:
                        tr.appendChild(rates[0].cloneNode(True))
                    eff = dom.createElement("effect")
                    for tag, val in [
                        ("name", "Cross Dissolve"), ("effectid", "Cross Dissolve"),
                        ("effectcategory", "Dissolve"), ("effecttype", "transition"),
                        ("mediatype", "video"),
                    ]:
                        el = dom.createElement(tag)
                        el.appendChild(dom.createTextNode(val))
                        eff.appendChild(el)
                    tr.appendChild(eff)
                    if where == "before":
                        track.insertBefore(tr, clip)
                    elif clip.nextSibling:
                        track.insertBefore(tr, clip.nextSibling)
                    else:
                        track.appendChild(tr)
                    added += 1

        _commit_xmeml(xml_path, dom.toxml(encoding="utf-8"))
        log.info(f"[OK] {added} transiciones de fade ({fade_sec:.2f}s) añadidas al XML: {xml_path.name}")
        return True
    except Exception as exc:
        log.warning(f"[AVISO] No se pudieron añadir fades al XML '{xml_path}': {exc}")
        return False


def _render_fade_video(xml_path: Path, video: Path, out_mp4: Path, fade_sec: float = 0.25) -> bool:
    if not xml_path.exists() or not video.exists():
        return False
    try:
        dom = minidom.parse(str(xml_path))
        tracks = _video_tracks(dom)
        segments: list[tuple[float, float]] = []
        for clip in (_xml_children(tracks[0], "clipitem") if tracks else []):
            fps = _clip_fps(clip)
            i_val, o_val = _xml_text(clip, "in"), _xml_text(clip, "out")
            if i_val is None or o_val is None:
                continue
            st_s = max(0.0, float(i_val) / fps)
            en_s = max(st_s + 0.05, float(o_val) / fps)
            segments.append((st_s, en_s))
        if not segments:
            log.warning(f"[AVISO] No encontré tramos de video en {xml_path.name}; no se renderiza el video con fades.")
            return False

        has_audio = bool(probe_media(video)["has_audio"])
        parts, concat_inputs = [], []
        for i, (st_s, en_s) in enumerate(segments):
            dur = max(0.1, en_s - st_s)
            f_d = min(fade_sec, dur / 2.2)
            out_st = max(0.0, dur - f_d)
            parts.append(
                f"[0:v]trim=start={st_s:.3f}:end={en_s:.3f},setpts=PTS-STARTPTS,"
                f"fade=t=in:st=0:d={f_d:.3f},fade=t=out:st={out_st:.3f}:d={f_d:.3f}[v{i}]"
            )
            pair = f"[v{i}]"
            if has_audio:
                parts.append(
                    f"[0:a]atrim=start={st_s:.3f}:end={en_s:.3f},asetpts=PTS-STARTPTS,"
                    f"afade=t=in:st=0:d={f_d:.3f},afade=t=out:st={out_st:.3f}:d={f_d:.3f}[a{i}]"
                )
                pair += f"[a{i}]"
            concat_inputs.append(pair)

        a_flag = 1 if has_audio else 0
        out_labels = "[vout][aout]" if has_audio else "[vout]"
        filter_complex = ";".join(parts) + f";{''.join(concat_inputs)}concat=n={len(segments)}:v=1:a={a_flag}{out_labels}"
        maps = ["-map", "[vout]"] + (["-map", "[aout]", "-c:a", "aac"] if has_audio else [])

        base = [FFMPEG, "-y", "-i", str(video), "-filter_complex", filter_complex, *maps]
        fps_setting = str(CFG.get("shorts", {}).get("salida_fps", "Original"))
        fps_args = ["-r", fps_setting.split()[0]] if fps_setting in {"30 FPS", "60 FPS"} else []
        for codec in (["-c:v", "h264_nvenc", "-preset", "p4"], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]):
            if run_cmd([*base, *codec, *fps_args, "-pix_fmt", "yuv420p", str(out_mp4), "-loglevel", "error"],
                       label="ffmpeg (fades)", has_fallback="nvenc" in codec[1]):
                return True
            log.warning("[AVISO] Reintentando el render de fades con libx264 (CPU)...")
        return False
    except Exception as exc:
        log.warning(f"[AVISO] Error renderizando video con fades: {exc}")
        return False


def cmd_cortar(video: Path, margin: str = "0.25s", threshold: str = "4%",
               fade: bool = False, fade_duration: str = "0.25s", tracking: bool = False) -> dict:
    if not video.exists():
        log.error(f"[ERROR] No encontré el archivo: {video}")
        return {}
    info = probe_media(video)
    if info["has_audio"] is False:
        log.error(f"[ERROR] '{video.name}' no tiene pista de audio: no se pueden detectar silencios. "
                  f"Se omite el corte.")
        return {}
    out_dir = _active_work_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_xml = _safe_output(out_dir / f"{video.stem}.xml")
    ok = run_cmd([AUTO_EDITOR, str(video), "--export", "premiere",
                  "--edit", f"audio:threshold={threshold}", "--margin", margin,
                  "-o", str(out_xml)], label="auto-editor")
    if not ok or not out_xml.exists():
        return {}

    result = {"xml": str(out_xml)}
    if fade:
        f_sec = _parse_sec_value(fade_duration, default=0.25)
        _inject_fades_into_premiere_xml(out_xml, fade_sec=f_sec)
        if CFG["cortes"].get("generar_video_fade", True):
            fade_mp4 = _safe_output(out_dir / f"{video.stem}_fade.mp4")
            if _render_fade_video(out_xml, video, fade_mp4, fade_sec=f_sec):
                result["fade_video"] = str(fade_mp4)
    if tracking:
        track = analyze_subject_track(video, info)
        if track and inject_motion_keyframes(out_xml, track, "original"):
            result["seguimiento"] = track["metodo"]
    return result


# ---------------------------------------------------------------------------
# Subtítulos: transcripción (worker) + capa animada con transparencia
# ---------------------------------------------------------------------------

def _parse_srt_blocks(srt_path: Path) -> list[tuple[int, float, float, str]]:
    if not srt_path.exists():
        return []
    raw = srt_path.read_text(encoding="utf-8", errors="ignore")
    blocks = []
    for chunk in re.split(r"\r?\n\s*\r?\n", raw.strip()):
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        idx_num = len(blocks) + 1
        time_line_idx = 1 if re.match(r"^\d+$", lines[0]) and len(lines) >= 3 else 0
        if re.match(r"^\d+$", lines[0]):
            idx_num = int(lines[0])
        m = re.match(
            r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})",
            lines[time_line_idx],
        )
        if not m:
            continue
        st = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000.0
        en = int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7)) + int(m.group(8)) / 1000.0
        blocks.append((idx_num, st, en, " ".join(lines[time_line_idx + 1:])))
    return blocks


def _words_json_path(srt_path: Path) -> Path:
    return srt_path.with_suffix(".words.json")


def _load_words_json(path: Path) -> dict | None:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.debug(f"No se pudo leer {path.name}: {exc}")
    return None


def _match_words(entries: list, data: dict | None) -> dict[int, list]:
    if not data:
        return {}
    by_key = {int(round(b["start"] * 100)): b for b in data.get("blocks", []) if b.get("words")}
    out = {}
    for idx, st, _, _ in entries:
        k = int(round(st * 100))
        for kk in (k, k - 1, k + 1):
            if kk in by_key:
                out[idx] = by_key[kk]["words"]
                break
    return out


def _resolve_style(name: str | None) -> tuple[str, dict]:
    styles = CFG["estilos_subtitulos"]
    key = name if name in styles else CFG["subtitulos"].get("estilo", "normal")
    key = key if key in styles else "normal"
    base = DEFAULT_CONFIG["estilos_subtitulos"]["normal"]
    return key, {**base, **styles.get(key, {})}


def _animated_styles() -> list[str]:
    return [k for k, v in CFG["estilos_subtitulos"].items() if str(v.get("animacion", "pop")) != "ninguna"]


def _ass_color(hex6: str, alpha: str = "00") -> str:
    h = str(hex6).strip().lstrip("#").upper().rjust(6, "0")[-6:]
    return f"&H{alpha}{h[4:6]}{h[2:4]}{h[0:2]}"


def _ass_time(t: float) -> str:
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02}:{s:02}.{cs:02}"


_ANIMATIONS = {
    "pop": (75, 108, 120, 80, 90),
    "pop_fuerte": (55, 118, 110, 100, 70),
}


def _ass_clean(txt: str, upper: bool) -> str:
    c = txt.replace("\\", "/").replace("{", "(").replace("}", ")").strip()
    return c.upper() if upper else c


def _build_ass(entries: list, path: Path, width: int, height: int, style: dict,
               words_map: dict | None = None, highlight: bool = False):
    vertical = height >= width
    font_size = int(round(width * style["tam_vertical"])) if vertical else int(round(height * style["tam_horizontal"]))
    outline = max(2, int(round(font_size * float(style["contorno"]))))
    shadow = max(1, int(round(font_size * 0.03)))
    pos_x = width // 2
    pos_y = int(round(height * (style["pos_vertical"] if vertical else style["pos_horizontal"])))
    margin_lr = int(round(width * 0.06))
    bold = -1 if style.get("negrita", True) else 0
    anim = _ANIMATIONS.get(style.get("animacion", "pop"))
    upper = bool(style.get("mayusculas"))
    words_map = words_map or {}
    base_tag = f"{{\\1c{_ass_color(style['color'])}&}}"
    hl_tag = f"{{\\1c{_ass_color(style.get('color_resaltado', 'FFD400'))}&}}"

    header = (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {width}\nPlayResY: {height}\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Sub,{style['fuente']},{font_size},{_ass_color(style['color'])},{_ass_color(style['color'])},"
        f"{_ass_color(style['color_contorno'])},&H80000000,{bold},0,0,0,100,100,0,0,1,{outline},{shadow},"
        f"5,{margin_lr},{margin_lr},0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    def tags_for(dur_s: float, first: bool) -> str:
        tags = f"\\an5\\pos({pos_x},{pos_y})"
        if anim and first:
            s0, s1, pop_max, settle_ms, fade_ms = anim
            dur_ms = int(dur_s * 1000)
            pop = min(pop_max, max(40, dur_ms // 3))
            settle = min(pop + settle_ms, max(pop + 1, dur_ms - 1))
            tags += (f"\\fad({min(fade_ms, pop)},0)\\fscx{s0}\\fscy{s0}"
                     f"\\t(0,{pop},\\fscx{s1}\\fscy{s1})\\t({pop},{settle},\\fscx100\\fscy100)")
        return tags

    lines = []
    for idx, st, en, txt in entries:
        if en <= st:
            en = st + 0.2
        words = words_map.get(idx) if highlight else None
        if words:
            toks = [_ass_clean(w["t"], upper) for w in words]
            toks[-1] = re.sub(r"(?<!\.)\.$", "", re.sub(r"[,;:]+$", "", toks[-1]))
            if not any(toks):
                continue
            starts = [st]
            for w in words[1:]:
                starts.append(max(starts[-1], min(float(w["s"]), en)))
            ends = starts[1:] + [en]
            for i, (s_i, e_i) in enumerate(zip(starts, ends)):
                if e_i - s_i < 0.02:
                    continue
                text = " ".join((hl_tag + tok + base_tag) if j == i else tok for j, tok in enumerate(toks))
                lines.append(f"Dialogue: 0,{_ass_time(s_i)},{_ass_time(e_i)},Sub,,0,0,0,,"
                             f"{{{tags_for(e_i - s_i, first=(i == 0))}}}{text}")
            continue
        clean = _ass_clean(txt, False)
        clean = re.sub(r"[,;:]+$", "", clean)
        clean = re.sub(r"(?<!\.)\.$", "", clean)
        if upper:
            clean = clean.upper()
        if not clean:
            continue
        lines.append(f"Dialogue: 0,{_ass_time(st)},{_ass_time(en)},Sub,,0,0,0,,{{{tags_for(en - st, True)}}}{clean}")

    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")


def _run_whisper(video: Path, out_srt: Path, max_words: int, words_json: Path | None = None) -> bool:
    if not WORKER_FILE.exists():
        log.error(f"[ERROR] Falta {WORKER_FILE.name} junto a ordenar.py ({WORKER_FILE}).")
        return False
    log.debug(f"[WHISPER] Usando worker: {WORKER_FILE}")
    wcfg = CFG["whisper"]
    runner = list(CFG["herramientas"]["whisper_python"])
    if runner == ["py", "-3.12"] or os.environ.get("BROWNIE_USE_CURRENT_PYTHON", "").lower() in {"1", "true", "yes"}:
        runner = [sys.executable]
    if not runner:
        log.warning(f"[AVISO] whisper_python está vacío; uso el Python actual ({sys.executable}) para Whisper.")
        runner = [sys.executable]
    elif not shutil.which(runner[0]) and not Path(runner[0]).is_file():
        log.warning(f"[AVISO] No encontré '{runner[0]}'; uso el Python actual ({sys.executable}) para Whisper.")
        runner = [sys.executable]
    cmd = [*runner, "-u", str(WORKER_FILE), str(video), str(out_srt),
           "--model", wcfg["modelo"], "--max-words", str(max_words), "--language", wcfg["idioma"],
           "--max-seg", str(wcfg["max_seg_bloque"]), "--pause", str(wcfg["pausa_corte"]),
           "--min-dur", str(wcfg["min_dur_bloque"]), "--ffmpeg", FFMPEG, "--ffprobe", FFPROBE,
           "--device", str(wcfg.get("device", "auto"))]
    vocab = CFG["whisper"].get("vocabulario", [])
    if vocab:
        cmd += ["--initial-prompt", ", ".join(map(str, vocab))]
    fillers = CFG["whisper"].get("muletillas", [])
    if fillers:
        cmd += ["--fillers", ", ".join(map(str, fillers))]
    if words_json:
        cmd += ["--words-json", str(words_json)]
    if not wcfg.get("word_timestamps", True):
        cmd.append("--no-word-timestamps")
    return run_cmd(cmd, label="whisper_worker") and out_srt.exists()


def cmd_subtitular(video: Path, max_words: int = 6, out_dir: Path | None = None,
                   style: str | None = None, highlight: bool | None = None) -> dict:
    if not video.exists():
        log.error(f"[ERROR] No encontré el video: {video}")
        return {}
    info = probe_media(video)
    if info["has_audio"] is False:
        log.error(f"[ERROR] '{video.name}' no tiene pista de audio.")
        return {}
    target_dir = out_dir or _active_work_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    out_srt = _safe_output(target_dir / f"{video.stem}.srt")
    words_path = _words_json_path(out_srt)
    settings = {"model": CFG["whisper"]["modelo"], "language": CFG["whisper"]["idioma"],
                "max_words": max_words, "max_seg": CFG["whisper"]["max_seg_bloque"],
                "pause": CFG["whisper"]["pausa_corte"], "vocabulario": CFG["whisper"].get("vocabulario", [])}
    key = cache_fingerprint(video, settings)
    if out_srt.exists() and out_srt.stat().st_size:
        log.info(f"[CACHE] Reutilizando SRT existente: {out_srt.name}")
    elif cache_restore(_cache_dir(), key, out_srt, words_path):
        log.info(f"[CACHE] Transcripción recuperada: {video.name}")
    else:
        if not _run_whisper(video, out_srt, max_words, words_json=words_path):
            return {}
        cache_store(_cache_dir(), key, out_srt, words_path)
    log.info(f"[OK] SRT editable listo: {out_srt}")
    return {"srt": str(out_srt)}


# ---------------------------------------------------------------------------
# Shorts: selección de momentos (híbrida RMS + transcripción + LLM) y generación
# ---------------------------------------------------------------------------

def _get_audio_energy_windows(video: Path, win_sec: float = 1.0) -> np.ndarray:
    fd, tmp = tempfile.mkstemp(suffix=".wav", prefix="energia_")
    os.close(fd)
    wav_path = Path(tmp)
    try:
        res = subprocess.run(
            [FFMPEG, "-y", "-i", str(video), "-ac", "1", "-ar", "16000", "-vn", str(wav_path), "-loglevel", "error"],
            text=True, capture_output=True, encoding="utf-8", errors="replace",
        )
        if res.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size == 0:
            log.warning(f"[AVISO] No se pudo extraer el audio para buscar momentos: {res.stderr.strip()[-300:]}")
            return np.array([])
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
    finally:
        try:
            wav_path.unlink(missing_ok=True)
        except Exception:
            pass

    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    if samples.size == 0:
        return np.array([])
    step = max(1, int(sr * win_sec))
    trim_len = (samples.size // step) * step
    if trim_len == 0:
        return np.array([float(np.sqrt(np.mean(samples ** 2)))])
    return np.sqrt(np.mean(samples[:trim_len].reshape(-1, step) ** 2, axis=1))


def _transcribe_for_analysis(video: Path) -> dict | None:
    settings = {"purpose": "shorts_analysis", "model": CFG["whisper"]["modelo"],
                "language": CFG["whisper"]["idioma"], "word_timestamps": CFG["whisper"].get("word_timestamps", True),
                "vocabulario": CFG["whisper"].get("vocabulario", []), "fillers": CFG["whisper"].get("muletillas", [])}
    key = cache_fingerprint(video, settings)
    folder = _cache_dir() / "analysis" / key
    srt, js = folder / "analysis.srt", folder / "analysis.words.json"
    if srt.is_file() and js.is_file():
        log.info(f"[CACHE] Análisis de transcripción recuperado: {video.name}")
        return _load_words_json(js)
    folder.mkdir(parents=True, exist_ok=True)
    log.info("[SHORTS] Transcribiendo el video completo para puntuar momentos (puede tardar)...")
    if not _run_whisper(video, srt, 3, words_json=js):
        log.warning("[AVISO] No se pudo transcribir para el análisis; puntúo solo por audio (RMS).")
        return None
    return _load_words_json(js)


def _speech_features(words: list, n_bins: int, norm_rms: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    dens = np.zeros(n_bins)
    punct = np.zeros(n_bins)
    for t, s, _ in words:
        b = int(s)
        if 0 <= b < n_bins:
            dens[b] += 1
            if t.rstrip().endswith(("?", "!")):
                punct[b] += 1
    dens = np.clip(dens / 4.0, 0, 1)
    expr = np.clip(punct / 2.0 + np.abs(np.diff(norm_rms, prepend=norm_rms[:1])) * 1.5, 0, 1)
    return dens, expr


def _snap_to_pauses(start: float, end: float, words: list, duration: float, clip_len: float) -> tuple[float, float]:
    sc = CFG["shorts"]
    if not words or not sc.get("ajustar_pausas", True):
        return start, end
    tol = float(sc["tolerancia_pausa"])
    min_pause = float(sc["pausa_minima"])
    starts, ends = [], []
    for i, (t, s, e) in enumerate(words):
        prev_end = words[i - 1][2] if i else None
        prev_t = words[i - 1][0] if i else ""
        nxt_start = words[i + 1][1] if i + 1 < len(words) else None
        if prev_end is None or s - prev_end >= min_pause or prev_t.rstrip().endswith((".", "?", "!", "…")):
            starts.append(s)
        if nxt_start is None or nxt_start - e >= min_pause or t.rstrip().endswith((".", "?", "!", "…")):
            ends.append(e)
    new_s, new_e = start, end
    near_s = [s for s in starts if abs(s - start) <= tol]
    near_e = [e for e in ends if abs(e - end) <= tol]
    if near_s:
        new_s = max(0.0, min(near_s, key=lambda s: abs(s - start)) - 0.12)
    if near_e:
        new_e = min(duration or 1e9, min(near_e, key=lambda e: abs(e - end)) + 0.2)
    if not (0.6 * clip_len <= new_e - new_s <= 1.3 * clip_len):
        return start, end
    return new_s, new_e


def _fallback_title(text: str) -> str:
    toks = re.sub(r"\s+", " ", text or "").strip().split(" ")
    toks = [t for t in toks if t]
    if not toks:
        return ""
    return " ".join(toks[:8]).strip(",.;:¿¡") + ("…" if len(toks) > 8 else "")


def _word_context(words: list[tuple[str, float, float]], start: float, end: float,
                  context_sec: float = 5.0) -> dict:
    before = [w[0] for w in words if start - context_sec <= w[1] < start]
    inside = [w[0] for w in words if start <= w[1] < end]
    after = [w[0] for w in words if end <= w[1] <= end + context_sec]
    return {"previo": " ".join(before)[-500:], "texto": " ".join(inside)[:900],
            "posterior": " ".join(after)[:500]}


def _candidate_boundary_quality(words: list[tuple[str, float, float]], start: float,
                                end: float) -> tuple[float, str]:
    if not words:
        return 0.55, "sin transcripción"
    starts = [w for w in words if start - 0.35 <= w[1] <= start + 0.35]
    ends = [w for w in words if end - 0.45 <= w[2] <= end + 0.45]
    first = starts[0][0].lower().strip("¿¡,.;:!?") if starts else ""
    last = ends[-1][0].lower().strip(",.;:!?") if ends else ""
    connectors = {"y", "pero", "porque", "aunque", "entonces", "que", "cuando", "si", "como",
                  "de", "del", "para", "con", "o", "ni", "sin", "por"}
    score, reasons = 1.0, []
    if first in connectors:
        score -= 0.28; reasons.append("inicio en conector")
    if last in connectors:
        score -= 0.35; reasons.append("final en conector")
    if last and not re.search(r"[.!?…]$", ends[-1][0]):
        score -= 0.08; reasons.append("cierre sin puntuación")
    if not any(w[1] < end and w[2] > start for w in words):
        return 0.0, "sin palabras"
    return max(0.0, score), ", ".join(reasons) or "límites aceptables"


def find_highlights(video: Path, count: int = 3, clip_len: float = 35.0, min_gap: float = 20.0,
                    duration: float = 0.0, has_audio: bool = True, transcript: dict | None = None,
                    pool: int | None = None, weights: dict | None = None,
                    profile: str | None = None) -> list[dict]:
    visual_cfg = CFG.get("analisis_visual", {})
    visual_analysis = {"available": False, "scene_changes": []}
    if visual_cfg.get("activo", True) and duration > 3:
        try:
            visual_analysis = analyze_visual(
                video, duration, sample_fps=float(visual_cfg.get("fps_muestreo", 1.0)),
                width=int(visual_cfg.get("ancho", 256)), ffmpeg=FFMPEG,
                scene_threshold=float(visual_cfg.get("umbral_cambio_escena", 0.22)),
                min_scene_gap=float(visual_cfg.get("separacion_cambios_escena_seg", 1.5)))
            if visual_analysis.get("available"):
                log.info(f"[VISUAL] Análisis local: {len(visual_analysis.get('activity', []))} muestras, "
                         f"{len(visual_analysis.get('scene_changes', []))} cambios de escena.")
        except Exception as exc:
            log.debug(f"Análisis visual omitido: {exc}")
    scene_changes = list(visual_analysis.get("scene_changes", [])) if visual_analysis.get("available") else []
    if duration and duration <= clip_len:
        return [{"start": 0.0, "end": duration, "score": 1.0, "rms": 1.0, "habla": 0.0,
                 "texto": "", "titulo": None, "posicion_relativa": 0.0,
                 "cambios_escena": scene_changes}]
    rms = _get_audio_energy_windows(video) if has_audio else np.array([])
    if rms.size == 0:
        if not duration:
            return [{"start": 0.0, "end": clip_len, "score": 0.0, "rms": 0.0,
                     "habla": 0.0, "texto": "", "titulo": None,
                     "cambios_escena": scene_changes}]
        n = max(1, min(count, int(duration // clip_len)))
        step = (duration - clip_len) / max(1, n - 1) if n > 1 else 0
        return [{"start": i * step, "end": min(duration, i * step + clip_len), "score": 0.0,
                 "rms": 0.0, "habla": 0.0, "texto": "", "titulo": None,
                 "posicion_relativa": (i * step / duration if duration else 0.0),
                 "cambios_escena": [t for t in scene_changes if i * step <= t <= min(duration, i * step + clip_len)]}
                for i in range(n)]
    norm = rms / (float(np.max(rms)) or 1.0)
    raw_words = (transcript or {}).get("words", [])
    words = [(str(w.get("t", "")), float(w.get("s", 0)), float(w.get("e", 0)))
             for w in raw_words if str(w.get("t", "")).strip() and float(w.get("e", 0)) > float(w.get("s", 0))]
    dens = np.zeros(len(norm))
    action_peaks = np.clip(np.abs(np.diff(norm, prepend=norm[:1])) * 2.5, 0, 1)
    hook_bins = np.zeros(len(norm))
    key_phrases = [str(x).lower() for x in CFG["shorts"].get("frases_clave", [])]
    chat_path = CFG["shorts"].get("chat_log")
    if chat_path and Path(chat_path).is_file():
        try:
            for line in Path(chat_path).read_text(encoding="utf-8", errors="replace").splitlines():
                mt = re.search(r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2}(?:\.\d+)?)", line)
                if mt:
                    sec = int(mt.group(1) or 0) * 3600 + int(mt.group(2)) * 60 + float(mt.group(3))
                    b = int(sec)
                    if 0 <= b < len(hook_bins):
                        hook_bins[b] = min(1.0, hook_bins[b] + 0.25)
        except OSError as exc:
            log.warning(f"[AVISO] No se pudo leer chat_log: {exc}")
    if words and key_phrases:
        for phrase in key_phrases:
            tokens = phrase.split()
            for i in range(max(0, len(words) - len(tokens) + 1)):
                candidate = " ".join(w[0].lower().strip(".,!?¿¡") for w in words[i:i + len(tokens)])
                if candidate == phrase:
                    b = int(words[i][1])
                    if 0 <= b < len(hook_bins):
                        hook_bins[b] = 1.0
    if words and CFG["shorts"].get("puntuacion_hibrida", True):
        dens, expr = _speech_features(words, len(norm), norm)
        pw = weights or CFG["shorts"]["pesos"]
        wr, wh, we = float(pw["rms"]), float(pw["habla"]), float(pw["expresion"])
        base = (wr * norm + wh * dens + we * expr) / ((wr + wh + we) or 1.0)
    else:
        base = norm
    if visual_analysis.get("available"):
        activity, scenes = visual_bins(visual_analysis, len(norm))
        base = (base * 0.85 + np.asarray(activity) * float(visual_cfg.get("peso_actividad", 0.10)) +
                np.asarray(scenes) * float(visual_cfg.get("peso_cambio_escena", 0.05)))
    base = 0.75 * base + 0.15 * action_peaks + 0.10 * hook_bins
    smooth = np.convolve(base, np.ones(max(1, int(clip_len))) / max(1, int(clip_len)), mode="same")
    candidates = []
    for idx in range(len(smooth)):
        start = max(0.0, idx - clip_len * 0.35)
        end = min(duration or start + clip_len, start + clip_len)
        if end - start < clip_len * 0.55:
            continue
        quality, reason = _candidate_boundary_quality(words, start, end)
        text = " ".join(t for t, ws, we in words if start <= ws < end).strip()
        if words and (len(text.split()) < 4 or quality <= 0.15):
            continue
        scene_times = scene_changes
        scene_penalty = 0.0
        for boundary in (start, end):
            if any(abs(float(boundary) - float(scene_t)) <= 0.45 for scene_t in scene_times):
                scene_penalty += 0.12
        score = float(smooth[idx]) * (0.72 + 0.28 * quality) * max(0.65, 1.0 - scene_penalty)
        candidates.append((score, start, end, quality, reason))
    candidates.sort(key=lambda x: x[0], reverse=True)
    chosen = []
    for score, start, end, quality, reason in candidates:
        if any(not (end + min_gap <= cs or start - min_gap >= ce) for _, cs, ce, *_ in chosen):
            continue
        chosen.append((score, start, end, quality, reason))
        if len(chosen) >= (pool or count):
            break
    chosen.sort(key=lambda x: x[1])
    out = []
    for score, start, end, quality, reason in chosen:
        lo, hi = max(0, int(start)), min(len(hook_bins), int(end))
        if hi > lo and np.max(hook_bins[lo:hi]) > 0.5:
            hook_at = lo + int(np.argmax(hook_bins[lo:hi]))
            lead = max(0.0, float(CFG["shorts"].get("gancho_antes_seg", 1.5)))
            start = max(0.0, hook_at - lead)
            if duration and start + clip_len > duration:
                start = max(0.0, duration - clip_len)
            end = min(duration or 1e12, start + clip_len)
        start, end = _snap_to_pauses(start, end, words, duration, clip_len)
        context = _word_context(words, start, end)
        quality, reason = _candidate_boundary_quality(words, start, end)
        a, b = int(start), max(int(start) + 1, int(end))
        out.append({"start": float(start), "end": float(end), "score": float(score),
                    "rms": float(np.mean(norm[a:b])) if a < len(norm) else 0.0,
                    "habla": float(np.mean(dens[a:b])) if a < len(dens) else 0.0,
                    "texto": context["texto"], "contexto_previo": context["previo"],
                    "contexto_posterior": context["posterior"],
                    "posicion_relativa": float(start / duration) if duration else 0.0,
                    "calidad_limites": quality, "motivo_limites": reason, "titulo": None,
                    "cambios_escena": [float(t) for t in scene_changes if start <= float(t) <= end]})
    return out

def rank_with_llm(cands: list[dict], count: int, profile: str | None = None) -> list[dict]:
    lcfg = CFG["llm"]
    for c in cands:
        c["llm_score"] = None
    if not (lcfg.get("usar") and lcfg.get("usar_ranking", True)) or len(cands) <= 1:
        return cands[:count]
    if profile == "predica":
        criteria = "Para prédica: claridad, enseñanza, idea completa y continuidad."
    elif profile == "podcast":
        criteria = "Para podcast: conversación sustanciosa, emoción auténtica, anécdota y cierre de idea."
    elif profile in {"gaming_dinamico", "short_gaming", "ritmo_rapido"}:
        criteria = "Para gaming: tensión, acción, reacción, humor, sorpresa y ganchos rápidos."
    else:
        criteria = "Prioriza idea completa, claridad, interés, emoción y relevancia."
    items = []
    for i, c in enumerate(cands):
        items.append({"id": i + 1, "timestamp": round(float(c.get("start", 0)), 2),
                      "posicion_relativa": round(float(c.get("posicion_relativa", 0)), 4),
                      "duracion": round(float(c.get("end", 0)) - float(c.get("start", 0)), 2),
                      "contexto_previo": str(c.get("contexto_previo", ""))[:350],
                      "fragmento": str(c.get("texto", ""))[:700],
                      "contexto_posterior": str(c.get("contexto_posterior", ""))[:350],
                      "calidad_limites": round(float(c.get("calidad_limites", 0.5)), 2)})
    if not any(it["fragmento"] for it in items):
        return cands[:count]
    prompt = ("Eres editor experto. " + criteria +
              " Califica de 0 a 10: gancho_inicial, interes_emocion y cierre_idea. Considera timestamp, "
              "posición relativa y contexto previo/posterior. Penaliza cortes a mitad de frase o conector. "
              "Incluye motivo breve y título. Responde SOLO JSON: "
              '{"items":[{"id":1,"gancho_inicial":0,"interes_emocion":0,"cierre_idea":0,'
              '"motivo":"...","titulo":"..."}]}')
    content = _llm_chat(prompt, json.dumps(items, ensure_ascii=False),
                        timeout=float(lcfg.get("timeout_ranking_seg", 40.0)))
    if not content:
        log.info("[INFO] LLM no respondió: selección por puntuación híbrida.")
        return cands[:count]
    try:
        match = re.search(r"\{[\s\S]*\}", content)
        rated = json.loads(match.group(0)).get("items", []) if match else []
        for item in rated:
            idx = int(item.get("id", 0)) - 1
            if not 0 <= idx < len(cands):
                continue
            dims = [max(0.0, min(10.0, float(item.get(k, 5))))
                    for k in ("gancho_inicial", "interes_emocion", "cierre_idea")]
            c = cands[idx]
            c["llm_dimensions"] = dict(zip(("gancho_inicial", "interes_emocion", "cierre_idea"), dims))
            c["llm_score"] = sum(dims) / 3.0
            c["llm_motivo"] = str(item.get("motivo", "")).strip()[:240]
            if item.get("titulo"):
                c["titulo"] = str(item["titulo"]).strip()[:100]
    except Exception as exc:
        log.debug(f"Respuesta del LLM no interpretable ({exc}).")
        return cands[:count]
    top = max((float(c.get("score", 0)) for c in cands), default=1.0) or 1.0
    for c in cands:
        ls = c["llm_score"] if c["llm_score"] is not None else 5.0
        c["final"] = (0.42 * float(c.get("score", 0)) / top +
                      0.43 * ls / 10.0 + 0.15 * float(c.get("calidad_limites", 0.5)))
    best = sorted(cands, key=lambda c: c["final"], reverse=True)[:count]
    for rank, c in enumerate(best, 1):
        c["rank"] = rank
    return sorted(best, key=lambda c: c["start"])

def _shorts_filter(fmt: str | None = None) -> str | None:
    sc = CFG["shorts"]
    w, h = int(sc["ancho"]), int(sc["alto"])
    fmt = str(fmt or sc.get("formato", "original")).lower()
    zoom = max(1.0, float(CFG.get("layout", {}).get("zoom_suave", 1.0)))
    zw, zh = int(round(w * zoom)), int(round(h * zoom))
    if fmt == "vertical":
        return f"scale={zw}:{zh}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1"
    if fmt == "horizontal":
        return f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1"
    if fmt == "vertical_blur":
        return (f"split=2[bg][fg];[bg]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"boxblur=20:2[bgb];[fg]scale={w}:{h}:force_original_aspect_ratio=decrease[fgs];"
                f"[bgb][fgs]overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2,setsar=1")
    return None


def _cut_short(video: Path, start: float, end: float, out: Path, has_audio: bool, fmt: str | None = None) -> bool:
    sc = CFG["shorts"]
    vf = _shorts_filter(fmt)
    dur = max(0.1, end - start)
    base = [FFMPEG, "-y", "-ss", f"{start:.3f}", "-i", str(video)]

    layout = CFG.get("layout", {})
    facecam_raw = layout.get("facecam") if layout.get("modo") == "vertical_facecam" else None
    facecam = Path(facecam_raw) if facecam_raw else None
    if facecam and not facecam.is_absolute():
        facecam = video.parent / facecam
    use_facecam = bool(facecam and facecam.is_file())
    if facecam_raw and not use_facecam:
        log.warning(f"[AVISO] Facecam configurada pero no encontrada: {facecam}; sigo sin overlay.")
    if use_facecam:
        base += ["-i", str(facecam)]

    base += ["-t", f"{dur:.3f}"]
    filter_parts = []
    use_duck = bool(has_audio and CFG.get("audio", {}).get("ducking", False))
    if has_audio:
        acfg = CFG["shorts"]
        af = master_filter(float(acfg.get("normalizar_lufs", -14.0)), float(acfg.get("true_peak_db", -1.5)), float(acfg.get("limiter", 0.95)))
        cross = float(acfg.get("crossfade_seg", 0.12))
        if cross > 0:
            af += "," + fade_filter(cross, dur)
        if use_duck:
            duck = CFG["audio"]
            game = int(duck.get("game_stream", 0))
            voice = int(duck.get("voice_stream", 1))
            filter_parts.append(
                f"[0:a:{game}]asplit=2[game][game_sc];[0:a:{voice}]asplit=2[voice_sc][voice_mix];"
                f"[game_sc][voice_sc]sidechaincompress=threshold={float(duck.get('duck_threshold', 0.035))}:"
                f"ratio={float(duck.get('duck_ratio', 8.0))}:attack={int(duck.get('duck_attack_ms', 20))}:"
                f"release={int(duck.get('duck_release_ms', 350))}[ducked];"
                f"[ducked][voice_mix]amix=inputs=2:normalize=0,{af}[aout]"
            )
        else:
            base += ["-map", "0:a:0", "-af", af, "-c:a", "aac", "-b:a", "192k"]
    else:
        base += ["-an"]

    needs_complex_video = bool(use_facecam or (vf and "[" in vf) or (use_duck and vf))
    if needs_complex_video:
        vbase = vf or "null"
        video_graph = f"[0:v]{vbase}[vbase]"
        if use_facecam:
            fw = max(80, int(layout.get("facecam_ancho", 360)))
            pos = str(layout.get("facecam_posicion", "superior_derecha"))
            x, y = {
                "superior_izquierda": ("40", "40"),
                "superior_derecha": ("W-w-40", "40"),
                "inferior_izquierda": ("40", "H-h-80"),
                "inferior_derecha": ("W-w-40", "H-h-80"),
                "centro_superior": ("(W-w)/2", "40"),
            }.get(pos, ("W-w-40", "40"))
            video_graph += f";[1:v]scale={fw}:-1,format=rgba[face];[vbase][face]overlay=x={x}:y={y}:shortest=1[vout]"
        else:
            video_graph += ";[vbase]null[vout]"
        filter_parts.append(video_graph)
        base += ["-map", "[vout]"]
    else:
        base += ["-map", "0:v:0"]
        if vf:
            base += ["-vf", vf]

    if filter_parts:
        base += ["-filter_complex", ";".join(filter_parts)]
        if has_audio and use_duck:
            base += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]

    if not sc.get("recodificar", True) and not vf and not use_facecam and not use_duck:
        return run_cmd([*base, "-c:v", "copy", str(out), "-loglevel", "error"], label="ffmpeg (short)")
    if not sc.get("recodificar", True) and (vf or use_facecam):
        log.warning("[AVISO] El formato/overlay vertical requiere recodificar; se recodifica aunque 'recodificar' sea false.")

    encoders = []
    enc = str(sc.get("encoder", "h264_nvenc"))
    if "nvenc" in enc:
        encoders.append(["-c:v", enc, "-preset", "p4", "-rc", "vbr", "-cq", str(sc.get("calidad_cq", 19)), "-b:v", "0"])
    elif enc != "libx264":
        encoders.append(["-c:v", enc])
    encoders.append(["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"])

    fps_setting = str(sc.get("salida_fps", "Original"))
    fps_args = ["-r", fps_setting.split()[0]] if fps_setting in {"30 FPS", "60 FPS"} else []
    for i, codec in enumerate(encoders):
        if run_cmd([*base, *codec, *fps_args, "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out), "-loglevel", "error"],
                   label="ffmpeg (short)", has_fallback=i + 1 < len(encoders)):
            return True
        if i + 1 < len(encoders):
            log.warning("[AVISO] Reintentando el recorte con libx264 (CPU)...")
    return False


def render_burned_subtitles(srt_path: Path, video: Path, out_mp4: Path,
                            style_name: str | None = None, highlight: bool | None = None) -> bool:
    entries = _parse_srt_blocks(srt_path)
    if not entries:
        return False
    info = probe_media(video)
    style_key, style = _resolve_style(style_name)
    use_hl = bool(style.get("resaltar", False)) if highlight is None else bool(highlight)
    words_map = _match_words(entries, _load_words_json(_words_json_path(srt_path))) if use_hl else {}
    ass_path = out_mp4.with_suffix(".burn.ass")
    _build_ass(entries, ass_path, info["width"], info["height"], style, words_map=words_map, highlight=use_hl)
    cmd = [FFMPEG, "-y", "-i", str(video), "-vf", f"subtitles={ass_path.name}", "-map", "0:v:0"]
    if info.get("has_audio") is not False:
        cmd += ["-map", "0:a:0?", "-c:a", "copy"]
    else:
        cmd += ["-an"]
    encoders = [
        ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(CFG["shorts"].get("calidad_cq", 19))],
        ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"],
    ]
    for i, encoder in enumerate(encoders):
        if run_cmd([*cmd, *encoder, "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out_mp4), "-loglevel", "error"],
                   cwd=str(ass_path.parent), label="ffmpeg (subtítulos quemados)", has_fallback=i == 0):
            log.info(f"[OK] MP4 con subtítulos quemados: {out_mp4.name} ({style_key})")
            return True
    return False


def _make_short(video: Path, idx: int, cand: dict, has_audio: bool, out_dir: Path, p: dict) -> dict:
    start_s, end_s = float(cand["start"]), float(cand["end"])
    f_sec = _parse_sec_value(p["fade_duration"], default=0.20)
    target_clip = _safe_output(out_dir / f"{video.stem}_short_{idx:02d}.mp4")
    cut_xml = _safe_output(out_dir / f"{video.stem}_short_{idx:02d}.xml")
    entry = {"idx": idx, "start": round(start_s, 2), "end": round(end_s, 2),
             "score": round(float(cand.get("score", 0.0)), 4), "llm_score": cand.get("llm_score"),
             "titulo": cand.get("titulo") or _fallback_title(cand.get("texto", "")),
             "clip": None, "xml": None, "fade_video": None, "srt": None}

    if not (_cut_short(video, start_s, end_s, target_clip, has_audio, p["fmt"]) and target_clip.exists()):
        log.error(f"[ERROR] No se pudo recortar el short #{idx}; sigo con el siguiente.")
        return entry
    entry["clip"] = str(target_clip)

    ok_cut = False
    if has_audio and p.get("make_xml", True) and p.get("cut_silence", True):
        ok_cut = run_cmd([AUTO_EDITOR, str(target_clip), "--export", "premiere",
                          "--edit", f"audio:threshold={p['threshold']}", "--margin", p["margin"],
                          "-o", str(cut_xml)], label="auto-editor") and cut_xml.exists()
    if ok_cut:
        entry["xml"] = str(cut_xml)
        if p["fade"]:
            _inject_fades_into_premiere_xml(cut_xml, fade_sec=f_sec)
            fade_mp4 = _safe_output(out_dir / f"{target_clip.stem}_fade.mp4")
            if _render_fade_video(cut_xml, target_clip, fade_mp4, fade_sec=f_sec):
                entry["fade_video"] = str(fade_mp4)
        if p["tracking"]:
            track = analyze_subject_track(target_clip, probe_media(target_clip))
            if track and inject_motion_keyframes(cut_xml, track, p["fmt"]):
                entry["seguimiento"] = track["metodo"]
    elif p["tracking"]:
        log.info("[INFO] Seguimiento omitido: necesita el XML de cortes (el short no tiene audio).")

    if has_audio and p.get("include_subtitles", True) and p.get("make_srt", True):
        subs = cmd_subtitular(target_clip, max_words=p["words"], out_dir=out_dir)
        entry["srt"] = subs.get("srt")
        if subs.get("srt") and CFG["shorts"].get("exportar_quemado", True):
            burned = _safe_output(out_dir / f"{target_clip.stem}_quemado.mp4")
            if render_burned_subtitles(Path(subs["srt"]), target_clip, burned,
                                       style_name=p.get("style"), highlight=p.get("highlight")):
                entry["quemado"] = str(burned)
    return entry


def write_batch_summary(out_dir: Path, video: Path, action: str, params: dict, items: list[dict]) -> dict:
    if not CFG["shorts"].get("generar_resumen", True) or not items:
        return {}
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        data = {"generado": datetime.now().isoformat(timespec="seconds"), "video": str(video),
                "accion": action, "parametros": params, "items": items}
        jp = _safe_output(out_dir / f"{video.stem}_resumen.json")
        jp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        res = {"resumen": str(jp)}
        if action == "shorts":
            lines = [f"Ganchos de {video.name} · {data['generado']}", ""]
            for it in items:
                if not it.get("clip"):
                    continue
                lines.append(f"#{it.get('idx')}  {_fmt_mmss(it['start'])} -> {_fmt_mmss(it['end'])}  "
                             f"(puntuación {it.get('score', 0):.2f}"
                             + (f", LLM {it['llm_score']:.0f}/10" if it.get("llm_score") is not None else "") + ")")
                lines.append(f"    Gancho: {it.get('titulo') or '(sin título)'}")
                for key in ("clip", "srt", "xml"):
                    if it.get(key):
                        lines.append(f"    {key}: {it[key]}")
                lines.append("")
            gp = _safe_output(out_dir / f"{video.stem}_ganchos.txt")
            gp.write_text("\n".join(lines), encoding="utf-8")
            res["ganchos"] = str(gp)
        return res
    except Exception as exc:
        log.warning(f"[AVISO] No se pudo escribir el resumen del lote: {exc}")
        return {}


def cmd_shorts(video: Path, count: int = 3, clip_len: float = 35.0, margin: str = "0.15s",
               threshold: str = "4.5%", words_per_group: int = 3,
               fade: bool = False, fade_duration: str = "0.20s", sub_style: str | None = None,
               fmt: str | None = None, tracking: bool | None = None, highlight: bool | None = None,
               detect_highlights: bool = True, include_subtitles: bool = True,
               make_srt: bool = True, make_xml: bool = True, cut_silence: bool = True) -> list[dict]:
    if not video.exists():
        log.error(f"[ERROR] No encontré el archivo: {video}")
        return []

    out_dir = _active_short_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    info = probe_media(video)
    has_audio = info["has_audio"] is not False
    if not has_audio:
        log.warning(f"[AVISO] '{video.name}' no tiene audio: habrá shorts, pero sin cortes de silencio ni subtítulos.")

    sc = CFG["shorts"]
    transcript = None
    if detect_highlights and has_audio and sc.get("puntuacion_hibrida", True) and info["duration"] > clip_len:
        transcript = _transcribe_for_analysis(video)

    llm_on = bool(CFG["llm"].get("usar") and CFG["llm"].get("usar_ranking", True))
    pool = count * (1 + int(sc.get("candidatos_extra", 2))) if (llm_on and transcript) else count
    if detect_highlights:
        cands = find_highlights(video, count=count, clip_len=clip_len, min_gap=float(sc["separacion_min"]),
                                duration=info["duration"], has_audio=has_audio, transcript=transcript, pool=pool)
        cands = rank_with_llm(cands, count)
    else:
        duration = float(info.get("duration") or 0)
        if duration <= 0:
            log.error("[ERROR] No se pudo determinar la duración del video para dividirlo en clips.")
            return []
        actual_len = min(float(clip_len), duration)
        spacing = max(actual_len, duration / max(1, count))
        starts = [min(max(0.0, duration - actual_len), i * spacing) for i in range(count)]
        cands = [{"start": st, "end": min(duration, st + actual_len), "score": 0.0,
                  "llm_score": None, "titulo": f"Fragmento {i + 1}", "texto": ""}
                 for i, st in enumerate(starts)]
    log.info(f"[SHORTS] Seleccionados {len(cands)} momentos destacados en {video.name}:")

    p = {"margin": margin, "threshold": threshold, "words": words_per_group, "fade": fade,
         "fade_duration": fade_duration, "style": sub_style, "fmt": fmt or sc.get("formato", "original"),
         "tracking": bool(CFG["seguimiento"]["activo"] if tracking is None else tracking),
         "highlight": highlight, "include_subtitles": bool(include_subtitles),
         "make_srt": bool(make_srt), "make_xml": bool(make_xml), "cut_silence": bool(cut_silence)}

    generated = []
    for idx, cand in enumerate(cands, 1):
        log.info(f"  #{idx}: {cand['start']:.1f}s -> {cand['end']:.1f}s (puntuación={cand['score']:.2f}"
                 + (f", LLM={cand['llm_score']:.0f}/10" if cand.get("llm_score") is not None else "") + ")"
                 + (f" · {cand['titulo']}" if cand.get("titulo") else ""))
        generated.append(_make_short(video, idx, cand, has_audio, out_dir, p))
    return generated


# ---------------------------------------------------------------------------
# Resumen multi-video: selección híbrida + ranking LLM + SRT remapeado
# ---------------------------------------------------------------------------

def _srt_stamp(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    sec, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{sec:02},{ms:03}"


def _build_montage_srt(segments: list[dict], output: Path, max_words: int,
                       fillers: list[str] | None = None) -> str:
    def ensure_transcript(source: Path) -> Path:
        import hashlib
        source_key = hashlib.sha1(str(source.resolve()).encode("utf-8")).hexdigest()[:10]
        transcript_dir = output.parent / "transcripciones" / f"{source.stem}_{source_key}"
        result = cmd_subtitular(source, max_words=max_words, out_dir=transcript_dir)
        if not result.get("srt"):
            return transcript_dir / f"{source.stem}.srt"
        return Path(result["srt"])
    return write_montage_srt(segments, output, ensure_transcript, fillers=fillers)


def cmd_resumen_multi(videos: list[Path], target_seconds: float, profile: str = "predica",
                      include_intro: bool = True, diarize: bool = False) -> dict:
    videos = [Path(v).expanduser().resolve() for v in videos if Path(v).expanduser().is_file()]
    if not videos or target_seconds <= 0:
        raise ValueError("Indica videos válidos y una duración positiva.")
    if profile not in (CFG.get("perfiles") or {}):
        raise ValueError(f"Perfil desconocido: {profile}")
    pcfg = CFG["perfiles"][profile]
    chunk = float(pcfg.get("fragmento_resumen_seg", 20.0))
    gap = float(pcfg.get("separacion_resumen_seg", 8.0))
    pool_size = min(160, max(int(pcfg.get("candidatos_resumen", 24)),
                             int(np.ceil(target_seconds / max(chunk, 1.0) * 1.8))))
    candidates: list[dict] = []
    transcripts: dict[str, dict | None] = {}
    infos: dict[str, dict] = {}
    for source in videos:
        info = probe_media(source)
        if not info.get("has_video") or info.get("duration", 0) <= 0:
            log.warning(f"[AVISO] Fuente omitida o ilegible: {source}")
            continue
        key = str(source)
        infos[key] = info
        transcript = _transcribe_for_analysis(source) if info.get("has_audio") else None
        transcripts[key] = transcript
        found = find_highlights(source, count=pool_size, clip_len=chunk, min_gap=gap,
                                duration=info["duration"], has_audio=bool(info.get("has_audio")),
                                transcript=transcript, pool=pool_size,
                                weights=pcfg.get("pesos_analisis"), profile=profile)
        candidates.extend({**c, "source": key} for c in found)
    if not candidates:
        raise RuntimeError("No se detectaron segmentos candidatos.")

    intro_segment = None
    intro_end = 0.0
    intro_reason = "no aplica"
    if profile == "gaming_dinamico" and include_intro and CFG.get("intro", {}).get("activo", True):
        first = str(videos[0])
        intro_end, intro_reason = detect_intro_end(transcripts.get(first), _llm_chat, CFG, log)
        intro_end = min(float(infos.get(first, {}).get("duration", 0)), max(0.0, intro_end))
        if intro_end >= 1.0:
            intro_segment = {"source": first, "start": 0.0, "end": intro_end,
                             "score": 0.0, "tipo": "intro"}
            candidates = [c for c in candidates if c["source"] != first or c["end"] > intro_end + 0.25]
            for c in candidates:
                if c["source"] == first and c["start"] < intro_end:
                    c["start"] = intro_end
                    if c["end"] - c["start"] < 2.0:
                        c["end"] = min(float(infos[first]["duration"]), c["start"] + min(2.0, chunk))
                    c["texto"] = " ".join(w.get("t", "") for w in (transcripts.get(first) or {}).get("words", [])
                                            if c["start"] <= float(w.get("s", 0)) < c["end"])

    ranked = rank_with_llm(candidates, len(candidates), profile=profile)
    ranked.sort(key=lambda c: c.get("final", c.get("score", 0)), reverse=True)
    chosen: list[dict] = []
    if intro_segment:
        chosen.append(intro_segment)
    used: dict[str, list[tuple[float, float]]] = {}
    if intro_segment:
        used.setdefault(intro_segment["source"], []).append((0.0, intro_end))
    total = intro_end if intro_segment else 0.0
    for c in ranked:
        if total >= target_seconds - 0.05:
            break
        src, a, b = c["source"], float(c["start"]), float(c["end"])
        if intro_segment and src == intro_segment["source"]:
            a = max(a, intro_end)
        occupied = used.setdefault(src, [])
        if any(not (b + gap <= x or a - gap >= y) for x, y in occupied):
            continue
        b = min(b, a + target_seconds - total)
        if b - a < 2.0:
            continue
        chosen.append({"source": src, "start": a, "end": b,
                       "score": c.get("score", 0), "llm_score": c.get("llm_score"),
                       "titulo": c.get("titulo"), "texto": c.get("texto", ""),
                       "cambios_escena": list(c.get("cambios_escena", []))})
        occupied.append((a, b))
        total += b - a
    if not chosen:
        raise RuntimeError("No hay segmentos suficientes para el resumen.")
    if total < target_seconds - 1.0:
        log.warning(f"[RESUMEN] Se lograron {total:.1f}s de {target_seconds:.1f}s; faltan candidatos no solapados.")
    if profile in {"predica", "podcast"}:
        source_order = {str(path.resolve()): idx for idx, path in enumerate(videos)}
        chosen.sort(key=lambda item: (0 if item.get("tipo") == "intro" else 1,
                                      source_order.get(str(Path(item["source"]).resolve()), 10**6),
                                      float(item["start"])))
    elif intro_segment:
        chosen = [chosen[0]] + sorted(chosen[1:], key=lambda item: item.get("score", 0), reverse=True)

    markers: list[dict] = []
    cursor = 0.0
    speaker_report: list[dict] = []
    diar_cfg = {**CFG.get("diarizacion", {}), "activo": bool(diarize or CFG.get("diarizacion", {}).get("activo", False))}
    turns_by_source: dict[str, list[dict]] = {}
    xml_segments: list[dict] = []
    min_speaker_clip = float(diar_cfg.get("min_turn_seg", 1.0))
    for idx, seg in enumerate(chosen, 1):
        seg_start, seg_end = float(seg["start"]), float(seg["end"])
        seg_duration = seg_end - seg_start
        kind = "INTRO" if seg.get("tipo") == "intro" else f"DESTACADO {idx}"
        markers.append({"time": cursor, "name": kind, "comment": f"{Path(seg['source']).name} · fuente {seg_start:.2f}-{seg_end:.2f}s"})
        clipped_turns = []
        if diar_cfg.get("activo"):
            src_key = str(Path(seg["source"]).resolve())
            if src_key not in turns_by_source:
                turns_by_source[src_key] = diarize_video(Path(src_key), FFMPEG, {"diarizacion": diar_cfg}, log)
            for turn in turns_by_source[src_key]:
                lo, hi = max(float(turn["start"]), seg_start), min(float(turn["end"]), seg_end)
                if hi - lo >= min_speaker_clip:
                    clipped_turns.append({"start": lo, "end": hi, "speaker": turn["speaker"]})
                    mapped = cursor + lo - seg_start
                    marker = {"time": mapped, "name": f"VOZ · {turn['speaker']}",
                              "comment": f"{Path(seg['source']).name} · fuente {lo:.2f}-{hi:.2f}s"}
                    markers.append(marker)
                    speaker_report.append({**marker, "source": seg["source"], "source_start": lo, "source_end": hi})

        boundaries = [seg_start]
        if profile in {"podcast", "gaming_dinamico"}:
            previous_speaker = None
            for turn in clipped_turns:
                current_speaker = turn["speaker"]
                boundary = float(turn["start"])
                changed = previous_speaker is not None and current_speaker != previous_speaker
                if changed and boundary - boundaries[-1] >= min_speaker_clip and seg_end - boundary >= min_speaker_clip:
                    boundaries.append(boundary)
                previous_speaker = current_speaker
        # Cortes visuales: solo se aceptan cambios suficientemente fuertes
        # y se ajustan a pausas/finales de palabra cuando hay transcripción.
        source_transcript = transcripts.get(str(Path(seg["source"]).resolve())) or {}
        scene_words = [(str(w.get("t", "")), float(w.get("s", 0)), float(w.get("e", 0)))
                       for w in source_transcript.get("words", [])
                       if float(w.get("e", 0)) > float(w.get("s", 0))]
        visual_cfg = CFG.get("analisis_visual", {})
        scene_points = select_scene_cut_points(
            list(seg.get("cambios_escena", [])), seg_start, seg_end, scene_words,
            min_segment=float(visual_cfg.get("duracion_minima_segmento_seg", 4.0)),
            min_spacing=float(visual_cfg.get("separacion_minima_cortes_seg", 7.0)),
            snap_tolerance=float(visual_cfg.get("ajuste_pausa_tolerancia_seg", 1.25)))
        for boundary in scene_points:
            if all(abs(boundary - existing) >= float(visual_cfg.get("separacion_minima_cortes_seg", 7.0))
                   for existing in boundaries):
                boundaries.append(boundary)
        boundaries = sorted(boundaries)
        boundaries.append(seg_end)
        for part_start, part_end in zip(boundaries, boundaries[1:]):
            part = {**seg, "start": part_start, "end": part_end}
            midpoint = (part_start + part_end) / 2
            active = next((t["speaker"] for t in clipped_turns if t["start"] <= midpoint < t["end"]), None)
            if active:
                part["speaker"] = active
            xml_segments.append(part)
        cursor += seg_duration

    first_source = str(Path(xml_segments[0]["source"]).resolve())
    timeline_info = infos.get(first_source) or probe_media(Path(first_source))
    timeline_fps = float(timeline_info["fps_num"]) / max(1, float(timeline_info["fps_den"]))
    timeline_frames = sum(max(1, round((float(seg["end"]) - float(seg["start"])) * timeline_fps))
                          for seg in xml_segments)
    actual_total = timeline_frames / timeline_fps

    out_dir = _active_work_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    xml_path = _safe_output(out_dir / "resumen_premiere.xml")
    srt_path = _safe_output(out_dir / "resumen.srt")
    build_summary_xml(xml_segments, xml_path, probe_media, markers=markers)
    clean_cfg = CFG.get("limpieza_srt", {})
    fillers = clean_cfg.get("por_perfil", {}).get(profile, []) if clean_cfg.get("activo", False) else []
    _build_montage_srt(chosen, srt_path, int(pcfg.get("palabras_por_bloque", 6)), fillers=fillers)
    issues = validate_xmeml(xml_path)
    if issues:
        raise RuntimeError("XML generado con problemas de medios: " + "; ".join(issues))
    report_path = _safe_output(out_dir / "reporte_resumen.json")
    report = {"perfil": profile, "duracion_solicitada_seg": round(target_seconds, 3),
              "duracion_lograda_seg": round(actual_total, 3), "diferencia_seg": round(actual_total - target_seconds, 3),
              "cortes": len(xml_segments), "destacados": len(chosen), "intro_incluida": bool(intro_segment),
              "intro_fin_seg": round(intro_end, 3), "intro_motivo": intro_reason,
              "marcadores": markers, "hablantes": speaker_report, "segmentos": chosen}
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log.info(f"[RESUMEN] Solicitado: {target_seconds:.1f}s | logrado: {actual_total:.1f}s | "
             f"diferencia: {actual_total - target_seconds:+.1f}s | cortes: {len(xml_segments)} | destacados: {len(chosen)} | perfil={profile}")
    return {"xml": str(xml_path), "srt": str(srt_path), "reporte": str(report_path),
            "segmentos": chosen, "duracion": round(actual_total, 2), "duracion_solicitada": round(target_seconds, 2),
            "cortes": len(xml_segments), "destacados": len(chosen), "perfil": profile}


def _expand_video_inputs(values: list[str]) -> list[Path]:
    exts = {".mp4", ".mkv", ".mov", ".webm", ".m4v"}
    result = []
    for value in values:
        pth = Path(value).expanduser()
        if not pth.exists() and not pth.is_absolute():
            pth = BASE_DIR / pth
        if pth.is_dir():
            result.extend(x.resolve() for x in sorted(pth.iterdir())
                          if x.is_file() and x.suffix.lower() in exts)
        elif pth.is_file() and pth.suffix.lower() in exts:
            result.append(pth.resolve())
    return list(dict.fromkeys(result))


# ---------------------------------------------------------------------------
# Validación de XML y resumen final
# ---------------------------------------------------------------------------

def _uri_to_path(uri: str) -> Path:
    parsed = urllib.parse.urlparse(uri)
    p = urllib.parse.unquote(parsed.path)
    if parsed.netloc and parsed.netloc.lower() not in {"", "localhost"}:
        p = f"//{parsed.netloc}{p}"
    if re.match(r"^/[A-Za-z]:", p):
        p = p[1:]
    return Path(p)


def validate_xmeml(xml_path: Path) -> list[str]:
    """Valida estructura, medios, rate, rangos y transiciones del XMEML."""
    try:
        dom = minidom.parse(str(xml_path))
    except Exception as exc:
        return [f"XML mal formado: {exc}"]
    issues: list[str] = []
    seqs = dom.getElementsByTagName("sequence")
    if not seqs:
        return ["XMEML sin elemento sequence."]
    seq = seqs[0]
    try:
        seq_duration = int(_xml_text(seq, "duration", "0") or 0)
        if seq_duration < 0:
            issues.append("Duración de secuencia negativa.")
    except ValueError:
        seq_duration = 0
        issues.append("Duración de secuencia no numérica.")
    seq_rate = _xml_children(seq, "rate")
    if not seq_rate:
        issues.append("La secuencia no declara rate.")
    else:
        try:
            tb = int(_xml_text(seq_rate[0], "timebase", "0") or 0)
            if tb <= 0:
                issues.append("timebase de secuencia inválido.")
        except ValueError:
            issues.append("timebase de secuencia no numérico.")

    file_defs: dict[str, dict] = {}
    for file_el in dom.getElementsByTagName("file"):
        fid = file_el.getAttribute("id")
        pathurl = _xml_text(file_el, "pathurl")
        if pathurl:
            local_path = _uri_to_path(pathurl)
            if not local_path.exists():
                issues.append(f"medio no encontrado: {local_path}")
            if fid:
                file_defs[fid] = {"path": local_path, "duration": _xml_text(file_el, "duration"),
                                  "rate": _xml_children(file_el, "rate")}
            if not _xml_children(file_el, "rate"):
                issues.append(f"Definición de medio sin rate: {local_path}")
        elif _xml_children(file_el, "name"):
            issues.append(f"Definición de medio sin pathurl: {_xml_text(file_el, 'name', fid)}")
        elif fid and fid not in file_defs:
            # Las referencias secundarias <file id="..."/> no repiten la definición.
            pass

    vtracks = _video_tracks(dom)
    n_clips = 0
    n_trans = 0
    for track_idx, track in enumerate(vtracks, 1):
        previous_end = -1
        for clip in _xml_children(track, "clipitem"):
            n_clips += 1
            label = _xml_text(clip, "name", clip.getAttribute("id") or "clip")
            dur, src_out = 0, 0
            try:
                start = int(_xml_text(clip, "start", "-1") or -1)
                end = int(_xml_text(clip, "end", "-1") or -1)
                src_in = int(_xml_text(clip, "in", "-1") or -1)
                src_out = int(_xml_text(clip, "out", "-1") or -1)
                dur = int(_xml_text(clip, "duration", "0") or 0)
                if start < 0 or end <= start or src_in < 0 or src_out <= src_in or dur <= 0:
                    issues.append(f"Rango inválido en clip '{label}' (pista V{track_idx}).")
                if end - start != dur:
                    issues.append(f"Duración inconsistente en clip '{label}'.")
                if previous_end >= 0 and start < previous_end:
                    issues.append(f"Clips solapados en pista V{track_idx}: '{label}'.")
                previous_end = max(previous_end, end)
                if seq_duration and end > seq_duration:
                    issues.append(f"Clip '{label}' excede la duración de secuencia.")
            except ValueError:
                issues.append(f"Frames no numéricos en clip '{label}'.")
            if not _xml_children(clip, "rate"):
                issues.append(f"Clip '{label}' sin rate.")
            for keyframe in clip.getElementsByTagName("keyframe"):
                try:
                    when = int(_xml_text(keyframe, "when", "-1") or -1)
                    # Acepta tanto tiempo relativo al clip como tiempo absoluto de fuente.
                    if when < 0 or (when >= dur and when > src_out):
                        issues.append(f"Keyframe Motion fuera de rango en clip '{label}'.")
                except ValueError:
                    issues.append(f"Keyframe Motion no numérico en clip '{label}'.")
            file_nodes = _xml_children(clip, "file")
            if not file_nodes:
                issues.append(f"Clip '{label}' sin referencia file.")
            for file_node in file_nodes:
                fid = file_node.getAttribute("id")
                definition = file_defs.get(fid)
                if not definition:
                    issues.append(f"Referencia de medio no resuelta en clip '{label}' (file id={fid}).")
                else:
                    try:
                        if definition.get("duration") and src_out > int(definition["duration"]) + 1:
                            issues.append(f"Clip '{label}' excede los frames del medio.")
                    except ValueError:
                        pass
        for transition in _xml_children(track, "transitionitem"):
            n_trans += 1
            try:
                t0 = int(_xml_text(transition, "start", "-1") or -1)
                t1 = int(_xml_text(transition, "end", "-1") or -1)
                if t0 < 0 or t1 <= t0:
                    issues.append(f"Transición inválida en pista V{track_idx}.")
                if seq_duration and t1 > seq_duration:
                    issues.append(f"Transición excede la secuencia en pista V{track_idx}.")
                if not _xml_children(transition, "rate"):
                    issues.append(f"Transición sin rate en pista V{track_idx}.")
            except ValueError:
                issues.append(f"Frames no numéricos en transición de pista V{track_idx}.")
    if n_clips == 0:
        issues.append("no tiene clips de video")
    for kf in dom.getElementsByTagName("keyframe"):
        try:
            when = int(_xml_text(kf, "when", "-1") or -1)
            if when < 0:
                issues.append("Keyframe con tiempo negativo.")
        except ValueError:
            issues.append("Keyframe con tiempo no numérico.")
    log.debug(f"[XML] {xml_path.name}: {len(vtracks)} pistas, {n_clips} clips, {n_trans} transiciones, "
              f"{len(dom.getElementsByTagName('keyframe'))} keyframes")
    return list(dict.fromkeys(issues))


_LABELS = {
    "clip": "Clip del short (.mp4)",
    "xml": "XML de cortes",
    "fade_video": "Video con fades (.mp4)",
    "srt": "Subtítulos (.srt)",
    "resumen": "Resumen del lote (.json)",
    "ganchos": "Ganchos (.txt)",
    "reporte": "Reporte del resumen (.json)",
}


def _fmt_size(p: Path) -> str:
    size = p.stat().st_size
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


def print_summary(action: str, groups: list[tuple[str, dict]]):
    log.info("")
    log.info("=" * 78)
    log.info(f" RESUMEN · {action}")
    log.info("=" * 78)
    folders = set()
    any_file = False
    for title, res in groups:
        if title:
            log.info(f" {title}" + (f" · {res['titulo']}" if res and res.get("titulo") else ""))
        if not res:
            log.info("   (no se generó nada; revisa los errores de arriba)")
            continue
        for key, label in _LABELS.items():
            if key not in res:
                continue
            path = res.get(key)
            if path and Path(path).exists():
                any_file = True
                p = Path(path)
                folders.add(str(p.parent))
                log.info(f"   [OK] {label:<24} {p.name}  ({_fmt_size(p)})")
                if p.suffix.lower() == ".xml":
                    for issue in validate_xmeml(p):
                        log.warning(f"        ⚠ {issue}")
            else:
                log.info(f"   [--] {label:<24} no generado")
    for f in sorted(folders):
        log.info(f" Carpeta: {f}")
    if not any_file:
        log.info(" No se generó ningún archivo.")
    log.info("=" * 78)


# ---------------------------------------------------------------------------
# Interpretación de órdenes
# ---------------------------------------------------------------------------

_STYLE_LIMPIO = ["limpio", "sin animar", "sin animacion", "sin animación", "estatic", "estátic", "plano"]
_STYLE_DINAMICO = ["dinamic", "dinámic", "tiktok", "pop", "grande"]
_ANIMATED_KW = ["animad", "con animacion", "con animación"]
_PACE_AGGR = ["agresiv", "rapido", "rápido", "acelerad", "ritmo rapido", "ritmo rápido"]
_PACE_CALM = ["suave", "tranquilo", "largo", "respiro", "pausado"]
_TRACK_ON = ["seguimiento", "sigue a", "sigue al", "sigue la", "seguir a", "tracking", "reencuadra", "encuadre inteligente"]
_TRACK_OFF = ["sin seguimiento", "sin tracking", "no sigas", "sin reencuadre"]
_HL_ON = ["resalta", "resaltad", "palabra activa", "karaoke"]
_HL_OFF = ["sin resalt", "no resaltes"]


def _detect_style(low: str) -> str | None:
    if any(k in low for k in _STYLE_LIMPIO):
        return "limpio"
    if any(k in low for k in _STYLE_DINAMICO):
        return "dinamico"
    if re.search(r"subt\w*\s+normal", low):
        return "normal"
    return None


def _detect_format(low: str) -> str | None:
    if re.search(r"vertical[\s_-]*blur|fondo\s+(?:borroso|desenfocad)", low):
        return "vertical_blur"
    if re.search(r"\bvertical\b|9\s*[:x]\s*16", low):
        return "vertical"
    if re.search(r"formato\s+original|\bhorizontal\b", low):
        return "original"
    return None


def _detect_profile(low: str) -> tuple[str | None, dict | None]:
    for name, prof in (CFG.get("perfiles") or {}).items():
        keys = {name.lower(), name.lower().replace("_", " ")} | {str(a).lower() for a in prof.get("alias", [])}
        if any(k in low for k in keys):
            return name, prof
    return None, None


_ITER_VERBS = re.compile(r"\b(regenera\w*|rehaz\w*|rehace\w*|vuelve a|cambia\w*|c[aá]mbia\w*|ajusta\w*|ponle\w*|"
                         r"qu[ií]tale\w*|alarga\w*|acorta\w*|hazlo|hazle|hazles)\b")
_ITER_TARGET = re.compile(r"(?:short|clip)\s*#?\s*(\d+)|\b(ultimo|último)\s+(?:short|clip)|\b(todos los shorts|los shorts|ese short|ese clip|el short|el clip)\b")


def parse_iteration(text: str) -> dict | None:
    low = text.lower()
    if not _ITER_VERBS.search(low):
        return None
    tm = _ITER_TARGET.search(low)
    if not tm and not re.search(r"subt\w*.*(?:ultimo|último)", low):
        return None
    idx = int(tm.group(1)) if tm and tm.group(1) else (-1 if tm and tm.group(2) else None)
    todos = bool(tm and tm.group(3) and "todos" in tm.group(3) or "los shorts" in low)
    len_match = re.search(r"(?<![\d.])([1-9][0-9]?)\s*(?:seg|segundos|s)\b", low)
    delta = 10.0 if re.search(r"mas largo|más largo|alarga", low) else (-10.0 if re.search(r"mas corto|más corto|acorta", low) else None)
    words_m = re.search(r"([1-9])\s*palabras", low)
    tr = False if any(k in low for k in _TRACK_OFF) else (True if any(k in low for k in _TRACK_ON) else None)
    hl = False if any(k in low for k in _HL_OFF) else (True if any(k in low for k in _HL_ON) else None)
    plan = {
        "action": "iterar", "idx": idx, "todos": todos,
        "clip_len": float(len_match.group(1)) if len_match else None, "delta": delta,
        "sub_style": _detect_style(low), "formato": _detect_format(low),
        "seguimiento": tr, "resaltar": hl, "max_words": int(words_m.group(1)) if words_m else None,
    }
    if not any(plan[k] is not None for k in ("clip_len", "delta", "sub_style", "formato", "seguimiento", "resaltar", "max_words")):
        return None
    return plan


def parse_by_heuristics(text: str) -> dict:
    low = text.lower()
    st = load_state()
    c_cfg, s_cfg, sh_cfg = CFG["cortes"], CFG["subtitulos"], CFG["shorts"]

    quoted_files = re.findall(r'"([^"]+\.(?:mp4|mkv|mov|webm|m4v))"', text, re.IGNORECASE)
    plain_files = re.findall(r"([\w\-./\\:]+\.(?:mp4|mkv|mov|webm|m4v))", text, re.IGNORECASE)
    file_matches = list(dict.fromkeys(quoted_files + plain_files))
    file_name = (file_matches or [None])[0]

    margin_match = re.search(r"(?:margen|margin)\s*(?:de\s*)?([0-9]+(?:\.[0-9]+)?s)", low)
    thresh_match = re.search(r"(?:umbral|threshold)\s*(?:de\s*)?([0-9]+(?:\.[0-9]+)?%)", low)
    count_match = re.search(r"\b([1-9])\s*(?:shorts?|clips?|momentos?)\b", low)
    len_match = re.search(r"(?<![\d.])([1-9][0-9]?)\s*(?:seg|segundos|s)\b", low)
    fade_dur_match = re.search(r"(?:fade|transicion(?:es)?|disolvencia|fundido)\s*(?:de\s*)?([0-9]+(?:\.[0-9]+)?)\s*(?:s|seg|segundos)?", low)

    wants_fade = any(k in low for k in ["fade", "fades", "transicion", "transiciones", "fundido", "disolvencia", "suavizar cortes"])
    no_fade = any(k in low for k in ["sin fade", "sin transicion", "sin transiciones", "corte seco", "cortes secos"])
    fade = False if no_fade else (True if wants_fade else bool(st.get("last_fade", c_cfg["fade"])))
    fade_duration = f"{fade_dur_match.group(1)}s" if fade_dur_match else st.get("last_fade_duration", c_cfg["fade_duracion"])

    wants_summary = any(k in low for k in ["resume", "resumen", "resumir", "video largo"])
    wants_shorts = any(k in low for k in ["short", "shorts", "destacados", "momentos"])
    wants_sub = any(k in low for k in ["subtit", "srt", "texto", "captions", "preparar", "todo"])
    wants_cut = any(k in low for k in ["cortar", "corta", "silencio", "silencios", "ritmo", "xml", "premiere", "preparar", "todo"])
    explicit_action = wants_summary or wants_shorts or wants_sub or wants_cut
    if wants_summary:
        action = "resumen"
    elif wants_shorts:
        action = "shorts"
    elif wants_cut and wants_sub:
        action = "preparar"
    elif wants_sub and not wants_cut:
        action = "subtitular"
    else:
        action = "cortar"

    aggr = any(k in low for k in _PACE_AGGR)
    calm = any(k in low for k in _PACE_CALM)
    more_aggr = "mas agresiv" in low or "más agresiv" in low
    less_aggr = "menos agresiv" in low or "mas suave" in low or "más suave" in low
    pace_explicit = bool(margin_match or aggr or calm or more_aggr or less_aggr)
    agresivo = aggr or (wants_shorts and not calm)

    prev_margin = st.get("last_margin", c_cfg["margen"])
    prev_threshold = st.get("last_threshold", c_cfg["umbral"])
    prev_words = int(st.get("last_max_words", s_cfg["palabras_por_bloque"]))
    prev_clip_len = float(st.get("last_clip_len", sh_cfg["duracion"]))

    if more_aggr:
        margin, threshold, max_words = "0.12s", "6%", 3
    elif less_aggr:
        margin, threshold, max_words = "0.35s", "3%", 6
    else:
        margin = margin_match.group(1) if margin_match else ("0.15s" if agresivo else "0.35s" if calm else prev_margin)
        threshold = thresh_match.group(1) if thresh_match else ("5.5%" if agresivo else "3%" if calm else prev_threshold)
        max_words = 3 if agresivo else (6 if calm else prev_words)

    sub_style = _detect_style(low)
    if sub_style is None and any(k in low for k in _ANIMATED_KW):
        prev_style = st.get("last_sub_style")
        sub_style = prev_style if prev_style in _animated_styles() else ("dinamico" if wants_shorts else "normal")

    formato = _detect_format(low)
    tracking = False if any(k in low for k in _TRACK_OFF) else (True if any(k in low for k in _TRACK_ON) else None)
    resaltar = False if any(k in low for k in _HL_OFF) else (True if any(k in low for k in _HL_ON) else None)
    count = int(count_match.group(1)) if count_match else int(sh_cfg["cantidad"])
    clip_len = float(len_match.group(1)) if len_match else prev_clip_len
    minutes_match = re.search(r"(?<![\d.])([1-9][0-9]?)\s*(?:min|minutos)\b", low)
    summary_duration = float(minutes_match.group(1)) * 60 if minutes_match else None

    prof_name, prof = _detect_profile(low)
    if prof:
        if not explicit_action and prof.get("accion"):
            action = prof["accion"]
        if not pace_explicit:
            margin = prof.get("margen", margin)
            threshold = prof.get("umbral", threshold)
            max_words = int(prof.get("palabras_por_bloque", max_words))
        elif not thresh_match and "umbral" in prof and not (aggr or calm or more_aggr or less_aggr):
            threshold = prof["umbral"]
        if sub_style is None:
            sub_style = prof.get("estilo")
        if formato is None:
            formato = prof.get("formato")
        if tracking is None:
            tracking = prof.get("seguimiento")
        if resaltar is None:
            resaltar = prof.get("resaltar_palabra")
        if not count_match and "cantidad" in prof:
            count = int(prof["cantidad"])
        if not len_match and "duracion" in prof:
            clip_len = float(prof["duracion"])

    return {
        "action": action, "file": file_name, "files": file_matches, "summary_duration": summary_duration,
        "perfil_resumen": ("gaming_dinamico" if any(k in low for k in ["gaming", "gameplay"]) else "predica"),
        "margin": margin, "threshold": threshold,
        "max_words": max_words, "count": count, "clip_len": clip_len,
        "fade": fade, "fade_duration": fade_duration, "sub_style": sub_style,
        "perfil": prof_name, "formato": formato, "seguimiento": tracking, "resaltar": resaltar,
    }


def interpret_order_with_llm(text: str) -> dict:
    it = parse_iteration(text)
    if it:
        return it
    fallback = parse_by_heuristics(text)
    lcfg = CFG["llm"]
    if not lcfg.get("usar", False) or fallback.get("perfil") or fallback.get("action") == "resumen":
        return fallback

    styles = list(CFG["estilos_subtitulos"].keys())
    system_prompt = (
        "Convert the user's video editing instruction into ONE JSON object.\n"
        'Allowed actions: "cortar", "subtitular", "preparar", "shorts".\n'
        'Fields: {"action":"preparar","file":null,"margin":"0.25s","threshold":"4%","max_words":6,"count":3,'
        '"clip_len":35.0,"fade":false,"fade_duration":"0.25s","sub_style":null}\n'
        'Use action "shorts" when the user asks for shorts, highlights, or best moments.\n'
        'Set "fade": true when the user mentions fade, transitions, cross dissolve, or smoothing silence cuts.\n'
        f'"sub_style" must be one of {styles} or null if the user does not mention a subtitle style '
        '("dinamico" = big/animated/tiktok, "limpio" = static/clean, "normal" = standard). '
        "Subtitle style and cut pace are independent things.\n"
        "Use smaller margin (0.15s) and higher threshold (5.5%) for fast/aggressive/shorts edits, "
        "and larger margin (0.35s) and lower threshold (3%) for calm/spacious edits.\n"
        "Reply ONLY with valid JSON."
    )
    content = _llm_chat(system_prompt, text)
    if not content:
        return fallback
    try:
        match = re.search(r"\{[\s\S]*\}", content)
        if not match:
            return fallback
        parsed = json.loads(match.group(0))

        fade_val = parsed.get("fade")
        if fade_val is None:
            fade_val = fallback["fade"]
        elif isinstance(fade_val, str):
            fade_val = fade_val.strip().lower() in {"true", "1", "yes", "si", "sí"}
        else:
            fade_val = bool(fade_val)

        style_val = parsed.get("sub_style")
        if style_val not in styles:
            style_val = fallback["sub_style"]
        elif fallback["sub_style"] is None and not _detect_style(text.lower()) and not any(k in text.lower() for k in _ANIMATED_KW):
            style_val = None

        action = parsed.get("action")
        if action not in {"cortar", "subtitular", "preparar", "shorts"}:
            action = fallback["action"]

        return {
            "action": action,
            "file": parsed.get("file") or fallback["file"],
            "margin": parsed.get("margin") or fallback["margin"],
            "threshold": parsed.get("threshold") or fallback["threshold"],
            "max_words": int(parsed.get("max_words") or fallback["max_words"]),
            "count": int(parsed.get("count") or fallback["count"]),
            "clip_len": float(parsed.get("clip_len") or fallback["clip_len"]),
            "fade": fade_val,
            "fade_duration": str(parsed.get("fade_duration") or fallback["fade_duration"]),
            "sub_style": style_val,
            "perfil": None, "formato": fallback["formato"],
            "seguimiento": fallback["seguimiento"], "resaltar": fallback["resaltar"],
        }
    except Exception as exc:
        log.debug(f"Respuesta del LLM inválida ({exc}); uso heurísticas.")
        return fallback


# ---------------------------------------------------------------------------
# Ejecución
# ---------------------------------------------------------------------------

def _run_preparar(video, margin, threshold, fade, fade_duration, max_words, style, state,
                  tracking=False, highlight=None) -> dict:
    cut_res = cmd_cortar(video, margin=margin, threshold=threshold, fade=fade,
                         fade_duration=fade_duration, tracking=tracking)
    subs = cmd_subtitular(video, max_words=max_words, style=style, highlight=highlight)
    res = {"xml": cut_res.get("xml"), "fade_video": cut_res.get("fade_video") if fade else None,
           "srt": subs.get("srt")}
    if not fade:
        res.pop("fade_video", None)
    _remember(state, res)
    return res


def _remember(state: dict, res: dict):
    for key, st_key in [("xml", "last_xml"), ("fade_video", "last_fade_video"), ("srt", "last_srt")]:
        if res.get(key):
            state[st_key] = res[key]


def execute_iteration(plan: dict):
    state = load_state()
    shorts = list(state.get("last_shorts") or [])
    video_str = state.get("last_video")
    if not video_str or not Path(video_str).exists():
        log.error("[ERROR] No hay un video anterior en la sesión para ajustar. Genera algo primero.")
        return
    video = Path(video_str)
    global ACTIVE_RUN_DIR
    work_dir, short_dir = _new_run_dirs("shorts" if state.get("last_action") == "shorts" else "preparar", video)
    ACTIVE_RUN_DIR = work_dir.parent
    pr = dict(state.get("last_shorts_params") or {})
    rebuild = any(plan.get(k) is not None for k in ("clip_len", "delta", "formato", "seguimiento"))

    use_shorts = bool(shorts) and (state.get("last_action") == "shorts" or plan.get("idx") is not None or plan.get("todos"))
    if not use_shorts:
        if rebuild:
            log.error("[ERROR] Cambiar duración/formato/seguimiento solo aplica a shorts ya generados.")
            return
        style = plan.get("sub_style") or state.get("last_sub_style")
        words = plan.get("max_words") or int(state.get("last_max_words", CFG["subtitulos"]["palabras_por_bloque"]))
        log.info(f"[ITERACIÓN] Regenerando subtítulos de {video.name} (estilo={style})")
        subs = cmd_subtitular(video, max_words=words, style=style, highlight=plan.get("resaltar"))
        _remember(state, subs)
        if style:
            state["last_sub_style"] = _resolve_style(style)[0]
        state["last_action"] = "subtitular"
        save_state(state)
        print_summary(f"iterar · {video.name}", [("", {"srt": subs.get("srt")})])
        return

    if plan.get("todos"):
        targets = list(range(len(shorts)))
    else:
        i = plan.get("idx")
        i = len(shorts) - 1 if i in (None, -1) else i - 1
        if not 0 <= i < len(shorts):
            log.error(f"[ERROR] No existe ese short (hay {len(shorts)}).")
            return
        targets = [i]

    if plan.get("sub_style"):
        pr["style"] = _resolve_style(plan["sub_style"])[0]
    if plan.get("max_words"):
        pr["words"] = plan["max_words"]
    if plan.get("resaltar") is not None:
        pr["highlight"] = plan["resaltar"]
    if plan.get("formato"):
        pr["fmt"] = plan["formato"]
    if plan.get("seguimiento") is not None:
        pr["tracking"] = plan["seguimiento"]
    defaults = {"margin": CFG["shorts"]["margen"], "threshold": CFG["shorts"]["umbral"],
                "words": CFG["shorts"]["palabras_por_bloque"], "fade": False,
                "fade_duration": CFG["shorts"]["fade_duracion"], "style": CFG["subtitulos"]["estilo_shorts"],
                "fmt": CFG["shorts"]["formato"], "tracking": CFG["seguimiento"]["activo"],
                "highlight": None}
    pr = {**defaults, **pr}

    out_dir = _active_short_dir()
    info = probe_media(video)
    has_audio = info["has_audio"] is not False
    groups = []
    for i in targets:
        entry = shorts[i]
        if not entry.get("clip"):
            continue
        if rebuild:
            if plan.get("clip_len"):
                new_len = float(plan["clip_len"])
            elif plan.get("delta"):
                new_len = max(5.0, (entry["end"] - entry["start"]) + float(plan["delta"]))
            else:
                new_len = entry["end"] - entry["start"]
            end = min(info["duration"] or 1e9, entry["start"] + new_len)
            log.info(f"[ITERACIÓN] Rehaciendo short #{entry['idx']}: {entry['start']:.1f}s -> {end:.1f}s (formato={pr['fmt']}, seguimiento={pr['tracking']})")
            cand = {"start": entry["start"], "end": end, "score": entry.get("score", 0.0),
                    "llm_score": entry.get("llm_score"), "titulo": entry.get("titulo")}
            new_entry = _make_short(video, entry["idx"], cand, has_audio, out_dir, pr)
        else:
            clip = Path(entry["clip"])
            log.info(f"[ITERACIÓN] Regenerando subtítulos del short #{entry['idx']} (estilo={pr['style']})")
            subs = cmd_subtitular(clip, max_words=pr["words"], out_dir=out_dir,
                                  style=pr["style"], highlight=pr["highlight"])
            new_entry = {**entry, "srt": subs.get("srt")}
        shorts[i] = new_entry
        groups.append((f"Short #{entry['idx']}", new_entry))

    state["last_shorts"] = shorts
    state["last_shorts_params"] = pr
    state["last_action"] = "shorts"
    batch = write_batch_summary(out_dir, video, "shorts", pr, shorts)
    if batch:
        groups.append(("Lote", batch))
    save_state(state)
    print_summary(f"iterar · {video.name}", groups)


def execute_plan(plan: dict):
    global ACTIVE_RUN_DIR
    if plan.get("action") == "resumen":
        inputs = plan.get("files") or ([plan["file"]] if plan.get("file") else [])
        if not inputs:
            previous = load_state().get("last_video")
            inputs = [previous] if previous else []
        videos = _expand_video_inputs(inputs)
        if not videos:
            log.error("[ERROR] Indica uno o más videos existentes o una carpeta.")
            return
        work_dir, _ = _new_run_dirs("resumen", videos[0])
        ACTIVE_RUN_DIR = work_dir.parent
        target = float(plan.get("summary_duration") or 300.0)
        profile = plan.get("perfil_resumen", "predica")
        result = cmd_resumen_multi(videos, target, profile)
        state = load_state()
        state.update({"last_video": str(videos[0]), "last_action": "resumen",
                      "last_xml": result["xml"], "last_srt": result["srt"]})
        save_state(state)
        print_summary(f"resumen · {len(videos)} videos · {target/60:g} min", [("", result)])
        return
    if plan.get("action") == "iterar":
        execute_iteration(plan)
        return

    video = resolve_video_path(plan.get("file"))
    if not video:
        log.error(f"[ERROR] No hay archivos de video en {BASE_DIR}. Coloca un .mp4 o indícalo en la orden.")
        return
    if not video.exists():
        log.error(f"[ERROR] No encontré el archivo: {video}")
        return

    work_dir, short_dir = _new_run_dirs(plan.get("action", "preparar"), video)
    ACTIVE_RUN_DIR = work_dir.parent
    action = plan["action"]
    margin, threshold, max_words = plan["margin"], plan["threshold"], plan["max_words"]
    count = plan.get("count", CFG["shorts"]["cantidad"])
    clip_len = plan.get("clip_len", CFG["shorts"]["duracion"])
    fade = bool(plan.get("fade", False))
    fade_duration = plan.get("fade_duration", CFG["cortes"]["fade_duracion"])
    fmt = plan.get("formato")
    tracking = plan.get("seguimiento")
    tracking = bool(CFG["seguimiento"]["activo"] if tracking is None else tracking)
    highlight = plan.get("resaltar")

    state = load_state()
    style = plan.get("sub_style")
    if style is None:
        style = CFG["subtitulos"]["estilo_shorts"] if action == "shorts" else state.get("last_sub_style", CFG["subtitulos"]["estilo"])
    style, _ = _resolve_style(style)

    log.info(
        f"[PLAN] acción={action} | archivo={video.name} | perfil={plan.get('perfil') or '-'} | margen={margin} | "
        f"umbral={threshold} | fade={fade} ({fade_duration}) | estilo_subs={style} | palabras/sub={max_words} | "
        f"formato={fmt or CFG['shorts']['formato']} | seguimiento={tracking} | resaltar={highlight} | "
        f"shorts={count} | dur={clip_len}s"
    )

    state.update({
        "last_video": str(video), "last_margin": margin, "last_threshold": threshold,
        "last_max_words": max_words, "last_clip_len": clip_len, "last_fade": fade,
        "last_fade_duration": fade_duration, "last_sub_style": style, "last_action": action,
    })

    summary: list[tuple[str, dict]] = []
    params = {"perfil": plan.get("perfil"), "margen": margin, "umbral": threshold, "palabras_por_bloque": max_words,
              "estilo": style, "formato": fmt, "seguimiento": tracking, "resaltar": highlight, "fade": fade}
    if action == "cortar":
        res = cmd_cortar(video, margin=margin, threshold=threshold, fade=fade, fade_duration=fade_duration,
                         tracking=tracking)
        _remember(state, res)
        shown = {"xml": res.get("xml"), **({"fade_video": res.get("fade_video")} if fade else {})}
        batch = write_batch_summary(_active_work_dir(), video, action, params, [res])
        summary += [("", shown), ("Lote", batch)] if batch else [("", shown)]
    elif action == "subtitular":
        if not plan.get("include_subtitles", True) or not plan.get("make_srt", True):
            log.info("[INFO] Subtítulos/SRT desactivados; no hay entregables que generar.")
            save_state(state)
            return
        res = cmd_subtitular(video, max_words=max_words, style=style, highlight=highlight)
        _remember(state, res)
        shown = {"srt": res.get("srt")}
        batch = write_batch_summary(_active_work_dir(), video, action, params, [res])
        summary += [("", shown), ("Lote", batch)] if batch else [("", shown)]
    elif action == "shorts":
        wpg = max(2, min(5, max_words))
        shorts_out = cmd_shorts(
            video, count=count, clip_len=clip_len, margin=margin, threshold=threshold,
            words_per_group=wpg, fade=fade, fade_duration=fade_duration,
            sub_style=style, fmt=fmt, tracking=tracking, highlight=highlight,
            detect_highlights=plan.get("highlights", True),
            include_subtitles=plan.get("include_subtitles", True),
            make_srt=plan.get("make_srt", True), make_xml=plan.get("make_xml", True),
            cut_silence=plan.get("cut_silence", True),
        )
        if not plan.get("make_xml", True):
            for item in shorts_out:
                item["xml"] = None
        if not plan.get("include_subtitles", True) or not plan.get("make_srt", True):
            for item in shorts_out:
                item["srt"] = None
        state["last_shorts"] = shorts_out
        state["last_shorts_params"] = {
            "margin": margin, "threshold": threshold, "words": wpg, "fade": fade, "fade_duration": fade_duration,
            "style": style, "fmt": fmt or CFG["shorts"]["formato"], "tracking": tracking,
            "highlight": highlight,
        }
        for i, entry in enumerate(shorts_out, 1):
            shown = {k: v for k, v in entry.items() if fade or k != "fade_video"}
            summary.append((f"Short #{i}", shown))
        batch = write_batch_summary(_active_short_dir(), video, action, params, shorts_out)
        if batch:
            summary.append(("Lote", batch))
    else:
        if action != "preparar":
            log.warning(f"[AVISO] Acción desconocida '{action}', ejecutando 'preparar'.")
            action = "preparar"
        if plan.get("include_subtitles", True) and plan.get("make_srt", True):
            res = _run_preparar(video, margin, threshold, fade, fade_duration, max_words, style, state,
                                tracking=tracking, highlight=highlight)
        elif plan.get("cut_silence", True):
            cut_res = cmd_cortar(video, margin=margin, threshold=threshold, fade=fade,
                                 fade_duration=fade_duration, tracking=tracking)
            res = {"xml": cut_res.get("xml"), "fade_video": cut_res.get("fade_video")}
            _remember(state, res)
        else:
            res = {}
        batch = write_batch_summary(_active_work_dir(), video, action, params, [res])
        summary += [("", res), ("Lote", batch)] if batch else [("", res)]

    if not plan.get("make_xml", True):
        for _, result in summary:
            xml_path = result.get("xml") if isinstance(result, dict) else None
            if xml_path:
                try:
                    Path(xml_path).unlink(missing_ok=True)
                except OSError:
                    pass
                result.pop("xml", None)
        state.pop("last_xml", None)
    save_state(state)
    print_summary(f"{action} · {video.name}", summary)


def execute_structured_task(payload: dict):
    if not isinstance(payload, dict):
        raise ValueError("El archivo de tarea debe contener un objeto JSON.")
    if payload.get("action") == "iterar":
        plan = {"action": "iterar", "idx": int(payload.get("idx", 1)),
                "clip_len": payload.get("clip_len"), "delta": None,
                "sub_style": payload.get("sub_style"), "formato": payload.get("formato"),
                "seguimiento": payload.get("seguimiento"), "resaltar": payload.get("resaltar"),
                "max_words": payload.get("max_words")}
        execute_iteration(plan)
        return
    action = str(payload.get("action", "preparar"))
    allowed = {"shorts", "resumen", "preparar", "subtitular", "cortar"}
    if action not in allowed:
        raise ValueError(f"Acción estructurada no válida: {action}")
    files = [str(x) for x in payload.get("files", []) if str(x).strip()]
    file_name = str(payload.get("file") or (files[0] if files else ""))
    profile = payload.get("profile")
    prof = CFG.get("perfiles", {}).get(profile, {}) if profile else {}
    plan = {
        "action": action, "file": file_name, "files": files or ([file_name] if file_name else []),
        "summary_duration": float(payload.get("summary_duration", payload.get("clip_len", 300.0))),
        "perfil_resumen": profile if profile in {"gaming_dinamico", "short_gaming", "predica", "podcast", "ritmo_rapido"} else "predica",
        "margin": str(payload.get("margin", prof.get("margen", CFG["cortes"]["margen"]))),
        "threshold": str(payload.get("threshold", prof.get("umbral", CFG["cortes"]["umbral"]))),
        "max_words": int(payload.get("max_words", prof.get("palabras_por_bloque", CFG["subtitulos"]["palabras_por_bloque"]))),
        "count": int(payload.get("count", prof.get("cantidad", CFG["shorts"]["cantidad"]))),
        "clip_len": float(payload.get("clip_len", prof.get("duracion", CFG["shorts"]["duracion"]))),
        "fade": bool(payload.get("fade", CFG["cortes"]["fade"])),
        "fade_duration": str(payload.get("fade_duration", CFG["cortes"]["fade_duracion"])),
        "sub_style": payload.get("sub_style", prof.get("estilo", CFG["subtitulos"]["estilo"])),
        "perfil": profile, "formato": payload.get("formato", prof.get("formato", CFG["shorts"]["formato"])),
        "seguimiento": bool(payload.get("seguimiento", prof.get("seguimiento", CFG["seguimiento"]["activo"]))),
        "resaltar": payload.get("resaltar", prof.get("resaltar_palabra")),
        "include_subtitles": bool(payload.get("include_subtitles", True)),
        "cut_silence": bool(payload.get("cut_silence", True)),
        "make_mp4": bool(payload.get("make_mp4", True)),
        "make_xml": bool(payload.get("make_xml", True)),
        "make_srt": bool(payload.get("make_srt", True)),
        "highlights": bool(payload.get("highlights", True)),
    }
    if not file_name and action != "resumen":
        raise ValueError("La tarea no contiene archivo de video.")
    if action == "preparar" and not plan["cut_silence"]:
        plan["action"] = "subtitular" if plan["include_subtitles"] and plan["make_srt"] else "cortar"
    if action == "cortar" and not plan["cut_silence"]:
        log.warning("[AVISO] Cortar silencios está desactivado; no se ejecutará el corte.")
        return
    if not plan["include_subtitles"] or not plan["make_srt"]:
        if plan["action"] == "subtitular":
            log.info("[INFO] Exportación SRT desactivada en la tarea.")
            return
    if payload.get("whisper_device"):
        CFG["whisper"]["device"] = payload["whisper_device"]
    if "make_mp4" in payload:
        CFG["cortes"]["generar_video_fade"] = bool(payload["make_mp4"])
    if payload.get("fps"):
        CFG["shorts"]["salida_fps"] = payload["fps"]
    execute_plan(plan)


def preflight_environment() -> dict:
    """Chequeo rápido, no bloqueante, de herramientas antes de procesar."""
    import importlib.util
    report = {}
    for label, executable in (("ffmpeg", FFMPEG), ("ffprobe", FFPROBE), ("auto-editor", AUTO_EDITOR)):
        resolved = shutil.which(str(executable)) or (str(Path(executable).expanduser().resolve())
                    if Path(str(executable)).expanduser().is_file() else None)
        report[label] = {"ok": bool(resolved), "path": resolved}
        if not resolved:
            log.warning(f"[PRECHECK] No se encontró {label}: {executable}")
    report["whisper_worker.py"] = {"ok": WORKER_FILE.is_file(), "path": str(WORKER_FILE)}
    if not WORKER_FILE.is_file():
        log.warning(f"[PRECHECK] Falta whisper_worker.py: {WORKER_FILE}")
    report["faster_whisper"] = {"ok": importlib.util.find_spec("faster_whisper") is not None}
    if not report["faster_whisper"]["ok"]:
        log.warning("[PRECHECK] faster-whisper no está instalado en el Python actual.")
    cuda = {"available": False, "detail": "No comprobado"}
    try:
        import torch
        cuda = {"available": bool(torch.cuda.is_available()),
                "detail": torch.cuda.get_device_name(0) if torch.cuda.is_available() else "CPU"}
    except Exception as exc:
        cuda = {"available": False, "detail": f"torch no disponible: {exc}"}
    report["cuda"] = cuda
    log.info("[PRECHECK] " + " | ".join(
        f"{k}: {'OK' if v.get('ok', v.get('available', False)) else 'NO'}"
        for k, v in report.items()))
    return report


def main():
    global ACTIVE_RUN_DIR
    import argparse
    ap = argparse.ArgumentParser(description="Automatizador de edición para Premiere")
    ap.add_argument("orden", nargs="*", help="Orden en lenguaje natural")
    ap.add_argument("--validar-config", action="store_true", help="Valida config.json y termina")
    ap.add_argument("--task-json", help="Ejecuta una tarea estructurada JSON enviada por la interfaz")
    ap.add_argument("--solo-plan", action="store_true", help="Muestra el plan sin ejecutar procesos")
    ap.add_argument("--render-srt", help="Valida un SRT existente para importarlo en Premiere")
    ap.add_argument("--video", help="Video asociado al SRT para renderizar")
    ap.add_argument("--estilo", default=None, help="Estilo de subtítulos al renderizar SRT")
    ap.add_argument("--resumir", nargs="+", help="Uno o más videos o carpetas para un resumen multipista")
    ap.add_argument("--duracion-resumen", type=float, default=300.0, help="Duración objetivo del resumen en segundos")
    ap.add_argument("--perfil-resumen", choices=["gaming_dinamico", "short_gaming", "predica", "podcast", "ritmo_rapido"], default="predica")
    ap.add_argument("--sin-intro", action="store_true", help="No insertar el saludo inicial en gaming_dinamico")
    ap.add_argument("--diarizar", action="store_true", help="Intentar diarización opcional con pyannote.audio")
    ap.add_argument("--motion-graphics-json", help="JSON con piezas gráficas para crear un XMEML sin video base")
    ap.add_argument("--motion-fps", default="30/1", help="FPS de la secuencia gráfica, por ejemplo 30000/1001")
    ap.add_argument("--motion-size", default="1920x1080", help="Resolución de la secuencia gráfica")
    args = ap.parse_args()
    if args.task_json:
        try:
            task = json.loads(Path(args.task_json).expanduser().resolve().read_text(encoding="utf-8-sig"))
            execute_structured_task(task)
            return
        except Exception as exc:
            log.exception("[ERROR] No se pudo ejecutar la tarea estructurada: %s", exc)
            raise SystemExit(2)
    if args.validar_config:
        try:
            raw_config = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
            if not isinstance(raw_config, dict):
                raise ValueError("La raíz debe ser un objeto JSON.")
            errors = validate_config(_deep_merge(DEFAULT_CONFIG, raw_config))
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            print(f"[CONFIG ERROR] No se pudo leer config.json: {exc}")
            raise SystemExit(2)
        if errors:
            for error in errors:
                print("[CONFIG ERROR]", error)
            raise SystemExit(2)
        print("[OK] config.json válido")
        return
    if CONFIG_ERRORS:
        for error in CONFIG_ERRORS:
            log.error("[CONFIG ERROR] " + error)
        raise SystemExit(2)
    if args.task_json or args.resumir or args.orden or args.motion_graphics_json or args.render_srt:
        preflight_environment()
    if args.motion_graphics_json:
        payload = json.loads(Path(args.motion_graphics_json).expanduser().resolve().read_text(encoding="utf-8-sig"))
        items = payload.get("items", payload if isinstance(payload, list) else [])
        num, _, den = str(args.motion_fps).partition("/")
        width, _, height = str(args.motion_size).lower().partition("x")
        out = Path(payload.get("output", "motion_graphics.xml")).expanduser().resolve() if isinstance(payload, dict) else Path("motion_graphics.xml").resolve()
        result = build_motion_graphics_xml(items, out, int(num), int(den or 1), int(width), int(height))
        print(f"[OK] Secuencia de Motion Graphics creada: {result}")
        raise SystemExit(0)
    if args.render_srt:
        if not args.video:
            ap.error("--render-srt requiere --video")
        video, srt = Path(args.video), Path(args.render_srt)
        if not video.exists() or not srt.exists():
            ap.error("El video o el SRT indicado no existe")
        print(f"[OK] SRT editable validado: {srt}")
        print("[INFO] No se generan overlays .mov. Importa el SRT directamente en Premiere Pro.")
        raise SystemExit(0)
    if args.resumir:
        videos = _expand_video_inputs(args.resumir)
        if not videos:
            ap.error("--resumir requiere al menos un video válido o una carpeta con videos")
        work_dir, _ = _new_run_dirs("resumen", videos[0])
        ACTIVE_RUN_DIR = work_dir.parent
        result = cmd_resumen_multi(videos, args.duracion_resumen, args.perfil_resumen, include_intro=not args.sin_intro, diarize=args.diarizar)
        print_summary(f"resumen · {len(videos)} videos", [("", result)])
        raise SystemExit(0)
    if args.orden:
        order = " ".join(args.orden)
        plan = parse_by_heuristics(order) if args.solo_plan else interpret_order_with_llm(order)
        if args.solo_plan:
            video = resolve_video_path(plan.get("file")) or Path(plan.get("file") or "")
            print(json.dumps(make_plan(video, plan.get("action", "preparar"), int(plan.get("count", CFG["shorts"]["cantidad"])),
                                      float(plan.get("clip_len", CFG["shorts"]["duracion"])), CFG), ensure_ascii=False, indent=2))
            return
        execute_plan(plan)
        return

    log.info("Asistente de órdenes para Premiere Pro listo.")
    log.info(f"Configuración: {CONFIG_FILE}")
    log.info(f"Registro detallado: {BASE_DIR / CFG['rutas']['log']}")
    log.info("Ejemplos de órdenes:")
    log.info("  hazme 3 shorts dinamicos del ultimo video")
    log.info("  perfil short_gaming partida.mp4          (también: clip_limpio, reel_vertical)")
    log.info("  corta silencios con fade de 0.25s y sigue a la persona clip1.mp4")
    log.info("  hazle subtitulos limpios a gameplay.mp4")
    log.info("  hazlo mas agresivo")
    log.info("  cambia el short 2 a 45s   |   regenera los subtitulos del ultimo short con estilo limpio")
    log.info("  salir\n")

    while True:
        try:
            line = input("orden> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line.lower() in {"salir", "exit", "quit"}:
            break
        log.debug(f"ORDEN: {line}")
        execute_plan(interpret_order_with_llm(line))


if __name__ == "__main__":
    main()