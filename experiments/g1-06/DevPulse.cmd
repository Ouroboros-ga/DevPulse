@echo off
setlocal
title DevPulse - G1-06
"%~dp0runtime\python.exe" -IBS "%~dp0runtime\pulse.py"
if errorlevel 1 pause
