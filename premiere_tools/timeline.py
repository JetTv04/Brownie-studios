"""Modelo interno de timeline y exportación XMEML segura para Premiere Pro.

La construcción se realiza en memoria, se valida y solo entonces se serializa.
No requiere dependencias opcionales.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Any
from xml.etree.ElementTree import Element, SubElement, tostring
from xml.dom import minidom
import os
import tempfile
import math


def _rate(parent, fps_num: int, fps_den: int) -> None:
    fps_num, fps_den = int(fps_num), int(fps_den)
    if fps_num <= 0 or fps_den <= 0:
        raise ValueError(f"FPS no válido: {fps_num}/{fps_den}")
    r = SubElement(parent, "rate")
    nominal = int(round(fps_num / fps_den))
    SubElement(r, "timebase").text = str(max(1, nominal))
    # XMEML usa timebase nominal + ntsc para fracciones típicas de 1000/1001.
    ntsc = abs((fps_num / fps_den) / nominal - 1000 / 1001) < 0.0005
    SubElement(r, "ntsc").text = "TRUE" if ntsc else "FALSE"


def _file_uri(path: Path) -> str:
    return path.resolve().as_uri()


def backup_file(path: Path, suffix: str = ".bak") -> Path | None:
    """Crea una copia íntegra antes de sobrescribir un archivo existente."""
    path = Path(path)
    if not path.is_file():
        return None
    backup = path.with_suffix(path.suffix + suffix)
    # Evita destruir el primer respaldo: añade numeración si ya existe.
    if backup.exists():
        n = 1
        while path.with_suffix(path.suffix + f"{suffix}.{n}").exists():
            n += 1
        backup = path.with_suffix(path.suffix + f"{suffix}.{n}")
    import shutil
    shutil.copy2(path, backup)
    return backup


def atomic_write(path: Path, data: bytes, *, backup: bool = True) -> str:
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup:
        backup_file(path)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return str(path)


@dataclass(frozen=True)
class FrameRange:
    start: int
    end: int

    def __post_init__(self):
        if self.start < 0 or self.end <= self.start:
            raise ValueError(f"Rango de frames inválido [{self.start}, {self.end})")

    @property
    def duration(self) -> int:
        return self.end - self.start


@dataclass
class TimelineClip:
    source: Path
    source_range: FrameRange
    timeline_range: FrameRange
    source_info: dict
    media_type: str = "video"
    name: str = ""
    motion: list[dict] = field(default_factory=list)
    transitions: list[dict] = field(default_factory=list)


@dataclass
class TimelineTrack:
    name: str
    media_type: str
    clips: list[TimelineClip] = field(default_factory=list)


@dataclass
class TimelineModel:
    name: str
    fps_num: int
    fps_den: int
    width: int
    height: int
    video_tracks: list[TimelineTrack] = field(default_factory=list)
    audio_tracks: list[TimelineTrack] = field(default_factory=list)
    markers: list[dict] = field(default_factory=list)
    duration_frames: int = 0

    @property
    def fps(self) -> float:
        return self.fps_num / self.fps_den

    def validate(self) -> list[str]:
        errors: list[str] = []
        if self.fps_num <= 0 or self.fps_den <= 0:
            errors.append("FPS de secuencia inválido.")
        if self.width <= 0 or self.height <= 0:
            errors.append("Resolución de secuencia inválida.")
        for track in self.video_tracks + self.audio_tracks:
            previous_end = -1
            for clip in track.clips:
                if clip.timeline_range.start < previous_end:
                    errors.append(f"Solapamiento no declarado en pista {track.name}: {clip.name}")
                previous_end = max(previous_end, clip.timeline_range.end)
                duration = clip.timeline_range.duration
                media_duration = clip.source_info.get("duration")
                # Mantener el FPS racional exacto: denominadores 1001 son habituales
                # (23.976/29.97) y no deben truncarse a 1.
                source_num = float(clip.source_info.get("fps_num", self.fps_num))
                source_den = float(clip.source_info.get("fps_den", self.fps_den))
                source_fps = source_num / source_den if source_den else 0.0
                if source_fps <= 0 or not math.isfinite(source_fps):
                    errors.append(f"FPS de origen inválido en {clip.name}.")
                else:
                    source_seconds = clip.source_range.duration / source_fps
                    timeline_seconds = duration / self.fps if self.fps > 0 else 0.0
                    # Cada extremo se cuantiza por separado en el timebase de origen
                    # y el de secuencia. Dos frames cubren redondeos de ambos lados.
                    timeline_fps = self.fps
                    tolerance = max(2.0 / timeline_fps, 2.0 / source_fps, 0.04) if timeline_fps > 0 else 0.04
                    if abs(source_seconds - timeline_seconds) > tolerance + 1e-9:
                        errors.append(f"Duración timeline/source distinta en {clip.name} "
                                      f"({timeline_seconds:.4f}s vs {source_seconds:.4f}s; "
                                      f"tolerancia {tolerance:.4f}s).")
                if media_duration and clip.source_range.end > round(float(media_duration) * source_fps) + 1:
                    errors.append(f"Rango excede el medio: {clip.source}")
                for transition in clip.transitions:
                    length = int(transition.get("duration", 0))
                    if length < 0 or length * 2 > duration:
                        errors.append(f"Transición demasiado larga en {clip.name}.")
                last_when = -1
                for keyframe in clip.motion:
                    when = int(keyframe.get("when", -1))
                    if when < 0 or when >= duration:
                        errors.append(f"Keyframe Motion fuera del clip {clip.name}: {when}.")
                    if when < last_when:
                        errors.append(f"Keyframes Motion desordenados en {clip.name}.")
                    last_when = when
                    scale = float(keyframe.get("scale", 1.0))
                    if not math.isfinite(scale) or scale <= 0:
                        errors.append(f"Escala Motion inválida en {clip.name}.")
                    shift = keyframe.get("shift", (0.0, 0.0))
                    try:
                        valid_shift = len(shift) == 2 and all(math.isfinite(float(v)) for v in shift)
                    except (TypeError, ValueError):
                        valid_shift = False
                    if not valid_shift:
                        errors.append(f"Centro Motion inválido en {clip.name}.")
        if self.duration_frames < max(
            [c.timeline_range.end for t in self.video_tracks + self.audio_tracks for c in t.clips] or [0]
        ):
            errors.append("La duración de secuencia es menor que el último clip.")
        for marker in self.markers:
            frame = int(marker.get("frame", -1))
            if frame < 0 or (self.duration_frames and frame > self.duration_frames):
                errors.append(f"Marcador fuera de la secuencia: {marker.get('name', 'Marcador')}.")
        # Mensajes estables y únicos: varios clips pueden compartir la misma
        # causa de advertencia y no deben inundar el diagnóstico.
        return list(dict.fromkeys(errors))


def _append_file_definition(parent, source: Path, fid: str, info: dict) -> None:
    f = SubElement(parent, "file", id=fid)
    SubElement(f, "name").text = source.name
    SubElement(f, "pathurl").text = _file_uri(source)
    _rate(f, int(info["fps_num"]), int(info["fps_den"]))
    source_fps = float(info["fps_num"]) / float(info["fps_den"])
    SubElement(f, "duration").text = str(max(1, round(float(info["duration"]) * source_fps)))
    media = SubElement(f, "media")
    if info.get("has_video", True):
        video = SubElement(media, "video")
        sample = SubElement(video, "samplecharacteristics")
        _rate(sample, int(info["fps_num"]), int(info["fps_den"]))
        SubElement(sample, "width").text = str(info["width"])
        SubElement(sample, "height").text = str(info["height"])
    if info.get("has_audio"):
        audio = SubElement(media, "audio")
        SubElement(audio, "channelcount").text = str(info.get("audio_channels", 2))


def _format_timeline_issues(issues: list[str]) -> str:
    """Agrupa errores repetidos por causa y conserva los detalles útiles."""
    duration_clips: list[str] = []
    other: list[str] = []
    for issue in issues:
        prefix = "Duración timeline/source distinta en "
        if issue.startswith(prefix):
            detail = issue[len(prefix):].split(" (", 1)[0].rstrip(".")
            if detail and detail not in duration_clips:
                duration_clips.append(detail)
        elif issue not in other:
            other.append(issue)
    if duration_clips:
        other.insert(0, "Duración timeline/source fuera de tolerancia en: " + ", ".join(duration_clips))
    return "; ".join(other)


def build_timeline_model(segments: list[dict], probe: Callable[[Path], dict],
                         markers: list[dict] | None = None,
                         name: str = "Brownie Studio") -> TimelineModel:
    if not segments:
        raise ValueError("No hay segmentos para construir el XML.")
    prepared = []
    for index, seg in enumerate(segments, 1):
        source = Path(seg["source"]).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"No existe la fuente del segmento: {source}")
        start, end = float(seg["start"]), float(seg["end"])
        if start < 0 or end <= start:
            raise ValueError(f"Segmento con duración/rango inválido: {source} ({start}, {end})")
        info = probe(source)
        required = ("fps_num", "fps_den", "width", "height", "duration")
        missing = [k for k in required if k not in info]
        if missing:
            raise ValueError(f"Probe incompleto para {source}: {', '.join(missing)}")
        if int(info["fps_num"]) <= 0 or int(info["fps_den"]) <= 0:
            raise ValueError(f"FPS inválido en {source}")
        if not info.get("has_video", True):
            raise ValueError(f"La fuente no contiene video: {source}")
        if info.get("duration") and end > float(info["duration"]) + 0.05:
            raise ValueError(f"El segmento excede la duración de {source}: {end:.3f}s")
        prepared.append((seg, source, info, index))

    base = prepared[0][2]
    fps_num, fps_den = int(base["fps_num"]), int(base["fps_den"])
    fps = fps_num / fps_den
    model = TimelineModel(name, fps_num, fps_den, int(base["width"]), int(base["height"]))
    vtrack, atrack = TimelineTrack("V1", "video"), TimelineTrack("A1", "audio")
    cursor = 0
    for seg, source, info, index in prepared:
        duration = max(1, round((float(seg["end"]) - float(seg["start"])) * fps))
        src_fps = float(info["fps_num"]) / float(info["fps_den"])
        src_in = max(0, round(float(seg["start"]) * src_fps))
        src_out = max(src_in + 1, round(float(seg["end"]) * src_fps))
        # El límite real del medio también está cuantizado a frames. Permitir
        # un borde de redondeo, pero nunca serializar un out fuera del archivo.
        media_frames = max(1, round(float(info["duration"]) * src_fps))
        src_in = min(src_in, media_frames - 1)
        src_out = min(max(src_in + 1, src_out), media_frames)
        # No forzamos igualdad de recuentos: los frames de origen y secuencia
        # pertenecen a timebases diferentes; la validación compara segundos.
        trange = FrameRange(cursor, cursor + duration)
        srange = FrameRange(src_in, src_out)
        motion = list(seg.get("motion", []) or [])
        transitions = list(seg.get("transitions", []) or [])
        vtrack.clips.append(TimelineClip(source, srange, trange, info, "video", source.name,
                                         motion=motion, transitions=transitions))
        if info.get("has_audio"):
            atrack.clips.append(TimelineClip(source, srange, trange, info, "audio", source.name))
        cursor += duration
    model.video_tracks.append(vtrack)
    if atrack.clips:
        model.audio_tracks.append(atrack)
    model.duration_frames = cursor
    model.markers = [
        {"name": str(m.get("name", "Marcador")), "comment": str(m.get("comment", "")),
         "frame": max(0, round(float(m.get("time", 0.0)) * fps))}
        for m in (markers or [])
    ]
    issues = model.validate()
    if issues:
        raise ValueError("Timeline inválida: " + _format_timeline_issues(issues))
    return model


def _append_motion_filter(parent, keyframes: list[dict]) -> None:
    if not keyframes:
        return
    filt = SubElement(parent, "filter")
    effect = SubElement(filt, "effect")
    for tag, value in (("name", "Basic Motion"), ("effectid", "basic"),
                       ("effectcategory", "motion"), ("effecttype", "motion"),
                       ("mediatype", "video")):
        SubElement(effect, tag).text = value
    first = keyframes[0]
    scale = SubElement(effect, "parameter")
    SubElement(scale, "parameterid").text = "scale"
    SubElement(scale, "name").text = "Scale"
    SubElement(scale, "valuemin").text = "0"
    SubElement(scale, "valuemax").text = "1000"
    SubElement(scale, "value").text = str(float(first.get("scale", 1.0)) * 100.0)
    center = SubElement(effect, "parameter")
    SubElement(center, "parameterid").text = "center"
    SubElement(center, "name").text = "Center"
    value = SubElement(center, "value")
    shift = first.get("shift", (0.0, 0.0))
    SubElement(value, "horiz").text = str(float(shift[0]))
    SubElement(value, "vert").text = str(float(shift[1]))
    for keyframe in keyframes:
        when = int(keyframe["when"])
        kf_scale = SubElement(scale, "keyframe")
        SubElement(kf_scale, "when").text = str(when)
        SubElement(kf_scale, "value").text = str(float(keyframe.get("scale", 1.0)) * 100.0)
        kf_center = SubElement(center, "keyframe")
        SubElement(kf_center, "when").text = str(when)
        center_value = SubElement(kf_center, "value")
        kshift = keyframe.get("shift", (0.0, 0.0))
        SubElement(center_value, "horiz").text = str(float(kshift[0]))
        SubElement(center_value, "vert").text = str(float(kshift[1]))


def _serialize_model(model: TimelineModel, out_xml: Path) -> bytes:
    root = Element("xmeml", version="4")
    seq = SubElement(root, "sequence")
    SubElement(seq, "name").text = model.name
    SubElement(seq, "duration").text = str(model.duration_frames)
    _rate(seq, model.fps_num, model.fps_den)
    media = SubElement(seq, "media")
    video = SubElement(media, "video")
    fmt = SubElement(video, "format")
    sample = SubElement(fmt, "samplecharacteristics")
    _rate(sample, model.fps_num, model.fps_den)
    SubElement(sample, "width").text = str(model.width)
    SubElement(sample, "height").text = str(model.height)
    SubElement(sample, "pixelaspectratio").text = "square"
    file_ids: dict[str, str] = {}
    defined: set[str] = set()
    for track_model in model.video_tracks:
        track = SubElement(video, "track")
        SubElement(track, "enabled").text = "TRUE"
        SubElement(track, "locked").text = "FALSE"
        for idx, clip_model in enumerate(track_model.clips, 1):
            clip = SubElement(track, "clipitem", id=f"video-{idx}")
            SubElement(clip, "name").text = clip_model.name
            SubElement(clip, "enabled").text = "TRUE"
            SubElement(clip, "duration").text = str(clip_model.timeline_range.duration)
            _rate(clip, model.fps_num, model.fps_den)
            for tag, val in (("start", clip_model.timeline_range.start),
                             ("end", clip_model.timeline_range.end),
                             ("in", clip_model.source_range.start),
                             ("out", clip_model.source_range.end)):
                SubElement(clip, tag).text = str(val)
            key = str(clip_model.source).casefold()
            fid = file_ids.setdefault(key, f"file-{len(file_ids)+1}")
            if key not in defined:
                _append_file_definition(clip, clip_model.source, fid, clip_model.source_info)
                defined.add(key)
            else:
                SubElement(clip, "file", id=fid)
            _append_motion_filter(clip, clip_model.motion)
            for trans_idx, transition in enumerate(clip_model.transitions):
                length = int(transition.get("duration", 0))
                align = str(transition.get("alignment", "start-black"))
                if align == "end-black":
                    t0, t1 = clip_model.timeline_range.end - length, clip_model.timeline_range.end
                else:
                    t0, t1 = clip_model.timeline_range.start, clip_model.timeline_range.start + length
                tr = SubElement(track, "transitionitem", id=f"transition-{idx}-{trans_idx}")
                SubElement(tr, "start").text = str(t0)
                SubElement(tr, "end").text = str(t1)
                SubElement(tr, "alignment").text = align
                _rate(tr, model.fps_num, model.fps_den)
                effect = SubElement(tr, "effect")
                for tag, value in (("name", str(transition.get("name", "Cross Dissolve"))),
                                   ("effectid", str(transition.get("effectid", "Cross Dissolve"))),
                                   ("effectcategory", "Dissolve"), ("effecttype", "transition"),
                                   ("mediatype", "video")):
                    SubElement(effect, tag).text = value
    if model.audio_tracks:
        audio = SubElement(media, "audio")
        for track_model in model.audio_tracks:
            track = SubElement(audio, "track")
            SubElement(track, "enabled").text = "TRUE"
            SubElement(track, "locked").text = "FALSE"
            for idx, clip_model in enumerate(track_model.clips, 1):
                clip = SubElement(track, "clipitem", id=f"audio-{idx}")
                SubElement(clip, "name").text = clip_model.name
                SubElement(clip, "enabled").text = "TRUE"
                SubElement(clip, "duration").text = str(clip_model.timeline_range.duration)
                _rate(clip, model.fps_num, model.fps_den)
                for tag, val in (("start", clip_model.timeline_range.start),
                                 ("end", clip_model.timeline_range.end),
                                 ("in", clip_model.source_range.start),
                                 ("out", clip_model.source_range.end)):
                    SubElement(clip, tag).text = str(val)
                key = str(clip_model.source).casefold()
                fid = file_ids[key]
                if key not in defined:
                    _append_file_definition(clip, clip_model.source, fid, clip_model.source_info)
                    defined.add(key)
                else:
                    SubElement(clip, "file", id=fid)
                st = SubElement(clip, "sourcetrack")
                SubElement(st, "mediatype").text = "audio"
                SubElement(st, "trackindex").text = "1"
    for marker in model.markers:
        mk = SubElement(seq, "marker")
        SubElement(mk, "name").text = marker["name"]
        SubElement(mk, "comment").text = marker["comment"]
        SubElement(mk, "in").text = str(marker["frame"])
        SubElement(mk, "out").text = str(marker["frame"])
    return minidom.parseString(tostring(root, encoding="utf-8")).toprettyxml(
        indent="  ", encoding="utf-8")


def build_summary_xml(segments: list[dict], out_xml: Path, probe,
                      markers: list[dict] | None = None) -> str:
    """Compatibilidad API: construye modelo validado y exporta XMEML atómicamente."""
    out_xml = Path(out_xml).expanduser().resolve()
    model = build_timeline_model(segments, probe, markers, out_xml.stem)
    return atomic_write(out_xml, _serialize_model(model, out_xml), backup=True)
