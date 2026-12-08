@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
title Обновление PvP-сервера Tower Defense (alwaysdata)

rem ======================================================================
rem  Что делает скрипт:
rem    Отправляет pvp_server.py, http_gateway.py, chat_store.py, server_rewards.py, clan_transactions.py, waves.py, analyze_battles.py,
rem    requirements.txt из этой папки на сервер (scp).
rem ======================================================================

rem ---------------------------- НАСТРОЙКИ -------------------------------
set "SSH_USER=towerdefence"
set "SSH_HOST=ssh-towerdefence.alwaysdata.net"
set "REMOTE_DIR=/home/towerdefence/pvp"
set "SRC=%~dp0"

if exist "%~dp0server_update.ini" call "%~dp0server_update.ini"
rem ---------------------------------------------------------------------

echo.
echo ============================================================
echo  Обновление PvP-сервера Tower Defense
echo  сервер : %SSH_USER%@%SSH_HOST%:%REMOTE_DIR%
echo ============================================================
echo.

where scp >nul 2>nul
if errorlevel 1 (
  echo [ОШИБКА] Не найден scp. Включите ^"Клиент OpenSSH^" в Windows:
  echo   Параметры -^> Приложения -^> Дополнительные компоненты -^> Добавить компонент.
  goto :fail
)

if not exist "!SRC!pvp_server.py" (
  echo [ОШИБКА] Не найден файл "!SRC!pvp_server.py"
  echo Положите этот .bat в папку Server ^(рядом с pvp_server.py^) и запустите снова.
  goto :fail
)
if not exist "!SRC!http_gateway.py" (
  echo [ОШИБКА] Нет http_gateway.py — обновление невозможно.
  goto :fail
)
if not exist "!SRC!chat_store.py" (
  echo [ОШИБКА] Нет chat_store.py — обновление невозможно.
  goto :fail
)
if not exist "!SRC!analyze_battles.py" echo [ВНИМАНИЕ] нет analyze_battles.py — он будет пропущен
if not exist "!SRC!requirements.txt" echo [ВНИМАНИЕ] нет requirements.txt — он будет пропущен

echo Загрузка файлов на сервер — введите пароль от сервера...
set SRC_FILES=
if exist "!SRC!pvp_server.py" set SRC_FILES="!SRC!pvp_server.py"
if exist "!SRC!chat_store.py" set SRC_FILES=!SRC_FILES! "!SRC!chat_store.py"
if exist "!SRC!http_gateway.py" set SRC_FILES=!SRC_FILES! "!SRC!http_gateway.py"
if exist "!SRC!server_rewards.py" set SRC_FILES=!SRC_FILES! "!SRC!server_rewards.py"
if exist "!SRC!clan_transactions.py" set SRC_FILES=!SRC_FILES! "!SRC!clan_transactions.py"
if exist "!SRC!waves.py" set SRC_FILES=!SRC_FILES! "!SRC!waves.py"
if exist "!SRC!provision_promo.py" set SRC_FILES=!SRC_FILES! "!SRC!provision_promo.py"
if exist "!SRC!analyze_battles.py" set SRC_FILES=!SRC_FILES! "!SRC!analyze_battles.py"
if exist "!SRC!requirements.txt" set SRC_FILES=!SRC_FILES! "!SRC!requirements.txt"

scp -p !SRC_FILES! %SSH_USER%@%SSH_HOST%:%REMOTE_DIR%/
if errorlevel 1 (
  echo [ОШИБКА] Не удалось загрузить файлы. Проверьте пароль, интернет и путь %REMOTE_DIR%.
  goto :fail
)

echo.
echo ============================================================
echo  ГОТОВО: файлы загружены на сервер.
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
