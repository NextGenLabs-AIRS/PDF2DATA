@echo off
setlocal
cd /d "%~dp0"
if not exist "PDF_INPUT" mkdir "PDF_INPUT"
if not exist "OUTPUT" mkdir "OUTPUT"
python -m pip show pymupdf >nul 2>nul
if errorlevel 1 (
  python -m pip install -r requirements.txt
  if errorlevel 1 goto :error
)
echo Starting DEEP DETAIL extraction. This mode uses more disk and CPU time.
python pdf2corpus.py run --workers 2 --ocr auto --table-strategy both --full-vectors --svg-pages
if errorlevel 1 echo Finished with some errors. Check OUTPUT\reports\errors.jsonl
pause
exit /b 0
:error
echo Dependency installation failed.
pause
exit /b 1
