@echo off
rem Double-cliquer ce fichier pour lancer la cave (Windows).
rem Necessite Python 3 : https://www.python.org/downloads/ (cocher "Add python to PATH").
cd /d "%~dp0"
where py >nul 2>nul && (py -3 server.py & goto fin)
where python >nul 2>nul && (python server.py & goto fin)
echo Python 3 est introuvable. Installe-le depuis https://www.python.org/downloads/
pause
:fin
