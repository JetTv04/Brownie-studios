@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Instalador de Brownie Studio v2
color 0B
chcp 65001 >nul

set "REPO_ZIP_URL=https://github.com/JetTv04/Brownie-studios/archive/refs/heads/main.zip"
set "INSTALL_DIR=%LOCALAPPDATA%\BrownieStudio"
set "DEFAULT_PROJECTS_DIR=%USERPROFILE%\Documents\Brownie Studio Proyectos"
set "TMP_DIR=%TEMP%\BrownieStudio_Setup"
set "SOURCE_DIR=%~dp0"

echo ================================================================
echo             BROWNIE STUDIO - INSTALADOR V2
echo ================================================================
echo Instalacion: "%INSTALL_DIR%"
echo.

if not exist "%TMP_DIR%" mkdir "%TMP_DIR%" >nul 2>&1
if not exist "%INSTALL_DIR%" mkdir "%INSTALL_DIR%" >nul 2>&1

rem ----------------------------------------------------------------
rem 1. Detectar Python 3.12 o instalarlo
rem ----------------------------------------------------------------
echo [1/7] Comprobando Python 3.12...
py -3.12 --version >nul 2>&1
if errorlevel 1 (
    where winget >nul 2>&1
    if not errorlevel 1 (
        echo Instalando Python 3.12 mediante winget...
        winget install --id Python.Python.3.12 -e --silent --accept-source-agreements --accept-package-agreements
    )
)
py -3.12 --version >nul 2>&1
if errorlevel 1 (
    echo Descargando Python 3.12.10 desde python.org...
    set "PY_INSTALLER=%TMP_DIR%\python-3.12.10-amd64.exe"
    powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -UseBasicParsing 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile '%TMP_DIR%\python-3.12.10-amd64.exe' } catch { exit 1 }"
    if not exist "%TMP_DIR%\python-3.12.10-amd64.exe" (
        echo [ERROR] No se pudo descargar Python 3.12.
        pause
        exit /b 1
    )
    "%TMP_DIR%\python-3.12.10-amd64.exe" /passive InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_pip=1
)
py -3.12 --version
if errorlevel 1 (
    echo [ERROR] Python 3.12 sigue sin estar disponible.
    pause
    exit /b 1
)
echo.

rem ----------------------------------------------------------------
rem 2. Copiar el proyecto local o descargar el repositorio
rem ----------------------------------------------------------------
echo [2/7] Preparando archivos del proyecto...
if exist "%SOURCE_DIR%ordenar.py" if exist "%SOURCE_DIR%premiere_tools\config.py" (
    echo Usando los archivos del paquete local actualizado...
    robocopy "%SOURCE_DIR%" "%INSTALL_DIR%" /E /R:2 /W:1 /XD .git __pycache__ .venv build dist /XF BrownieInstaller.bat >nul
    if errorlevel 8 (
        echo [ERROR] No se pudieron copiar los archivos del proyecto.
        pause
        exit /b 1
    )
) else (
    echo No hay proyecto local junto al instalador. Descargando GitHub...
    set "ZIP_PATH=%TMP_DIR%\Brownie-studios.zip"
    set "EXTRACT_DIR=%TMP_DIR%\repo"
    if exist "%ZIP_PATH%" del "%ZIP_PATH%"
    if exist "%EXTRACT_DIR%" rmdir /s /q "%EXTRACT_DIR%"
    powershell -NoProfile -ExecutionPolicy Bypass -Command "try { Invoke-WebRequest -UseBasicParsing '%REPO_ZIP_URL%' -OutFile '%TMP_DIR%\Brownie-studios.zip' } catch { exit 1 }"
    if not exist "%TMP_DIR%\Brownie-studios.zip" (
        echo [ERROR] No se pudo descargar el repositorio.
        pause
        exit /b 1
    )
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%TMP_DIR%\Brownie-studios.zip' -DestinationPath '%TMP_DIR%\repo' -Force"
    for /d %%D in ("%TMP_DIR%\repo\*") do (
        robocopy "%%D" "%INSTALL_DIR%" /E /R:2 /W:1 /XD .git __pycache__ .venv build dist >nul
        if errorlevel 8 (
            echo [ERROR] Fallo al copiar el repositorio.
            pause
            exit /b 1
        )
        goto :repo_copied
    )
    :repo_copied
)
if not exist "%INSTALL_DIR%\brownie_panel.py" (
    echo [ERROR] No se encontro brownie_panel.py.
    pause
    exit /b 1
)
if not exist "%INSTALL_DIR%\ordenar.py" (
    echo [ERROR] No se encontro ordenar.py.
    pause
    exit /b 1
)
if not exist "%INSTALL_DIR%\premiere_tools\config.py" (
    echo [ERROR] Faltan los modulos premiere_tools.
    pause
    exit /b 1
)
echo.

