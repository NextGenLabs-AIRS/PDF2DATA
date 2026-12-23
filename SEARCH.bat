@echo off
setlocal
cd /d "%~dp0"
set /p QUERY=Enter search words or a quoted phrase: 
python pdf2corpus.py search "%QUERY%"
pause
