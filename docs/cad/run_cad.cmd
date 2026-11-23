@echo off
rem Run the CadQuery modeling scripts with the dedicated CAD virtual environment.
rem
rem   run_cad.cmd build_cadquery.py   rebuild 6 parts (v2)   output: cq\
rem   run_cad.cmd build_fit.py        rebuild 12 parts (v3)  output: fit\
rem   run_cad.cmd --python           start the CAD interpreter
rem   run_cad.cmd                    show this help
rem
rem The scripts are cwd-independent: they resolve paths from their own location.
setlocal
set "HERE=%~dp0"
set "PY="
if exist "%HERE%..\..\.venv-cad\Scripts\python.exe" set "PY=%HERE%..\..\.venv-cad\Scripts\python.exe"
if not defined PY if exist "%HERE%..\.venv-cad\Scripts\python.exe" set "PY=%HERE%..\.venv-cad\Scripts\python.exe"
if not defined PY (
    echo [ERROR] .venv-cad not found.
    echo     expected: "%HERE%..\..\.venv-cad\Scripts\python.exe"
    echo Create it from the repo root:
    echo     python -m venv .venv-cad
    echo     .venv-cad\Scripts\python.exe -m pip install cadquery pillow
    exit /b 1
)
if "%~1"=="" goto :help
if /i "%~1"=="--help" goto :help
if /i "%~1"=="--python" goto :repl
if not exist "%HERE%%~1" (
    echo [ERROR] Script not found: "%HERE%%~1"
    echo Run "run_cad.cmd" to see available scripts.
    exit /b 1
)
"%PY%" "%HERE%%~1" %2 %3 %4 %5 %6 %7 %8 %9
exit /b %ERRORLEVEL%

:repl
"%PY%"
exit /b %ERRORLEVEL%

:help
echo Usage: run_cad.cmd ^<script^> [args...]
echo        run_cad.cmd --python
echo.
echo Interpreter: %PY%
echo.
echo Available scripts:
echo   build_cadquery.py   CadQuery v2 rebuild ^(6 parts^), output cq\
echo   build_fit.py        v3 hardware-fit rebuild ^(12 parts^), output fit\
echo   build_cad.py        zero-dependency plate-hole generator ^(delivered set^), output stl\
echo   plate_layout.py     whole-plate layout STL ^(old build_cad.py parts only^)
echo.
echo Output dirs: cq\  fit\  stl\
exit /b 0
