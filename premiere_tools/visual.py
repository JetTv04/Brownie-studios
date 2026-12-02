"""Análisis visual ligero y opcional para apoyar la selección de highlights.

OpenCV se importa de forma perezosa. El muestreo se reduce a pocos FPS y baja
resolución; cualquier fallo devuelve señales vacías para no bloquear el flujo.
"""
from __future__ import annotations
from pathlib import Path
import math


def analyze_visual(video: str | Path, duration: float, *, sample_fps: float = 1.0,
                   width: int = 256, ffmpeg: str = "ffmpeg") -> dict:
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
                if activity >= 0.22:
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
