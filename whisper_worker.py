"""
whisper_worker.py — Transcribe un video a .srt con faster-whisper.

Lo llama ordenar.py, pero también se puede probar directo:
    py -3.12 whisper_worker.py "C:\\IA\\PremiereOrdenes\\video.mp4" "C:\\IA\\PremiereOrdenes\\video.srt" --model small --words-json "C:\\IA\\PremiereOrdenes\\video.words.json"

--words-json escribe, además del .srt, un JSON con los tiempos reales por palabra:
    {"duration": s, "blocks": [{"start","end","text","words":[{"t","s","e"}]}],
     "segments": [{"start","end","text"}], "words": [{"t","s","e"}]}
ordenar.py lo usa para resaltar la palabra activa y para puntuar momentos de los shorts.

Códigos de salida:
    0 = OK (el .srt puede quedar vacío si no se detectó voz)
    1 = error (ffmpeg, faster-whisper, modelo, etc.)
    2 = el video no tiene audio
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

EXIT_OK, EXIT_ERROR, EXIT_NO_AUDIO = 0, 1, 2

# Respaldo escalonado; se filtra según la selección explícita del usuario.
DEVICE_CONFIGS = {
    "auto": [("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8")],
    "cuda": [("cuda", "float16"), ("cuda", "int8_float16")],
    "cpu": [("cpu", "int8")],
}


def log(msg: str):
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# Audio
# ---------------------------------------------------------------------------

def has_audio_stream(video: str, ffprobe: str):
    """True/False si se puede saber; None si ffprobe no está disponible."""
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=index", "-of", "csv=p=0", video],
            capture_output=True, text=True,
        )
    except FileNotFoundError:
        return None
    if r.returncode != 0:
        return None
    return bool(r.stdout.strip())


def extract_audio(video: str, ffmpeg: str) -> np.ndarray:
    """Extrae audio mono 16 kHz con ffmpeg y lo devuelve como float32.
    Se le pasa a faster-whisper como array para NO usar PyAV (error 'metadata_errors')."""
    fd, tmp = tempfile.mkstemp(suffix=".wav", prefix="whisper_")
    os.close(fd)
    wav_path = Path(tmp)
    try:
        r = subprocess.run(
            [ffmpeg, "-y", "-i", video, "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "pcm_s16le", str(wav_path), "-loglevel", "error"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if r.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size == 0:
            detail = (r.stderr or "").strip()[-1500:]
            raise RuntimeError(f"ffmpeg no pudo extraer el audio (código {r.returncode}).\n{detail}")
        with wave.open(str(wav_path), "rb") as wf:
            raw = wf.readframes(wf.getnframes())
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    finally:
        try:
            wav_path.unlink(missing_ok=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Transcripción
# ---------------------------------------------------------------------------

def transcribe(audio: np.ndarray, model_size: str, language: str | None, word_timestamps: bool,
               initial_prompt: str | None = None, requested_device: str = "auto") -> list:
    from faster_whisper import WhisperModel

    configs = DEVICE_CONFIGS.get(requested_device, DEVICE_CONFIGS["auto"])
    last_err = None
    for attempt, (device, compute_type) in enumerate(configs, 1):
        model = None
        try:
            log(f"[WHISPER] Probando device={device} compute_type={compute_type}")
            model = WhisperModel(model_size, device=device, compute_type=compute_type)
            log(f"[WHISPER] Cargando modelo '{model_size}' ({device}/{compute_type})...")
            gen, info = model.transcribe(
                audio,
                language=language or None,
                vad_filter=True,
                word_timestamps=word_timestamps,
                initial_prompt=initial_prompt or None,
            )
            # transcribe() es perezoso: los errores CUDA aparecen al iterar.
            segs = []
            for seg in gen:
                segs.append(seg)
                if len(segs) == 1 or len(segs) % 10 == 0:
                    log(f"[PROGRESO] Whisper: {len(segs)} segmentos procesados; último hasta {float(seg.end):.1f}s")
            log(f"[WHISPER] Transcripción completada con {device}/{compute_type} ({len(segs)} segmentos)")
            return segs
        except Exception as exc:
            last_err = exc
            log(f"[WHISPER] Falló {device}/{compute_type}: {exc}")
            message = str(exc).lower()
            if device == "cuda" and any(token in message for token in ("cublas", "cudnn", "cuda", "dll")):
                log("[WHISPER] Error de CUDA detectado; se intentará el siguiente modo disponible.")
        finally:
            if model is not None:
                del model
    raise RuntimeError(f"Ninguna configuración de Whisper funcionó: {last_err}")


# ---------------------------------------------------------------------------
# Palabras -> bloques de subtítulo
# ---------------------------------------------------------------------------

_PUNCT_ONLY = re.compile(r"^[\W_]+$", re.UNICODE)


def collect_words(segs: list) -> list[list]:
    """Devuelve [[texto, inicio, fin, id_segmento], ...] con tiempos reales por palabra.
    Si un segmento no trae palabras, reparte su duración según la longitud de cada palabra."""
    words = []
    for seg_id, seg in enumerate(segs):
        seg_words = getattr(seg, "words", None) or []
        if seg_words:
            for w in seg_words:
                txt = (w.word or "").strip()
                if txt:
                    words.append([txt, float(w.start), float(w.end), seg_id])
            continue
        tokens = (seg.text or "").split()
        if not tokens:
            continue
        total_chars = sum(len(t) for t in tokens) or 1
        dur = max(0.2, float(seg.end) - float(seg.start))
        t = float(seg.start)
        for tok in tokens:
            d = dur * len(tok) / total_chars
            words.append([tok, t, t + d, seg_id])
            t += d
    return _merge_punctuation(words)


def _merge_punctuation(words: list[list]) -> list[list]:
    """Une signos sueltos a la palabra vecina: '¿'/'¡' a la siguiente, ',' '.' '?' a la anterior."""
    out: list[list] = []
    pending_prefix = ""
    for w in words:
        txt = w[0]
        if _PUNCT_ONLY.match(txt):
            if set(txt) <= set("¿¡"):
                pending_prefix += txt
            elif out:
                out[-1][0] += txt
                out[-1][2] = max(out[-1][2], w[2])
            continue
        if pending_prefix:
            txt = pending_prefix + txt
            pending_prefix = ""
        out.append([txt, w[1], w[2], w[3]])
    return out


def group_words(words: list[list], max_words: int, max_seg: float, pause: float) -> list[list[list]]:
    groups, cur = [], []
    for w in words:
        if cur:
            gap = w[1] - cur[-1][2]
            too_long = (w[2] - cur[0][1]) > max_seg
            new_segment = w[3] != cur[-1][3] and gap > 0.25
            if len(cur) >= max_words or gap > pause or too_long or new_segment:
                groups.append(cur)
                cur = []
        cur.append(w)
        # Cortar en fin de frase, o en coma si el bloque ya tiene contenido
        if re.search(r"[.?!…]$", w[0]) or (w[0].endswith(",") and len(cur) >= 2):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def normalize_text(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    t = re.sub(r"\s+([,.;:!?…%])", r"\1", t)      # sin espacio antes de signos
    t = re.sub(r"([¿¡])\s+", r"\1", t)            # sin espacio después de ¿ ¡
    t = re.sub(r",{2,}", ",", t)
    t = re.sub(r"([!?])\1+", r"\1", t)            # "!!!" -> "!"
    t = re.sub(r"^[,.;:]+\s*", "", t)             # signos sueltos al inicio
    t = re.sub(r"\s*[¿¡]+$", "", t)               # ¿ ¡ huérfanos al final
    t = t.replace("-->", "->")
    return t.strip()


def fmt_srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def build_srt(groups: list[list[list]], min_dur: float) -> tuple[str, list[dict]]:
    """Devuelve (texto .srt, bloques con palabras para el JSON). Los bloques del JSON
    llevan exactamente los mismos start/end que el .srt."""
    blocks = []
    for i, g in enumerate(groups):
        text = normalize_text(" ".join(w[0] for w in g))
        if not text:
            continue
        start = g[0][1]
        end = g[-1][2]
        next_start = groups[i + 1][0][1] if i + 1 < len(groups) else None
        end = max(end, start + min_dur)                 # duración mínima legible
        if next_start is not None:
            if next_start - end < 0.15:                 # evitar parpadeo entre bloques
                end = next_start
            end = min(end, next_start)
        if end <= start:
            end = start + 0.1
        blocks.append((start, end, text, g))

    lines, jblocks = [], []
    for idx, (st, en, txt, g) in enumerate(blocks, 1):
        lines += [str(idx), f"{fmt_srt_time(st)} --> {fmt_srt_time(en)}", txt, ""]
        jblocks.append({
            "start": round(st, 3), "end": round(en, 3), "text": txt,
            "words": [{"t": w[0], "s": round(w[1], 3), "e": round(w[2], 3)} for w in g],
        })
    return "\n".join(lines), jblocks


# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="Transcribe un video a SRT con faster-whisper.")
    ap.add_argument("video")
    ap.add_argument("out_srt")
    ap.add_argument("--model", default="small")
    ap.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto")
    ap.add_argument("--max-words", type=int, default=6)
    ap.add_argument("--language", default="es")
    ap.add_argument("--max-seg", type=float, default=2.5, help="duración máxima de un bloque (s)")
    ap.add_argument("--pause", type=float, default=0.5, help="pausa que fuerza un bloque nuevo (s)")
    ap.add_argument("--min-dur", type=float, default=0.35, help="duración mínima de un bloque (s)")
    ap.add_argument("--no-word-timestamps", action="store_true")
    ap.add_argument("--words-json", default=None, help="ruta del JSON con palabras/segmentos (opcional)")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    ap.add_argument("--ffprobe", default="ffprobe")
    ap.add_argument("--initial-prompt", default=None, help="Vocabulario propio, nombres y jerga separados por comas")
    ap.add_argument("--fillers", default="", help="Muletillas exactas a eliminar, separadas por coma")
    a = ap.parse_args()

    if not Path(a.video).exists():
        log(f"[ERROR] No existe el video: {a.video}")
        return EXIT_ERROR

    if has_audio_stream(a.video, a.ffprobe) is False:
        log(f"[ERROR] El video no tiene pista de audio, no hay nada que transcribir: {a.video}")
        return EXIT_NO_AUDIO

    log("[PASO 1/3] Extrayendo audio con FFmpeg...")
    try:
        audio = extract_audio(a.video, a.ffmpeg)
    except RuntimeError as exc:
        log(f"[ERROR] {exc}")
        return EXIT_ERROR
    if audio.size < 1600:  # < 0.1 s
        log("[ERROR] El audio extraído está vacío.")
        return EXIT_NO_AUDIO

    log(f"[PASO 2/3] Iniciando Whisper: modelo={a.model}, dispositivo={a.device}, audio={audio.size / 16000:.1f}s")
    try:
        segs = transcribe(audio, a.model, a.language, word_timestamps=not a.no_word_timestamps,
                          initial_prompt=a.initial_prompt, requested_device=a.device)
    except ImportError as exc:
        log(f"[ERROR] No se pudo importar faster-whisper en este Python ({sys.executable}): {exc}")
        return EXIT_ERROR
    except RuntimeError as exc:
        log(f"[ERROR] {exc}")
        return EXIT_ERROR

    log("[PASO 3/3] Construyendo bloques SRT y JSON de palabras...")
    words = collect_words(segs)
    fillers = {x.strip().lower() for x in a.fillers.split(",") if x.strip()}
    if fillers:
        words = [w for w in words if re.sub(r"^[¿¡]+|[,.;:!?…]+$", "", w[0]).lower() not in fillers]
    if not words:
        log("[AVISO] No se detectó voz en el audio; el .srt queda vacío.")
    groups = group_words(words, max(1, a.max_words), a.max_seg, a.pause)
    srt, jblocks = build_srt(groups, a.min_dur)

    Path(a.out_srt).write_text(srt, encoding="utf-8")
    log(f"[WHISPER] Subtítulos SRT listos ({len(groups)} bloques): {a.out_srt}")

    if a.words_json:
        try:
            payload = {
                "duration": round(float(audio.size) / 16000.0, 3),
                "blocks": jblocks,
                "segments": [{"start": round(float(s.start), 3), "end": round(float(s.end), 3),
                              "text": (s.text or "").strip()} for s in segs],
                "words": [{"t": w[0], "s": round(w[1], 3), "e": round(w[2], 3)} for w in words],
            }
            Path(a.words_json).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            log(f"[WHISPER] JSON de palabras listo ({len(words)} palabras): {a.words_json}")
        except Exception as exc:
            log(f"[AVISO] No se pudo escribir el JSON de palabras: {exc}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
