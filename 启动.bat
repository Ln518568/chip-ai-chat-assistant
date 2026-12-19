@echo off
cd /d "%~dp0"
rem 优先用目录内自带的便携 Python，整个文件夹可复制到别的电脑直接运行
set "PY=%~dp0runtime\pythonw.exe"
if not exist "%PY%" set "PY=pythonw.exe"
start "" "%PY%" app.py
