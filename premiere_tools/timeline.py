"""Generación y validación de secuencias XMEML para Premiere Pro."""
from __future__ import annotations

from pathlib import Path
from urllib.parse import quote
from xml.etree.ElementTree import Element, SubElement, tostring
from xml.dom import minidom


def _rate(parent, fps_num: int, fps_den: int) -> None:
    fps_num, fps_den = int(fps_num), max(1, int(fps_den))
    r = SubElement(parent, "rate")
    # XMEML representa NTSC mediante timebase entero + ntsc=TRUE.
    nominal = int(round(fps_num / fps_den))
    SubElement(r, "timebase").text = str(max(1, nominal))
    SubElement(r, "ntsc").text = "TRUE" if fps_den in (1001, 100) else "FALSE"


def _file_uri(path: Path) -> str:
    """URI file:// absoluta; Path.as_uri escapa espacios, #, acentos, etc."""
    return path.resolve().as_uri()


def _append_file_definition(parent, source: Path, fid: str, info: dict,
                            fps_num: int, fps_den: int) -> None:
    f = SubElement(parent, "file", id=fid)
    SubElement(f, "name").text = source.name
    SubElement(f, "pathurl").text = _file_uri(source)
    _rate(f, int(info["fps_num"]), int(info["fps_den"]))
    source_fps = float(info["fps_num"]) / max(1, float(info["fps_den"]))
    SubElement(f, "duration").text = str(max(1, round(float(info["duration"]) * source_fps)))
    media = SubElement(f, "media")
    if info.get("has_video", True):
        video = SubElement(media, "video")
        sample = SubElement(video, "samplecharacteristics")
        SubElement(sample, "width").text = str(info["width"])
        SubElement(sample, "height").text = str(info["height"])
    if info.get("has_audio"):
        audio = SubElement(media, "audio")
        SubElement(audio, "channelcount").text = str(info.get("audio_channels", 2))


def build_summary_xml(segments: list[dict], out_xml: Path, probe,
                      markers: list[dict] | None = None) -> str:
    """Crea una secuencia XMEML con clips consecutivos V1/A1.

    Cada clip referencia un único file id por archivo fuente. La definición completa
    se inserta una vez; las apariciones siguientes solo referencian ese id.
    """
    if not segments:
        raise ValueError("No hay segmentos para construir el XML.")
    infos: list[tuple[dict, Path, dict]] = []
    for seg in segments:
        source = Path(seg["source"]).expanduser().resolve()
        if not source.is_file():
            raise FileNotFoundError(f"No existe la fuente del segmento: {source}")
        start, end = float(seg["start"]), float(seg["end"])
        if start < 0 or end <= start:
            raise ValueError(f"Segmento con duración/rango inválido: {source} ({start}, {end})")
        info = probe(source)
        if not info.get("has_video", True):
            raise ValueError(f"La fuente no contiene video: {source}")
        if info.get("duration") and end > float(info["duration"]) + 0.05:
            raise ValueError(f"El segmento excede la duración de {source}: {end:.3f}s")
        infos.append((seg, source, info))

    base_info = infos[0][2]
    fps_num, fps_den = int(base_info["fps_num"]), int(base_info["fps_den"])
    fps = fps_num / max(1, fps_den)
    lengths = [max(1, round((float(s["end"]) - float(s["start"])) * fps)) for s, _, _ in infos]
    total_frames = sum(lengths)

    xmeml = Element("xmeml", version="4")
    seq = SubElement(xmeml, "sequence")
    SubElement(seq, "name").text = out_xml.stem
    SubElement(seq, "duration").text = str(total_frames)
    _rate(seq, fps_num, fps_den)
    media = SubElement(seq, "media")
    video = SubElement(media, "video")
    fmt = SubElement(video, "format")
    sample = SubElement(fmt, "samplecharacteristics")
    _rate(sample, fps_num, fps_den)
    SubElement(sample, "width").text = str(base_info["width"])
    SubElement(sample, "height").text = str(base_info["height"])
    SubElement(sample, "pixelaspectratio").text = "square"
    vtrack = SubElement(video, "track")
    audio = SubElement(media, "audio")
    atrack = SubElement(audio, "track")
    SubElement(atrack, "enabled").text = "TRUE"
    SubElement(atrack, "locked").text = "FALSE"

    file_ids: dict[str, str] = {}
    defined: set[str] = set()
    cursor = 0
    for index, ((seg, source, info), length) in enumerate(zip(infos, lengths), 1):
        key = str(source).casefold()
        fid = file_ids.setdefault(key, f"file-{len(file_ids) + 1}")
        src_fps = float(info["fps_num"]) / max(1, float(info["fps_den"]))
        src_in = max(0, round(float(seg["start"]) * src_fps))
        src_out = max(src_in + 1, round(float(seg["end"]) * src_fps))
        for track, media_type in ((vtrack, "video"), (atrack, "audio")):
            if media_type == "audio" and not info.get("has_audio"):
                continue
            clip = SubElement(track, "clipitem", id=f"{media_type}-{index}")
            SubElement(clip, "name").text = source.name
            SubElement(clip, "enabled").text = "TRUE"
            SubElement(clip, "duration").text = str(length)
            _rate(clip, fps_num, fps_den)
            for tag, value in (("start", cursor), ("end", cursor + length),
                               ("in", src_in), ("out", src_out)):
                SubElement(clip, tag).text = str(value)
            if key not in defined:
                _append_file_definition(clip, source, fid, info, fps_num, fps_den)
                defined.add(key)
            else:
                SubElement(clip, "file", id=fid)
            if media_type == "audio":
                st = SubElement(clip, "sourcetrack")
                SubElement(st, "mediatype").text = "audio"
                SubElement(st, "trackindex").text = "1"
        cursor += length

    for marker in markers or []:
        frame = max(0, round(float(marker.get("time", 0.0)) * fps))
        mk = SubElement(seq, "marker")
        SubElement(mk, "name").text = str(marker.get("name", "Marcador"))
        SubElement(mk, "comment").text = str(marker.get("comment", ""))
        SubElement(mk, "in").text = str(frame)
        SubElement(mk, "out").text = str(frame)

    out_xml = Path(out_xml).expanduser().resolve()
    out_xml.parent.mkdir(parents=True, exist_ok=True)
    pretty = minidom.parseString(tostring(xmeml, encoding="utf-8")).toprettyxml(
        indent="  ", encoding="utf-8")
    out_xml.write_bytes(pretty)
    return str(out_xml)
