"""Genera una secuencia XMEML autónoma con generadores de texto nativos."""
from __future__ import annotations
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring
from xml.dom import minidom
from .timeline import _rate, atomic_write


def build_motion_graphics_xml(items: list[dict], out_xml: Path, fps_num: int = 30,
                              fps_den: int = 1, width: int = 1920, height: int = 1080) -> str:
    if not items:
        raise ValueError("Añade al menos una pieza gráfica.")
    fps_num, fps_den = int(fps_num), int(fps_den)
    if fps_num <= 0 or fps_den <= 0 or width <= 0 or height <= 0:
        raise ValueError("FPS y resolución deben ser positivos.")
    fps = fps_num / fps_den
    normalized = []
    for i, item in enumerate(items, 1):
        start = float(item.get("start", 0))
        duration = float(item.get("duration", 3.0))
        if start < 0 or duration <= 0:
            raise ValueError(f"Inicio/duración inválidos en la pieza gráfica #{i}")
        normalized.append((item, round(start * fps), round((start + duration) * fps), i))
    total = max(x[2] for x in normalized)
    root = Element("xmeml", version="4")
    seq = SubElement(root, "sequence")
    SubElement(seq, "name").text = out_xml.stem
    SubElement(seq, "duration").text = str(total)
    _rate(seq, fps_num, fps_den)
    media = SubElement(seq, "media")
    video = SubElement(media, "video")
    fmt = SubElement(video, "format")
    sample = SubElement(fmt, "samplecharacteristics")
    _rate(sample, fps_num, fps_den)
    SubElement(sample, "width").text = str(width)
    SubElement(sample, "height").text = str(height)
    SubElement(sample, "pixelaspectratio").text = "square"
    track = SubElement(video, "track")
    SubElement(track, "enabled").text = "TRUE"
    SubElement(track, "locked").text = "FALSE"
    for item, start, end, idx in normalized:
        clip = SubElement(track, "generatoritem", id=f"graphic-{idx}")
        SubElement(clip, "name").text = str(item.get("name", item.get("text", f"Gráfico {idx}")))
        SubElement(clip, "duration").text = str(end - start)
        _rate(clip, fps_num, fps_den)
        for tag, value in (("start", start), ("end", end), ("in", 0), ("out", end-start)):
            SubElement(clip, tag).text = str(value)
        effect = SubElement(clip, "effect")
        for tag, value in (("name", "Text"), ("effectid", "Text"), ("effectcategory", "Text"),
                           ("effecttype", "generator"), ("mediatype", "video")):
            SubElement(effect, tag).text = value
        params = [
            ("str", "Text", str(item.get("text", ""))),
            ("font", "Font", str(item.get("font", "Arial"))),
            ("size", "Size", str(item.get("size", 48))),
            ("alignment", "Alignment", str(item.get("alignment", "center"))),
        ]
        for pid, name, value in params:
            p = SubElement(effect, "parameter")
            SubElement(p, "parameterid").text = pid
            SubElement(p, "name").text = name
            SubElement(p, "value").text = value
        # Keyframes básicos de opacidad, editables como parámetros en Premiere.
        opacity = SubElement(effect, "parameter")
        SubElement(opacity, "parameterid").text = "opacity"
        SubElement(opacity, "name").text = "Opacity"
        SubElement(opacity, "value").text = "100"
        last_frame = max(0, end - start - 1)
        keyframes = {}
        for when, value in ((0, 0), (min(8, last_frame), 100),
                            (max(0, last_frame-8), 100), (last_frame, 0)):
            keyframes[int(when)] = int(value)
        for when, value in sorted(keyframes.items()):
            kf = SubElement(opacity, "keyframe")
            SubElement(kf, "when").text = str(when)
            SubElement(kf, "value").text = str(value)
    out_xml = Path(out_xml).resolve()
    out_xml.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(out_xml, minidom.parseString(tostring(root, encoding="utf-8")).toprettyxml(indent="  ", encoding="utf-8"), backup=True)
    return str(out_xml)
