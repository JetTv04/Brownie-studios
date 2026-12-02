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
import gc
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

EXIT_OK, EXIT_ERROR, EXIT_NO_AUDIO = 0, 1, 2

CUDA_ERROR_TOKENS = (
    "cublas",
    "cudnn",
    "cuda",
    "cufft",
    "dll",
    "not found",
    "cannot be loaded",
    "no kernel image",
    "out of memory",
)

_DLL_HANDLES = []



def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Escribe resultados completos; evita SRT/JSON truncados si el proceso se interrumpe."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

def log(msg: str):
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# Registro de DLLs de NVIDIA / CUDA en Windows y selección de dispositivo
# ---------------------------------------------------------------------------

def _candidate_nvidia_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()
    bases = [
        Path(sys.prefix),
        Path(sys.executable).resolve().parent,
        Path(sys.executable).resolve().parent.parent,
        Path(__file__).resolve().parent,
    ]
    for base in bases:
        for rel in (
            Path("."),
            Path("Library") / "bin",
            Path("Scripts"),
            Path("Lib") / "site-packages" / "nvidia",
            Path("venv") / "Lib" / "site-packages" / "nvidia",
        ):
            p = (base / rel).resolve()
            key = str(p).lower()
            if key not in seen and p.exists():
                seen.add(key)
                roots.append(p)
    return roots


def register_nvidia_dll_paths() -> list[str]:
    """Registra carpetas bin de nvidia-cublas-cu12 / nvidia-cudnn-cu12 en Windows."""
    if os.name != "nt":
        return []

    added: list[str] = []
    seen: set[str] = set()

    for root in _candidate_nvidia_roots():
        if root.name.lower() == "nvidia":
            for sub in ("cublas", "cudnn", "cuda_runtime", "cufft"):
                bin_dir = root / sub / "bin"
                if bin_dir.is_dir():
                    s = str(bin_dir.resolve())
                    if s.lower() not in seen:
                        seen.add(s.lower())
                        added.append(s)
        else:
            s = str(root.resolve())
            if s.lower() not in seen and any(
                (root / dll).is_file() for dll in ("cublas64_12.dll", "cudnn64_9.dll", "cudnn64_8.dll")
            ):
                seen.add(s.lower())
                added.append(s)

    for folder in added:
        if hasattr(os, "add_dll_directory"):
            try:
                _DLL_HANDLES.append(os.add_dll_directory(folder))
            except OSError:
                pass

    if added:
        current_path = os.environ.get("PATH", "")
        path_parts = [p for p in current_path.split(os.pathsep) if p]
        existing_low = {p.lower() for p in path_parts}
        new_parts = [f for f in added if f.lower() not in existing_low]
        if new_parts:
            os.environ["PATH"] = os.pathsep.join(new_parts + path_parts)

    return added


def _has_cublas12() -> bool:
    """Comprueba si cublas64_12.dll es accesible en PATH o en paquetes nvidia/venv."""
    if shutil.which("cublas64_12.dll"):
        return True

    for env_path in os.environ.get("PATH", "").split(os.pathsep):
        if env_path and (Path(env_path) / "cublas64_12.dll").is_file():
            return True

    for root in _candidate_nvidia_roots():
        if (root / "cublas64_12.dll").is_file():
            return True
        if root.name.lower() == "nvidia":
            for dll in root.rglob("cublas64_12.dll"):
                if dll.is_file():
                    return True

    return False


def _is_cuda_related_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(token in msg for token in CUDA_ERROR_TOKENS)


