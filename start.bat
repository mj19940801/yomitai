@echo off
rem ダブルクリックで「あとで読む」補助プログラムを起動します（Windows）
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
where py >nul 2>nul
if %errorlevel%==0 (
  py yomitai_server.py
) else (
  python yomitai_server.py
)
if errorlevel 1 (
  echo.
  echo Python が見つかりません。Microsoft Store で「Python 3」をインストールしてから、もう一度ダブルクリックしてください。
)
pause
