"""Utilidades SRT: limpieza opcional, remapeo y marcadores de hablante."""
from __future__ import annotations
import re
from pathlib import Path


def stamp(seconds: float) -> str:
    ms = max(0, int(round(float(seconds) * 1000)))
    h, ms = divmod(ms, 3_600_000); m, ms = divmod(ms, 60_000); s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def parse_srt(path: Path) -> list[tuple[float, float, str]]:
    if not path.is_file():
        return []
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    out = []
    for chunk in re.split(r"\r?\n\s*\r?\n", raw.strip()):
        lines = [x.strip() for x in chunk.splitlines() if x.strip()]
        if len(lines) < 2:
            continue
        ti = 1 if lines[0].isdigit() else 0
        m = re.match(r"(\d{2}):(\d{2}):(\d{2})[,\.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,\.](\d{3})", lines[ti])
        if not m:
            continue
        v = [int(x) for x in m.groups()]
        a = v[0]*3600 + v[1]*60 + v[2] + v[3]/1000
        b = v[4]*3600 + v[5]*60 + v[6] + v[7]/1000
        if b > a:
            out.append((a, b, " ".join(lines[ti+1:])))
    return out


def clean_text(text: str, fillers: list[str] | tuple[str, ...]) -> str:
    result = text
    for phrase in sorted((str(x).strip() for x in fillers if str(x).strip()), key=len, reverse=True):
        result = re.sub(rf"(?i)(?<!\w){re.escape(phrase)}(?!\w)", "", result)
    result = re.sub(r"\s+([,.;:!?])", r"\1", result)
    result = re.sub(r"[,;:]\s*[,;:]+", ",", result)
    result = re.sub(r"\s{2,}", " ", result).strip(" ,;-")
    return result


def write_montage_srt(segments: list[dict], output: Path, transcribe_source,
                      fillers: list[str] | None = None, speaker_turns: dict[str, list[dict]] | None = None) -> str:
    """Remapea cada cue al reloj de la secuencia final; devuelve ruta del SRT."""
    cursor, cues = 0.0, []
    for seg in segments:
        source = Path(seg["source"]).resolve()
        srt_path = Path(transcribe_source(source))
        for a, b, text in parse_srt(srt_path):
            lo, hi = max(a, float(seg["start"])), min(b, float(seg["end"]))
            if hi <= lo:
                continue
            text = clean_text(text, fillers or [])
            if text:
                cues.append((cursor + lo - float(seg["start"]), cursor + hi - float(seg["start"]), text))
        cursor += float(seg["end"]) - float(seg["start"])
    cues.sort(key=lambda x: x[0])
    lines = []
    for i, (a, b, text) in enumerate(cues, 1):
        lines.extend((str(i), f"{stamp(a)} --> {stamp(b)}", text, ""))
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8-sig", newline="\n")
    return str(output)
