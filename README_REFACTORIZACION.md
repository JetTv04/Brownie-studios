# Brownie Studio — refactorización de interfaz y ejecución

## Cambios

- La pestaña **Edición** reemplaza el campo de órdenes por selectores, casillas y campos numéricos: modo, perfil, relación de aspecto, FPS, duración, cantidad de clips, cortes, silencios, destacados, tracking, fades y entregables.
- **Subtítulos y motor** reúne el interruptor maestro de subtítulos, estilo, resaltado, palabras por bloque, idioma, dispositivo Whisper y modelo.
- **Iteración** permite elegir el short de la última sesión y cambiar su duración, estilo y seguimiento con controles visuales.
- El panel guarda cada solicitud como un JSON temporal y ejecuta `ordenar.py --task-json ...`; esta ruta no llama a `parse_by_heuristics`, `interpret_order_with_llm` ni a `parse_iteration`.
- Se conserva la ruta CLI antigua por compatibilidad con automatizaciones externas, pero la interfaz nueva no la utiliza.
- Whisper se ejecuta con `-u` y `PYTHONUNBUFFERED=1`, reporta etapas y segmentos procesados, y admite Auto/CUDA/CPU. Auto intenta CUDA/float16, CUDA/int8_float16 y CPU/int8.
- El render de fades utiliza `-filter_complex` directamente, evitando `-filter_complex_script`.
- El motor registra procesos hijos y los limpia al salir; el panel puede detener el árbol completo de procesos en Windows.

## Entregables y límites funcionales

- Los shorts son archivos MP4 por definición; por eso el panel exige **Generar video MP4** en el modo Shorts.
- El selector FPS (Original/30/60) se aplica a los renders MP4 de shorts y fades. Los XML para Premiere conservan el timebase de su secuencia fuente.
- Horizontal 16:9 aplica escala y padding a 1920×1080; Vertical aplica el preset 1080×1920; Formato original no fuerza relación de aspecto.
- Si se desactiva la exportación XML o SRT, el motor omite esos entregables.

## Pruebas

Desde la carpeta del proyecto:

```bash
python -m py_compile brownie_panel.py ordenar.py whisper_worker.py
PYTHONPATH=. pytest -q
python ordenar.py --validar-config
```

La suite incluida y las pruebas de tarea estructurada pasan en el entorno de desarrollo. La interfaz gráfica requiere instalar las dependencias de `requirements.txt`; la prueba de render real requiere FFmpeg, FFprobe y los modelos Whisper configurados en el equipo destino. La compilación de PyInstaller debe realizarse en Windows.
