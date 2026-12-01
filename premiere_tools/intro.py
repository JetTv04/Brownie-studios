"""Detección del final del saludo inicial para gaming."""
from __future__ import annotations
import json, re


def detect_intro_end(words_data: dict | None, llm_chat, cfg: dict, logger=None) -> tuple[float, str]:
    icfg = cfg.get("intro", {})
    if not icfg.get("activo", True) or not words_data:
        return 0.0, "intro desactivada o sin transcripción"
    words = words_data.get("words", [])
    max_scan = float(icfg.get("max_analisis_seg", 50.0))
    sample = [w for w in words if float(w.get("s", 0)) <= max_scan]
    if not sample:
        return 0.0, "sin palabras iniciales"
    transcript = " ".join(str(w.get("t", "")) for w in sample)
    prompt = (
        "Analiza la transcripción inicial de un gameplay. Identifica el instante en segundos "
        "en que termina el saludo/presentación y comienza el contenido real. No inventes una intro: "
        "si no hay saludo claro devuelve 0. Evita cortar frases; usa el final de la última palabra "
        "de la presentación. Responde SOLO JSON: {\"intro_end\": 0.0, \"reason\": \"...\"}."
    )
    response = llm_chat(prompt, json.dumps({"transcripcion": transcript, "limite_seg": max_scan}, ensure_ascii=False),
                        timeout=float(icfg.get("timeout_seg", 20.0)))
    if response:
        try:
            match = re.search(r"\{[\s\S]*\}", response)
            data = json.loads(match.group(0)) if match else {}
            end = float(data.get("intro_end", 0.0))
            if 0.0 <= end <= max_scan:
                nearest = min(sample, key=lambda w: abs(float(w.get("e", 0)) - end))
                return float(nearest.get("e", end)), str(data.get("reason", "detección LLM"))
        except (ValueError, TypeError, json.JSONDecodeError):
            pass

    # Fallback híbrido y conservador: saludo explícito + cierre de frase Whisper.
    # Si no encuentra un cierre inequívoco, devuelve 0 y conserva el inicio entero.
    phrases = [str(x).lower().strip() for x in icfg.get("frases_saludo", ["hola", "buenas", "bienvenidos"])]
    tokens = [str(w.get("t", "")).lower().strip(" ,.!¿?¡") for w in sample]
    max_greeting_start = float(icfg.get("max_inicio_saludo_seg", 20.0))
    hits = []
    for phrase in phrases:
        parts = phrase.split()
        for i in range(max(0, len(tokens) - len(parts) + 1)):
            if float(sample[i].get("s", 0)) > max_greeting_start:
                continue
            if tokens[i:i+len(parts)] == parts:
                hits.append(i + len(parts) - 1)
    if hits:
        last = max(hits)
        for w in sample[last:]:
            end = float(w.get("e", 0))
            if end - float(sample[last].get("s", 0)) > 18.0:
                break
            if re.search(r"[.!?…]$", str(w.get("t", "")).strip()):
                end = min(max_scan, end + float(icfg.get("margen_fin_seg", 1.0)))
                if logger: logger.info(f"[INTRO] Saludo detectado por Whisper; fin aproximado {end:.2f}s.")
                return end, "fallback Whisper: saludo explícito y fin de frase"
    if logger:
        logger.info("[INTRO] No hay cierre de saludo fiable; se conserva el inicio completo.")
    return 0.0, "fallback seguro: intro completa conservada"
