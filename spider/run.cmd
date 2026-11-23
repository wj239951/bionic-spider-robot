@echo off
rem Run the project with its own virtual environment.
rem   run.cmd --web           start the web console
rem   run.cmd --selftest      numeric self-test
rem   run.cmd --gif assets\demo.gif
rem
rem Interpreter lookup order: repo-root .venv, then spider\.venv (legacy layout).
rem Modeling scripts under docs\cad use the separate .venv-cad env.
setlocal
set "HERE=%~dp0"
set "PY="
if exist "%HERE%..\.venv\Scripts\python.exe" set "PY=%HERE%..\.venv\Scripts\python.exe"
if not defined PY if exist "%HERE%.venv\Scripts\python.exe" set "PY=%HERE%.venv\Scripts\python.exe"
if not defined PY (
    echo [ERROR] No virtual environment found.
    echo     expected: "%HERE%..\.venv\Scripts\python.exe"
    echo           or: "%HERE%.venv\Scripts\python.exe"
    echo Create it from the repo root:
    echo     python -m venv .venv
    echo     .venv\Scripts\python.exe -m pip install -r spider\requirements.txt
    exit /b 1
)
"%PY%" "%HERE%run_sim.py" %*