rem ----------------------------------------------------------------
rem 3. Elegir carpeta de proyectos
rem ----------------------------------------------------------------
echo [3/7] Selecciona la carpeta donde se guardaran tus proyectos...
set "PICKER_PS=%TMP_DIR%\pick_projects.ps1"
set "PROJECTS_FILE=%TMP_DIR%\projects_dir.txt"
(
echo Add-Type -AssemblyName System.Windows.Forms
echo $dlg = New-Object System.Windows.Forms.FolderBrowserDialog
echo $dlg.Description = 'Elige la carpeta para proyectos generados por Brownie Studio'
echo $dlg.ShowNewFolderButton = $true
echo $default = '%DEFAULT_PROJECTS_DIR%'
echo if ^(Test-Path $default^) { $dlg.SelectedPath = $default } else { $dlg.SelectedPath = [Environment]::GetFolderPath^('MyDocuments'^) }
echo if ^($dlg.ShowDialog^(^) -eq [System.Windows.Forms.DialogResult]::OK^) { $enc = New-Object System.Text.UTF8Encoding^($false^); [IO.File]::WriteAllText^('%PROJECTS_FILE%', $dlg.SelectedPath, $enc^) } else { exit 2 }
) > "%PICKER_PS%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%PICKER_PS%"
if errorlevel 1 (
    echo [ERROR] Debes seleccionar una carpeta para continuar.
    pause
    exit /b 1
)
set "PROJECTS_DIR="
set /p PROJECTS_DIR=<"%PROJECTS_FILE%"
if not defined PROJECTS_DIR (
    echo [ERROR] La carpeta seleccionada esta vacia.
    pause
    exit /b 1
)
if not exist "%PROJECTS_DIR%" mkdir "%PROJECTS_DIR%"
if not exist "%PROJECTS_DIR%" (
    echo [ERROR] No se pudo crear la carpeta de proyectos.
    pause
    exit /b 1
)
echo Carpeta de proyectos: "%PROJECTS_DIR%"
echo.

rem ----------------------------------------------------------------
rem 4. Crear entorno virtual e instalar dependencias
rem ----------------------------------------------------------------
echo [4/7] Preparando entorno virtual de Python 3.12...
set "VENV_DIR=%INSTALL_DIR%\.venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"
if not exist "%PYTHON_EXE%" (
    py -3.12 -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [ERROR] No se pudo crear el entorno virtual.
        pause
        exit /b 1
    )
)
"%PYTHON_EXE%" -m pip install --upgrade pip setuptools wheel
if errorlevel 1 (
    echo [ERROR] No se pudo actualizar pip.
    pause
    exit /b 1
)
if exist "%INSTALL_DIR%\requirements.txt" (
    "%PYTHON_EXE%" -m pip install -r "%INSTALL_DIR%\requirements.txt"
) else (
    "%PYTHON_EXE%" -m pip install customtkinter numpy faster-whisper auto-editor opencv-python-headless
)
if errorlevel 1 (
    echo [ERROR] Fallo la instalacion de dependencias. Revisa la conexion y vuelve a ejecutar.
    pause
    exit /b 1
)
echo Comprobando FFmpeg y FFprobe...
where ffmpeg >nul 2>&1
if errorlevel 1 (
    where winget >nul 2>&1
    if not errorlevel 1 winget install --id Gyan.FFmpeg.Shared -e --silent --accept-source-agreements --accept-package-agreements
)
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
where ffmpeg >nul 2>&1
if errorlevel 1 (
    echo [ERROR] FFmpeg no esta disponible. Instala FFmpeg y vuelve a ejecutar el instalador.
    pause
    exit /b 1
)
where ffprobe >nul 2>&1
if errorlevel 1 (
    echo [ERROR] FFprobe no esta disponible. Revisa la instalacion de FFmpeg.
    pause
    exit /b 1
)
set "FFMPEG_EXE="
for /f "delims=" %%F in ('where ffmpeg') do if not defined FFMPEG_EXE set "FFMPEG_EXE=%%F"
for %%I in ("%FFMPEG_EXE%") do set "FFMPEG_DIR=%%~dpI"
"%PYTHON_EXE%" -m pip install --upgrade pyinstaller
if errorlevel 1 (
    echo [ERROR] No se pudo instalar PyInstaller.
    pause
    exit /b 1
)
echo.

