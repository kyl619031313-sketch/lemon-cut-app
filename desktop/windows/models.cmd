@echo off
cd /d "%~dp0"
echo RVM (GPL-3.0): https://github.com/PeterL1n/RobustVideoMatting
choice /m "Download the separate GPL-3.0 RVM model from GitHub"
if errorlevel 2 exit /b 1
python\python.exe -I -B -X utf8 install_model.py --with-rvm
if errorlevel 1 echo Model download failed.
pause
