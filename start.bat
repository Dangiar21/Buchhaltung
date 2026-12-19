@echo off
echo Starte Buchhaltungsprogramm...
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py
) else (
    py main.py
)
echo.
echo Das Programm wurde beendet oder ist abgestuerzt.
pause
