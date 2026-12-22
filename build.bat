@echo off
REM Build FFXIVFriendListEnhanced.exe on Windows (needs Python 3.11+ from python.org).
python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --onefile --windowed ^
  --name FFXIVFriendListEnhanced ^
  --icon assets\icon.ico ^
  --add-data "assets;assets" ^
  --collect-submodules winrt ^
  run.py
echo.
echo Done: dist\FFXIVFriendListEnhanced.exe