rem ----------------------------------------------------------------
rem 5. Configurar rutas y HF_TOKEN
rem ----------------------------------------------------------------
echo [5/7] Guardando configuracion...
set "PATHS_PS=%TMP_DIR%\save_paths.ps1"
set "BROWNIE_PROJECTS_DIR=%PROJECTS_DIR%"
set "BROWNIE_INSTALL_DIR=%INSTALL_DIR%"
set "BROWNIE_PYTHON_EXE=%PYTHON_EXE%"
set "BROWNIE_FFMPEG_DIR=%FFMPEG_DIR%"
(
echo $data = @{ projects_dir = $env:BROWNIE_PROJECTS_DIR; install_dir = $env:BROWNIE_INSTALL_DIR; python_exe = $env:BROWNIE_PYTHON_EXE; ffmpeg_dir = $env:BROWNIE_FFMPEG_DIR }
echo $data ^| ConvertTo-Json ^| Set-Content -LiteralPath ^(Join-Path $env:BROWNIE_INSTALL_DIR 'user_paths.json'^) -Encoding UTF8
) > "%PATHS_PS%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%PATHS_PS%"
if errorlevel 1 (
    echo [ERROR] No se pudo guardar user_paths.json.
    pause
    exit /b 1
)
setx BROWNIE_OUTPUT_DIR "%PROJECTS_DIR%" >nul
setx BROWNIE_PYTHON "%PYTHON_EXE%" >nul

echo.
echo Para la diarizacion de voces se necesita un token de Hugging Face.
echo Se guardara en .env y en las variables de entorno del usuario.
start "" "https://huggingface.co/settings/tokens"
timeout /t 2 >nul
start "" "https://huggingface.co/pyannote/speaker-diarization-3.1"
start "" "https://huggingface.co/pyannote/segmentation-3.0"
set "TOKEN_PS=%TMP_DIR%\save_token.ps1"
set "BROWNIE_INSTALL_DIR=%INSTALL_DIR%"
(
echo Add-Type -AssemblyName Microsoft.VisualBasic
echo $msg = 'Pega tu token HF ^(hf_...^). Acepta los permisos de los dos modelos pyannote abiertos. Deja vacio para omitir.'
echo $tok = [Microsoft.VisualBasic.Interaction]::InputBox^($msg, 'HF_TOKEN - Brownie Studio', ''^)
echo if ^($tok^) {
echo   Set-Content -LiteralPath ^(Join-Path $env:BROWNIE_INSTALL_DIR '.env'^) -Value ^('HF_TOKEN=' + $tok^) -Encoding UTF8
echo   [Environment]::SetEnvironmentVariable^('HF_TOKEN', $tok, 'User'^)
echo } else {
echo   $envFile = Join-Path $env:BROWNIE_INSTALL_DIR '.env'
echo   if ^(Test-Path $envFile^) { Remove-Item $envFile -Force }
echo }
) > "%TOKEN_PS%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%TOKEN_PS%"
if exist "%INSTALL_DIR%\.env" (
    icacls "%INSTALL_DIR%\.env" /inheritance:r /grant:r "%USERNAME%:(R,W)" >nul 2>&1
    echo [OK] HF_TOKEN guardado.
) else (
    echo [AVISO] Se omitio HF_TOKEN. Puedes configurarlo despues en Windows.
)
echo.

