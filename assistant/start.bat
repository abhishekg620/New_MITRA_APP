@echo off
cd /d "%~dp0.."
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if errorlevel 1 (
  echo Python 3.10 ya usse naya version nahi mila. Python install karke PATH mein add karein.
  pause
  exit /b 1
)
if not exist "assistant\.env" (
  copy "assistant\.env.example" "assistant\.env" >nul
  echo assistant\.env ban gayi. Isme keys set karke start.bat dobara chalayein.
  notepad "assistant\.env"
  pause
  exit /b 1
)
python -c "import cryptography" >nul 2>nul
if errorlevel 1 (
  echo API key encryption package install ho rahi hai...
  python -m pip install --disable-pip-version-check --timeout 60 --retries 2 "cryptography==51.0.1"
  if errorlevel 1 (
    echo Encryption package install nahi hui. Internet check karein, ya baad mein pip install dobara chalayein.
    pause
    exit /b 1
  )
)
python -c "import pypdf, docx" >nul 2>nul
if errorlevel 1 echo Note: PDF/DOCX upload ke liye online hone par 'python -m pip install --timeout 60 --retries 2 pypdf python-docx' chalayein. Mitra abhi bhi start hoga.
set PORT=3002
python main.py
if errorlevel 1 (
  echo Mitra start nahi hua. Error upar dekhein.
  pause
)
