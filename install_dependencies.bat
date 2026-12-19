@echo off
echo Installiere benoetigte Python-Bibliotheken fuer das Buchhaltungsprogramm...
echo.
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
) else (
    py -m pip install -r requirements.txt
)
echo.
echo Installation abgeschlossen! Du kannst das Fenster nun schliessen.
pause