rem ----------------------------------------------------------------
rem 6. Validar sintaxis y compilar EXE real con PyInstaller
rem ----------------------------------------------------------------
echo [6/7] Validando codigo y compilando Brownie Studio.exe...
pushd "%INSTALL_DIR%"
"%PYTHON_EXE%" -m py_compile brownie_panel.py ordenar.py whisper_worker.py
if errorlevel 1 (
    echo [ERROR] Hay errores de sintaxis en el proyecto. No se compilara.
    popd
    pause
    exit /b 1
)
for /f "delims=" %%I in ('"%PYTHON_EXE%" -c "import customtkinter,sys; print(customtkinter.__version__)"') do set "CTK_VERSION=%%I"
echo CustomTkinter: %CTK_VERSION%

"%PYTHON_EXE%" -m PyInstaller --clean --noconfirm --onefile --windowed --name "Brownie Studio" --distpath "%INSTALL_DIR%" --workpath "%TMP_DIR%\pyinstaller_work" --specpath "%TMP_DIR%" --icon "%INSTALL_DIR%\assets\icon.ico" --add-data "%INSTALL_DIR%\ordenar.py;." --add-data "%INSTALL_DIR%\whisper_worker.py;." --add-data "%INSTALL_DIR%\config.json;." --add-data "%INSTALL_DIR%\premiere_tools;premiere_tools" --add-data "%INSTALL_DIR%\assets;assets" --collect-all customtkinter brownie_panel.py
if errorlevel 1 (
    echo [ERROR] PyInstaller no pudo compilar la aplicacion.
    popd
    pause
    exit /b 1
)
if not exist "%INSTALL_DIR%\Brownie Studio.exe" (
    echo [ERROR] PyInstaller termino pero no se encontro el EXE.
    popd
    pause
    exit /b 1
)
popd
echo.

rem ----------------------------------------------------------------
rem 7. Crear accesos directos reales en el Escritorio
rem ----------------------------------------------------------------
echo [7/7] Creando accesos directos...
set "SHORTCUT_PS=%TMP_DIR%\shortcuts.ps1"
set "BROWNIE_PROJECTS_DIR=%PROJECTS_DIR%"
set "BROWNIE_INSTALL_DIR=%INSTALL_DIR%"
(
echo $ws = New-Object -ComObject WScript.Shell
echo $desktop = [Environment]::GetFolderPath^('Desktop'^)
echo $app = $ws.CreateShortcut^(^(Join-Path $desktop 'Brownie Studio.lnk'^)^)
echo $app.TargetPath = Join-Path $env:BROWNIE_INSTALL_DIR 'Brownie Studio.exe'
echo $app.WorkingDirectory = $env:BROWNIE_INSTALL_DIR
echo $app.IconLocation = Join-Path $env:BROWNIE_INSTALL_DIR 'assets\icon.ico'
echo $app.Save^(^)
echo $folder = $ws.CreateShortcut^(^(Join-Path $desktop 'Proyectos Brownie Studio.lnk'^)^)
echo $folder.TargetPath = $env:BROWNIE_PROJECTS_DIR
echo $folder.WorkingDirectory = $env:BROWNIE_PROJECTS_DIR
echo $folder.Save^(^)
) > "%SHORTCUT_PS%"
powershell -NoProfile -ExecutionPolicy Bypass -File "%SHORTCUT_PS%"
if errorlevel 1 (
    echo [AVISO] No se pudieron crear uno o mas accesos directos.
) else (
    echo [OK] Accesos directos creados.
)

echo.
echo ================================================================
echo              INSTALACION COMPLETADA
echo ================================================================
echo Aplicacion: "%INSTALL_DIR%\Brownie Studio.exe"
echo Proyectos:  "%PROJECTS_DIR%"
echo Entorno:    "%PYTHON_EXE%"
echo.
echo NOTA: pyannote.audio es opcional y pesado. Si deseas diarizacion,
echo instala luego con:
echo "%PYTHON_EXE%" -m pip install -r "%INSTALL_DIR%\requirements-hf.txt"
echo ================================================================
pause
exit /b 0
