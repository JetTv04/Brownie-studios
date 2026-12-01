# Brownie Studio v2 — actualización de rutas e instalador

Esta versión corrige el panel incompleto, hace que el motor use la carpeta de proyectos elegida y reemplaza el instalador que solo creaba accesos directos por uno que prepara un entorno Python 3.12 y compila un ejecutable real con PyInstaller.

## Cambios incluidos

- `brownie_panel.py`: panel reconstruido y funcional. Permite elegir y cambiar la carpeta de proyectos, abrirla, seleccionar un video y ejecutar una orden.
- `ordenar.py`: usa `BROWNIE_OUTPUT_DIR` o `user_paths.json` antes de recurrir a `rutas.base_dir` de `config.json`. Los trabajos, subcarpetas `work`/`short`, caché, estado y logs quedan bajo la carpeta seleccionada.
- Rutas persistentes: `user_paths.json` guarda `projects_dir`, `install_dir`, el Python del entorno y la ruta de FFmpeg.
- Whisper: usa el intérprete del entorno virtual de Brownie, evitando que `py -3.12` encuentre por error otro Python sin `faster-whisper`.
- Rutas con espacios: el motor ahora reconoce videos indicados entre comillas.
- `BrownieInstaller.bat`: detecta/instala Python 3.12, crea `.venv`, instala dependencias, comprueba FFmpeg/FFprobe, configura la carpeta de proyectos y `HF_TOKEN`, compila `Brownie Studio.exe` y crea únicamente el acceso directo de la aplicación.
- `requirements-hf.txt`: dependencia opcional de diarización `pyannote.audio`, separada porque descarga PyTorch y ocupa bastante espacio.

## Instalación en Windows

1. Extrae todo el ZIP en una carpeta local (por ejemplo, `Descargas\Brownie-studios-v2`).
2. Ejecuta `BrownieInstaller.bat` desde esa carpeta. No muevas el `.bat` fuera de la carpeta del proyecto.
3. Elige la carpeta donde se guardarán los proyectos. Puedes cambiarla posteriormente desde el panel.
4. Si vas a usar diarización, pega tu token de Hugging Face cuando el instalador lo solicite y acepta el acceso a los dos repositorios de pyannote que abre el instalador.
5. Espera a que termine PyInstaller. El ejecutable se crea en `%LOCALAPPDATA%\BrownieStudio\Brownie Studio.exe`.
6. Se crea en el Escritorio únicamente el acceso directo `Brownie Studio`; no se crea un acceso directo a la carpeta de proyectos.

La carpeta de salida predeterminada es `Documentos\Brownie Studio Proyectos`; no se guardan los proyectos generados dentro de AppData. AppData se usa únicamente para instalar el programa y sus dependencias.

## Diarización opcional

La aplicación puede funcionar sin pyannote. Para habilitar la dependencia de diarización después de instalar:

```bat
"%LOCALAPPDATA%\BrownieStudio\.venv\Scripts\python.exe" -m pip install -r "%LOCALAPPDATA%\BrownieStudio\requirements-hf.txt"
```

El token queda en `.env` dentro de la carpeta de instalación y como variable de entorno del usuario. No publiques ni compartas ese archivo.

## Dependencias externas

- Python 3.12 x64.
- FFmpeg y FFprobe (el instalador intenta instalarlos con winget).
- `auto-editor` se instala en el entorno virtual mediante `requirements.txt`.
- Para diarización: cuenta/token de Hugging Face, permisos aceptados en los modelos pyannote y `pyannote.audio`.

## Compilación manual

Desde la carpeta del proyecto, en Windows:

```bat
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller
.venv\Scripts\python.exe -m py_compile brownie_panel.py ordenar.py whisper_worker.py
.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm --onefile --windowed --name "Brownie Studio" --icon assets\icon.ico --add-data "ordenar.py;." --add-data "whisper_worker.py;." --add-data "config.json;." --add-data "premiere_tools;premiere_tools" --add-data "assets;assets" --collect-all customtkinter --collect-all tkinterdnd2 --hidden-import=tkinterdnd2 brownie_panel.py
```

## Validaciones realizadas en este paquete

Se comprueba la sintaxis de los archivos Python y se ejecuta la suite de pruebas incluida cuando las dependencias de test están disponibles. La compilación del `.exe` debe ejecutarse en Windows; no se puede generar un binario Windows desde este entorno Linux.