def _release_device_resources():
    gc.collect()
    try:
        import torch  # opcional
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def get_device_configs(requested_device: str) -> list[tuple[str, str]]:
    """Devuelve la lista ordenada de (device, compute_type) a probar."""
    if requested_device == "cpu":
        return [("cpu", "int8"), ("cpu", "float32")]

    if requested_device == "cuda":
        if not _has_cublas12():
            log("[WHISPER] Aviso: no se detectó cublas64_12.dll previamente; se intentará CUDA por selección explícita.")
        return [("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8")]

    # Modo "auto": si no hay cublas64_12.dll disponible, pasa directo a CPU sin perder tiempo.
    if not _has_cublas12():
        log("[WHISPER] cublas64_12.dll no disponible en el entorno; usando CPU directamente.")
        return [("cpu", "int8"), ("cpu", "float32")]

    return [("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8"), ("cpu", "float32")]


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
    register_nvidia_dll_paths()
    from faster_whisper import WhisperModel

    configs = get_device_configs(requested_device)
    last_err = None
    for device, compute_type in configs:
        model = None
        try:
            log(f"[WHISPER] Probando device={device} compute_type={compute_type}")
            model = WhisperModel(model_size, device=device, compute_type=compute_type)
            log(f"[WHISPER] Cargando modelo '{model_size}' ({device}/{compute_type})...")
            gen, _info = model.transcribe(
                audio,
                language=language or None,
                vad_filter=True,
                word_timestamps=word_timestamps,
                initial_prompt=initial_prompt or None,
            )
            # transcribe() es perezoso: los errores de ejecución aparecen al iterar.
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
            if device == "cuda" and _is_cuda_related_error(exc):
                log("[WHISPER] Error de CUDA/DLL detectado; se pasará al siguiente modo disponible.")
        finally:
            if model is not None:
                del model
            _release_device_resources()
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
    if pending_prefix and out:
        out[-1][0] = out[-1][0] + pending_prefix
    return out


def group_words(words: list[list], max_words: int, max_seg: float, pause: float) -> list[list[list]]:
    max_words = max(1, int(max_words))
    max_seg = max(0.2, float(max_seg))
    pause = max(0.05, float(pause))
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
        if re.search(r"[.?!…]$", w[0]) or (w[0].endswith(",") and len(cur) >= 2):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def normalize_text(text: str) -> str:
    t = re.sub(r"\s+", " ", text).strip()
    t = re.sub(r"\s+([,.;:!?…%])", r"\1", t)
    t = re.sub(r"([¿¡])\s+", r"\1", t)
    t = re.sub(r",{2,}", ",", t)
    t = re.sub(r"([!?])\1+", r"\1", t)
    t = re.sub(r"^[,.;:]+\s*", "", t)
    t = re.sub(r"\s*[¿¡]+$", "", t)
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
    min_dur = max(0.05, float(min_dur))
    blocks = []
    for i, g in enumerate(groups):
        text = normalize_text(" ".join(w[0] for w in g))
        if not text:
            continue
        start = g[0][1]
        end = g[-1][2]
        next_start = groups[i + 1][0][1] if i + 1 < len(groups) else None
        end = max(end, start + min_dur)
        if next_start is not None:
            if next_start - end < 0.15:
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
    if fillers and words:
        before_cnt = len(words)
        words = [w for w in words if re.sub(r"^[¿¡]+|[,.;:!?…]+$", "", w[0]).lower() not in fillers]
        removed = before_cnt - len(words)
        if removed > 0:
            log(f"[WHISPER] Muletillas eliminadas: {removed}")
    if not words:
        log("[AVISO] No se detectó voz en el audio; el .srt queda vacío.")
    groups = group_words(words, max(1, a.max_words), a.max_seg, a.pause)
    srt, jblocks = build_srt(groups, a.min_dur)

    out_srt_path = Path(a.out_srt)
    out_srt_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(out_srt_path, srt, encoding="utf-8")
    log(f"[WHISPER] Subtítulos SRT listos ({len(groups)} bloques): {out_srt_path}")

    if a.words_json:
        try:
            words_json_path = Path(a.words_json)
            words_json_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "duration": round(float(audio.size) / 16000.0, 3),
                "blocks": jblocks,
                "segments": [{"start": round(float(s.start), 3), "end": round(float(s.end), 3),
                              "text": (s.text or "").strip()} for s in segs],
                "words": [{"t": w[0], "s": round(w[1], 3), "e": round(w[2], 3)} for w in words],
            }
            atomic_write_text(words_json_path, json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            log(f"[WHISPER] JSON de palabras listo ({len(words)} palabras): {words_json_path}")
        except Exception as exc:
            log(f"[AVISO] No se pudo escribir el JSON de palabras: {exc}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())