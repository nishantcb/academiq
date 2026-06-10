@echo off
title AcademiQ v3
cd /d "%~dp0"
echo AcademiQ v3 — Research Job Portal
python --version >nul 2>&1 || (echo Python not found & pause & exit /b 1)
if not exist "venv\" python -m venv venv
venv\Scripts\pip install -q flask flask-cors
if not exist "data\" mkdir data
set PORT=%1
if "%PORT%"=="" set PORT=5000
echo Starting at http://localhost:%PORT%
echo Default admin: nishant.kk@outlook.in / admin123
cd backend && ..\venv\Scripts\python app.py
pause
