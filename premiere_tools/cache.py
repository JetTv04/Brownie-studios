"""Caché persistente de transcripciones por huella de fuente y parámetros."""
from __future__ import annotations
import hashlib, json, shutil
from pathlib import Path


def fingerprint(source: Path, settings: dict) -> str:
    st = source.stat()
    payload = {"path": str(source.resolve()).lower(), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
               "settings": settings}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def restore(cache_dir: Path, key: str, srt_out: Path, words_out: Path | None = None) -> bool:
    folder = cache_dir / key
    cached_srt = folder / "transcript.srt"
    if not cached_srt.is_file():
        return False
    srt_out.parent.mkdir(parents=True, exist_ok=True)
    _atomic_copy(cached_srt, srt_out)
    cached_words = folder / "words.json"
    if words_out and cached_words.is_file():
        _atomic_copy(cached_words, words_out)
    return True


def store(cache_dir: Path, key: str, srt: Path, words: Path | None = None) -> None:
    folder = cache_dir / key
    folder.mkdir(parents=True, exist_ok=True)
    _atomic_copy(srt, folder / "transcript.srt")
    if words and words.is_file():
        _atomic_copy(words, folder / "words.json")


def _atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(f".{destination.name}.tmp")
    try:
        shutil.copy2(source, tmp)
        tmp.replace(destination)
    finally:
        tmp.unlink(missing_ok=True)
