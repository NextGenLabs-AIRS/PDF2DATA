@echo off
setlocal
cd /d "%~dp0"
python pdf2corpus.py typed-export
pause
