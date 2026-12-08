@echo off
REM One-command benchmark for Windows. Local only. Needs: Python 3.10+ and Ollama (https://ollama.com/download) already running.
REM It creates a private virtual environment here, installs 5 small Python packages, downloads the small e5 reference model from
REM huggingface.co ONCE, then runs benchmark\laptop_benchmark.py (which asks before downloading each big model).
cd /d "%~dp0"
where python >nul 2>nul || (echo Python 3.10+ is not installed. Get it from https://www.python.org/downloads/ & pause & exit /b 1)
if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -q -r requirements.txt -r requirements-ai.txt || (echo pip failed & pause & exit /b 1)
python scripts\fetch_models.py
python benchmark\laptop_benchmark.py %*
echo.
echo Done. Send back the file named at the end of the summary above (benchmark\results\PC_RESULTS_...json).
pause
