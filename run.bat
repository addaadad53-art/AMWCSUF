@echo off
setlocal
cd /d "%~dp0"

echo Starting QSU Attendance System...

set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" (
	echo ERROR: Python virtual environment not found at .venv\Scripts\python.exe
	echo Run this first:
	echo   py -m venv .venv
	echo   .venv\Scripts\python.exe -m pip install flask pillow
	pause
	exit /b 1
)

echo Using Python: %PYTHON_EXE%
start "QSU Flask Server" cmd /k ""%PYTHON_EXE%" app.py"

timeout /t 4 /nobreak > nul
echo Opening browser...
start "" "http://localhost:5000/signin"
echo Done.