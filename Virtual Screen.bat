@echo off
rem Opens the Discord Deck virtual screen.
py "%~dp0companion\virtual_screen.py" %*
if errorlevel 1 pause
