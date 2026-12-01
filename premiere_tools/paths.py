"""Resolución compartida de la carpeta de proyectos de Brownie Studio."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Mapping


def resolve_projects_dir(
    default_dir: str | Path,
    user_paths_file: str | Path,
    environ: Mapping[str, str] | None = None,
) -> Path:
    """Prioridad: BROWNIE_OUTPUT_DIR > user_paths.json > ruta predeterminada."""
    env = os.environ if environ is None else environ
    configured = str(env.get("BROWNIE_OUTPUT_DIR", "") or "").strip()
    if not configured:
        try:
            data = json.loads(Path(user_paths_file).read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                configured = str(data.get("projects_dir") or data.get("output_dir") or "").strip()
        except (OSError, ValueError, TypeError):
            configured = ""
    selected = Path(configured).expanduser() if configured else Path(default_dir).expanduser()
    return selected.resolve()
