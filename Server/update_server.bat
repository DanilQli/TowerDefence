@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
title Обновление PvP-сервера Tower Defense (alwaysdata)

rem ======================================================================
rem  Что делает скрипт:
rem    1. отправляет pvp_server.py, analyze_battles.py, requirements.txt
rem       из этой папки на сервер (scp);
rem    2. проверяет синтаксис и что залилась именно новая версия (SSH);
rem    3. перезапускает сервер по HTTP (POST /restart, нужен PVP_STATS_TOKEN);
rem    4. проверяет /healthz и показывает ссылку на админ-панель.
rem  Спрашивает только пароль от сервера (его вводят scp и ssh — 2 раза).
rem  Чтобы больше не вводить пароль, один раз выполните в PowerShell:
rem    ssh-keygen -t ed25519
rem    type $env:USERPROFILE\.ssh\id_ed25519.pub | ssh towerdefence@ssh-towerdefence.alwaysdata.net "mkdir -p ~/.ssh && cat >> ~/.ssh/authorized_keys"
rem ======================================================================

rem ---------------------------- НАСТРОЙКИ -------------------------------
set "SSH_USER=towerdefence"
set "SSH_HOST=ssh-towerdefence.alwaysdata.net"
set "WEB_URL=https://towerdefence.alwaysdata.net"
set "REMOTE_DIR=/home/towerdefence/pvp"
set "PYTHON=/home/towerdefence/venv/bin/python"
set "TOKEN="
set "SRC=%~dp0"

rem Локальные настройки (необязательно): создайте рядом файл server_update.ini
rem   set "TOKEN=ваш_PVP_STATS_TOKEN"
rem   set "SRC=D:\Study\TD\Script\Server\"
if exist "%~dp0server_update.ini" call "%~dp0server_update.ini"
rem ---------------------------------------------------------------------

echo.
echo ============================================================
echo  Обновление PvP-сервера Tower Defense
echo  сервер : %SSH_USER%@%SSH_HOST%:%REMOTE_DIR%
echo  панель : %WEB_URL%
echo ============================================================
echo.

where ssh >nul 2>nul
if errorlevel 1 (
  echo [ОШИБКА] Не найден ssh. Включите ^"Клиент OpenSSH^" в Windows:
  echo   Параметры -^> Приложения -^> Дополнительные компоненты -^> Добавить компонент.
  goto :fail
)
where scp >nul 2>nul
if errorlevel 1 (
  echo [ОШИБКА] Не найден scp ^(входит в тот же компонент OpenSSH^).
  goto :fail
)
where curl >nul 2>nul
if errorlevel 1 (
  echo [ОШИБКА] Не найден curl.exe. Он есть в Windows 10/11 по умолчанию.
  goto :fail
)

if not exist "!SRC!pvp_server.py" (
  echo [ОШИБКА] Не найден файл "!SRC!pvp_server.py"
  echo Положите этот .bat в папку Server ^(рядом с pvp_server.py^) и запустите снова.
  goto :fail
)
if not exist "!SRC!analyze_battles.py" echo [ВНИМАНИЕ] нет analyze_battles.py — он будет пропущен
if not exist "!SRC!requirements.txt" echo [ВНИМАНИЕ] нет requirements.txt — он будет пропущен

if "!TOKEN!"=="" (
  echo Перезапуск по HTTP требует токен PVP_STATS_TOKEN из Environment сайта.
  set /p "TOKEN=Введите токен ^(Enter — перезапустите вручную кнопкой Restart^): "
)

echo.
echo [1/4] Загрузка файлов на сервер — введите пароль от сервера...
set SRC_FILES=
if exist "!SRC!pvp_server.py" set SRC_FILES="!SRC!pvp_server.py"
if exist "!SRC!analyze_battles.py" set SRC_FILES=!SRC_FILES! "!SRC!analyze_battles.py"
if exist "!SRC!requirements.txt" set SRC_FILES=!SRC_FILES! "!SRC!requirements.txt"

scp -p !SRC_FILES! %SSH_USER%@%SSH_HOST%:%REMOTE_DIR%/
if errorlevel 1 (
  echo [ОШИБКА] Не удалось загрузить файлы. Проверьте пароль, интернет и путь %REMOTE_DIR%.
  goto :fail
)
echo   файлы загружены.

echo.
echo [2/4] Проверка на сервере — пароль потребуется ещё раз...
ssh %SSH_USER%@%SSH_HOST% "mkdir -p /home/towerdefence/pvp_logs && cd %REMOTE_DIR% && %PYTHON% -W error::SyntaxWarning -m py_compile pvp_server.py && echo SYNTAX_OK && grep -c ADMIN_HTML pvp_server.py && ls -l pvp_server.py && echo UPLOAD_OK"
if errorlevel 1 (
  echo [ОШИБКА] Проверка на сервере не прошла: смотрите вывод выше.
  goto :fail
)

echo.
echo [3/4] Перезапуск сервера...
if "!TOKEN!"=="" (
  echo   Токен не задан: перезапустите вручную — alwaysdata -^> Web -^> Sites -^> Restart.
  goto :health
)
curl.exe --ssl-no-revoke -s -f -X POST "%WEB_URL%/restart?token=!TOKEN!" >nul
if errorlevel 1 (
  echo   Перезапуск по HTTP не удался ^(неверный токен или PVP_STATS_TOKEN не задан^).
  echo   Нажмите Restart в панели alwaysdata: Web -^> Sites.
) else (
  echo   команда перезапуска принята, ждём 6 секунд...
  timeout /t 6 /nobreak >nul
)

:health
echo.
echo [4/4] Проверка живости...
curl.exe --ssl-no-revoke -s -f "%WEB_URL%/healthz"
if errorlevel 1 (
  echo.
  echo [ОШИБКА] Сервер не ответил на /healthz. Загляните в Logs сайта в панели alwaysdata.
  goto :fail
)
echo   сервер отвечает ok
echo.
echo ============================================================
echo  ГОТОВО
if not "!TOKEN!"=="" (
  echo  Админ-панель: %WEB_URL%/?token=!TOKEN!
) else (
  echo  Админ-панель: %WEB_URL%/   ^(если задан PVP_STATS_TOKEN — добавьте ?token=...^)
)
echo  Журнал в SSH: tail -f /home/towerdefence/pvp_logs/server.log
echo ============================================================
echo.
pause
exit /b 0

:fail
echo.
echo Обновление прервано.
echo.
pause
exit /b 1
