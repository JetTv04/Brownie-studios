"""Análisis visual ligero y opcional para apoyar la selección de highlights.

OpenCV se importa de forma perezosa. El muestreo se reduce a pocos FPS y baja
resolución; cualquier fallo devuelve señales vacías para no bloquear el flujo.
"""
from __future__ import annotations
from pathlib import Path
import math


def analyze_visual(video: str | Path, duration: float, *, sample_fps: float = 1.0,
                   width: int = 256, ffmpeg: str = "ffmpeg",
                   scene_threshold: float = 0.22,
                   min_scene_gap: float = 1.5) -> dict:
    result = {"activity": [], "scene_changes": [], "sample_fps": sample_fps,
              "available": False, "backend": None}
    if duration <= 0:
        return result
    try:
        import cv2  # type: ignore
        import numpy as np
        cap = cv2.VideoCapture(str(video))
        if not cap.isOpened():
            return result
        prev = None
        activities, changes = [], []
        step_seconds = 1.0 / max(0.2, sample_fps)
        sample_time = 0.0
        while sample_time < duration:
            cap.set(cv2.CAP_PROP_POS_MSEC, sample_time * 1000.0)
            ok, frame = cap.read()
            if not ok:
                sample_time += step_seconds
                continue
            h, w = frame.shape[:2]
            target_h = max(1, int(h * min(1.0, width / max(1, w))))
            small = cv2.resize(frame, (min(width, w), target_h), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            if prev is not None:
                diff = cv2.absdiff(gray, prev)
                activity = float(np.mean(diff) / 255.0)
                activities.append((sample_time, min(1.0, activity * 4.0)))
                if activity >= max(0.01, min(1.0, float(scene_threshold))):
                    if not changes or sample_time - changes[-1] >= max(0.0, float(min_scene_gap)):
                        changes.append(sample_time)
            prev = gray
            sample_time += step_seconds
        cap.release()
        result.update(activity=activities, scene_changes=changes, available=bool(activities), backend="opencv")
        return result
    except Exception:
        return result


def visual_bins(analysis: dict, n_bins: int) -> tuple[list[float], list[float]]:
    activity = [0.0] * max(0, n_bins)
    scenes = [0.0] * max(0, n_bins)
    if not analysis or not analysis.get("available"):
        return activity, scenes
    for ts, value in analysis.get("activity", []):
        i = int(float(ts))
        if 0 <= i < len(activity):
            activity[i] = max(activity[i], float(value))
    for ts in analysis.get("scene_changes", []):
        i = int(float(ts))
        if 0 <= i < len(scenes):
            scenes[i] = 1.0
    return activity, scenes


def select_scene_cut_points(scene_times: list[float], start: float, end: float,
                           words: list[tuple[str, float, float]] | None = None, *,
                           min_segment: float = 4.0,
                           min_spacing: float = 6.0, snap_tolerance: float = 1.25) -> list[float]:
    """Devuelve cortes de escena seguros, evitando microsegmentos y frases.

    `words` usa tuplas (texto, inicio, fin). Un cambio visual se acepta solo
    si puede ajustarse a una pausa/conclusión cercana; sin transcripción se
    conserva el cambio visual como fallback, respetando los mínimos temporales.
    """
    start, end = float(start), float(end)
    if end - start < 2 * max(0.1, min_segment):
        return []
    valid_words = sorted((str(t), float(a), float(b)) for t, a, b in (words or [])
                         if float(b) > float(a) and start < float(b) < end)
    safe_boundaries: list[float] = []
    if valid_words:
        for i, (token, _, word_end) in enumerate(valid_words):
            next_start = valid_words[i + 1][1] if i + 1 < len(valid_words) else word_end
            gap = next_start - word_end
            sentence_end = token.rstrip().endswith((".", "?", "!", "…"))
            if gap >= 0.18 or sentence_end:
                safe_boundaries.append(word_end)
    result: list[float] = []
    for scene in sorted(float(x) for x in (scene_times or [])):
        if not (start + min_segment <= scene <= end - min_segment):
            continue
        if valid_words:
            nearby = [b for b in safe_boundaries if abs(b - scene) <= snap_tolerance]
            if not nearby:
                continue
            point = min(nearby, key=lambda b: abs(b - scene))
        else:
            point = scene
        if point - start < min_segment or end - point < min_segment:
            continue
        if result and point - result[-1] < min_spacing:
            continue
        if not result and point - start < min_spacing:
            continue
        result.append(point)
    return result
