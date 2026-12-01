"""Filtros FFmpeg reutilizables para audio de entrega."""


def master_filter(target_lufs: float = -14.0, true_peak: float = -1.5, limiter: float = 0.95) -> str:
    return f"loudnorm=I={target_lufs}:TP={true_peak}:LRA=11,alimiter=limit={limiter}:attack=5:release=50"


def fade_filter(duration: float, clip_duration: float) -> str:
    d = max(0.01, min(float(duration), max(0.01, clip_duration / 2)))
    return f"afade=t=in:st=0:d={d:.3f},afade=t=out:st={max(0.0, clip_duration-d):.3f}:d={d:.3f}"
