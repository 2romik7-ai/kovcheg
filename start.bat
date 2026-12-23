@echo off
REM ============================================
REM  КОВЧЕГ — запуск для Windows одним двойным щелчком.
REM  Нужен установленный Docker Desktop.
REM ============================================
cd /d "%~dp0"
docker compose up --build
pause
