"""Validación de configuración y utilidades de estructura."""
from __future__ import annotations

REQUIRED_SECTIONS = ("rutas", "herramientas", "whisper", "shorts", "seguimiento", "estilos_subtitulos")


def validate_config(cfg: dict) -> list[str]:
    errors: list[str] = []
    if not isinstance(cfg, dict):
        return ["La raíz de config.json debe ser un objeto JSON."]
    for section in REQUIRED_SECTIONS:
        if not isinstance(cfg.get(section), dict):
            errors.append(f"Falta la sección '{section}' o no es un objeto.")
    for section, key in (("rutas", "base_dir"), ("herramientas", "ffmpeg"), ("herramientas", "ffprobe")):
        if isinstance(cfg.get(section), dict) and not cfg[section].get(key):
            errors.append(f"'{section}.{key}' es obligatorio.")
    shorts = cfg.get("shorts", {})
    if isinstance(shorts, dict):
        for key in ("cantidad", "duracion", "ancho", "alto"):
            value = shorts.get(key)
            if not isinstance(value, (int, float)) or value <= 0:
                errors.append(f"'shorts.{key}' debe ser un número mayor que cero.")
        weights = shorts.get("pesos", {})
        if weights and (not isinstance(weights, dict) or any(not isinstance(v, (int, float)) or v < 0 for v in weights.values())):
            errors.append("'shorts.pesos' debe contener pesos numéricos no negativos.")
    whisper = cfg.get("whisper", {})
    if isinstance(whisper, dict) and whisper.get("word_timestamps") not in (True, False):
        errors.append("'whisper.word_timestamps' debe ser booleano.")
    intro = cfg.get("intro", {})
    if intro and not isinstance(intro, dict):
        errors.append("'intro' debe ser un objeto.")
    elif isinstance(intro, dict):
        for key in ("max_analisis_seg", "timeout_seg", "margen_fin_seg"):
            if key in intro and (not isinstance(intro[key], (int, float)) or intro[key] < 0):
                errors.append(f"'intro.{key}' debe ser un número no negativo.")
    diar = cfg.get("diarizacion", {})
    if diar and not isinstance(diar, dict):
        errors.append("'diarizacion' debe ser un objeto.")
    elif isinstance(diar, dict):
        for key in ("min_turn_seg", "margen_cambio_seg"):
            if key in diar and (not isinstance(diar[key], (int, float)) or diar[key] < 0):
                errors.append(f"'diarizacion.{key}' debe ser un número no negativo.")
    clean = cfg.get("limpieza_srt", {})
    if clean and not isinstance(clean, dict):
        errors.append("'limpieza_srt' debe ser un objeto.")
    profiles = cfg.get("perfiles", {})
    if profiles and not isinstance(profiles, dict):
        errors.append("'perfiles' debe ser un objeto.")
    elif isinstance(profiles, dict):
        for name, profile in profiles.items():
            if not isinstance(profile, dict):
                errors.append(f"'perfiles.{name}' debe ser un objeto.")
                continue
            for key in ("fragmento_resumen_seg", "separacion_resumen_seg"):
                if key in profile and (not isinstance(profile[key], (int, float)) or profile[key] <= 0):
                    errors.append(f"'perfiles.{name}.{key}' debe ser mayor que cero.")
            if "candidatos_resumen" in profile and (not isinstance(profile["candidatos_resumen"], int) or profile["candidatos_resumen"] < 1):
                errors.append(f"'perfiles.{name}.candidatos_resumen' debe ser un entero positivo.")
            weights = profile.get("pesos_analisis")
            if weights is not None and (not isinstance(weights, dict) or
                any(not isinstance(v, (int, float)) or v < 0 for v in weights.values()) or
                sum(weights.values()) <= 0):
                errors.append(f"'perfiles.{name}.pesos_analisis' debe contener pesos no negativos con suma positiva.")
    return errors


def write_config_safely(path, cfg: dict) -> str:
    """Escribe config JSON de forma atómica y conserva respaldo antes de reemplazar."""
    import json
    from pathlib import Path
    from .timeline import atomic_write
    if not isinstance(cfg, dict):
        raise TypeError("La raíz de config.json debe ser un objeto JSON.")
    errors = validate_config(cfg)
    if errors:
        raise ValueError("Configuración inválida: " + "; ".join(errors))
    payload = json.dumps(cfg, ensure_ascii=False, indent=2).encode("utf-8")
    return atomic_write(Path(path), payload, backup=True)
