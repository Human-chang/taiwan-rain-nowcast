@echo off
chcp 65001 >nul
cd /d "%~dp0"
where pythonw >nul 2>nul
if errorlevel 1 goto nopython
python -c "import numpy" >nul 2>nul
if errorlevel 1 goto nonumpy
start "" pythonw -X utf8 main.py
exit /b 0
:nopython
echo 找不到 Python，請先安裝 Python 3.11 以上版本。
pause
exit /b 1
:nonumpy
echo 缺少 numpy，請執行：python -m pip install numpy
pause
exit /b 1
