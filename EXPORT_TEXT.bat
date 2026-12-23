@echo off
setlocal
cd /d "%~dp0"
python pdf2corpus.py text-export
pause
