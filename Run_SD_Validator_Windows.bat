@echo off
title Modern Day SD Card Validator
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% -c "import sys" >nul 2>nul || (
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo During install, tick "Add python.exe to PATH".
  pause & exit /b 1
)
%PY% -c "import PIL, pytesseract, qrcode" >nul 2>nul || %PY% -m pip install --quiet pillow pytesseract qrcode
where pythonw >nul 2>nul && (start "" pythonw sd_validator.py) || (%PY% sd_validator.py)
