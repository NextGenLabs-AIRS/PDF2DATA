@echo off
setlocal
cd /d "%~dp0"
if not exist "PDF_INPUT" mkdir "PDF_INPUT"
if not exist "OUTPUT" mkdir "OUTPUT"
python -m pip show pymupdf >nul 2>nul
if errorlevel 1 (
  echo PyMuPDF is not installed. Installing required package...
  python -m pip install -r requirements.txt
  if errorlevel 1 goto :error
)
echo Starting PDF2CORPUS MASSIVE...
python pdf2corpus.py run --workers 3 --ocr auto
if errorlevel 1 echo Finished with some errors. Check OUTPUT\reports\errors.jsonl
pause
exit /b 0
:error
echo Dependency installation failed. Check your internet connection and Python version.
pause
exit /b 1
