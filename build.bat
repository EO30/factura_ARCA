@echo off
setlocal enabledelayedexpansion

REM ===========================================================================
REM Build completo: app Flet (.exe) + instalador (Setup.exe)
REM Correr desde la raíz del proyecto (donde está este .bat), en Windows,
REM con el entorno virtual/Python del proyecto ya activado.
REM ===========================================================================

REM Ruta a ISCC.exe (el compilador de línea de comandos de Inno Setup).
REM Ajustá esto si lo instalaste en otro lado.
set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"

echo.
echo [1/4] Instalando/actualizando dependencias...
pip install -r requirements.txt
if errorlevel 1 goto error

echo.
echo [2/4] Compilando la app con flet build windows...
flet build windows
if errorlevel 1 goto error

if not exist "build\windows" (
    echo ERROR: no se encontro build\windows. Revisa el paso anterior.
    goto error
)

echo.
echo [3/4] Aplicando fix de OpenCV (cv2\config.py no se copia solo)...
set "CV2_SRC="
for /f "delims=" %%P in ('python -c "import cv2, os; print(os.path.dirname(cv2.__file__))" 2^>nul') do set "CV2_SRC=%%P"

if defined CV2_SRC (
    if exist "%CV2_SRC%\config*.py" (
        if exist "build\site-packages\cv2" (
            copy /Y "%CV2_SRC%\config*.py" "build\site-packages\cv2\" >nul
            echo   OK: copiado a build\site-packages\cv2
        )
        if exist "build\windows\site-packages\cv2" (
            copy /Y "%CV2_SRC%\config*.py" "build\windows\site-packages\cv2\" >nul
            echo   OK: copiado a build\windows\site-packages\cv2
        ) else (
            echo   AVISO: no existe build\windows\site-packages\cv2, no se pudo aplicar el fix ahi.
        )
    ) else (
        echo   AVISO: no se encontro config*.py en %CV2_SRC%
    )
) else (
    echo   AVISO: no se pudo resolver la ubicacion de cv2.
)
echo [4/4] Generando el instalador con Inno Setup...
if not exist %ISCC% (
    echo ERROR: no se encontro ISCC.exe en %ISCC%
    echo Instala Inno Setup desde https://jrsoftware.org/isdl.php
    echo o ajusta la variable ISCC al principio de este archivo.
    goto error
)
%ISCC% installer\factura_meli.iss
if errorlevel 1 goto error

echo.
echo ============================================================
echo  Listo. El instalador quedo en la carpeta Output\
echo ============================================================
goto fin

:error
echo.
echo ============================================================
echo  Algo fallo. Revisa el mensaje de arriba.
echo ============================================================
exit /b 1

:fin
endlocal