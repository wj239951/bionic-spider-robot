@echo off
rem Run the project with its own virtual environment.
rem   run.cmd --web           start the web console
rem   run.cmd --selftest      numeric self-test
rem   run.cmd --gif assets\demo.gif
setlocal
set "HERE=%~dp0"
if not exist "%HERE%.venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Run:
    echo     python -m venv .venv
    echo     .venv\Scripts\python.exe -m pip install -r requirements.txt
    exit /b 1
)
"%HERE%.venv\Scripts\python.exe" "%HERE%run_sim.py" %*
