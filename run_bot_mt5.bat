@echo off
setlocal
title Bot Scalping MT5 - Iniciando...
cd /d "%~dp0"
echo [Bot] Iniciando bot de scalping/intradia para MetaTrader 5
echo [Bot] Logs en: data\bot.log
python -u bot\runner.py
echo.
echo [Bot] Bot detenido. Ventana abierta; presiona cualquier tecla para cerrar.
pause
