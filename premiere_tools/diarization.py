"""Diarización opcional con pyannote.audio. Nunca inventa hablantes si falla."""
from __future__ import annotations
import os, subprocess, tempfile
from pathlib import Path


def diarize_video(video: Path, ffmpeg: str, cfg: dict, logger=None) -> list[dict]:
    dc = cfg.get("diarizacion", {})
    if not dc.get("activo", False):
        return []
    token = os.environ.get(str(dc.get("token_env", "HF_TOKEN")), "")
    if not token:
        if logger: logger.warning("[DIARIZACION] Falta token Hugging Face; se omite sin bloquear el resumen.")
        return []
    try:
        from pyannote.audio import Pipeline
        model = str(dc.get("modelo", "pyannote/speaker-diarization-3.1"))
        try:
            pipeline = Pipeline.from_pretrained(model, token=token)
        except TypeError:
            pipeline = Pipeline.from_pretrained(model, use_auth_token=token)
        with tempfile.TemporaryDirectory(prefix="premiere_diar_") as td:
            wav = Path(td) / "audio.wav"
            proc = subprocess.run([ffmpeg, "-y", "-i", str(Path(video).resolve()), "-vn", "-ac", "1", "-ar", "16000", str(wav), "-loglevel", "error"],
                                  capture_output=True, text=True)
            if proc.returncode or not wav.is_file():
                raise RuntimeError(proc.stderr[-500:])
            diarization = pipeline(str(wav))
            raw = []
            for turn, _, speaker in diarization.itertracks(yield_label=True):
                raw.append({"start": float(turn.start), "end": float(turn.end), "speaker": str(speaker)})
        raw.sort(key=lambda x: x["start"])
        min_dur = float(dc.get("min_turn_seg", 1.0))
        min_gap = float(dc.get("margen_cambio_seg", 0.65))
        turns = []
        for item in raw:
            if item["end"] - item["start"] < min_dur:
                continue
            if turns and turns[-1]["speaker"] == item["speaker"] and item["start"] - turns[-1]["end"] <= min_gap:
                turns[-1]["end"] = item["end"]
            else:
                turns.append(item)
        return turns
    except Exception as exc:
        if logger: logger.warning(f"[DIARIZACION] No disponible ({exc}); se continúa sin etiquetas de voz.")
        return []
