"""Construye un resumen de ejecución sin lanzar procesos externos."""
from pathlib import Path


def make_plan(video: Path, action: str, count: int, duration: float, cfg: dict) -> dict:
    return {
        "modo": "solo_plan", "accion": action, "video": str(video), "existe": video.exists(),
        "shorts": count if action == "shorts" else 0, "duracion_short_seg": duration,
        "salida_base": cfg.get("rutas", {}).get("base_dir"),
        "encoder": cfg.get("shorts", {}).get("encoder"),
        "formato": cfg.get("shorts", {}).get("formato"),
        "nota": "No se ejecutaron Whisper, FFmpeg, auto-editor ni renderizados."
    }
