@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo ブラウザ自動操作の準備をします（最初の1回だけでOK）...
echo.
set PY=
where py >nul 2>nul && set PY=py
if not defined PY ( where python >nul 2>nul && set PY=python )
if not defined PY (
  echo Python が見つかりません。Microsoft Store で「Python」を検索してインストールしてから、もう一度実行してください。
  pause
  exit /b 1
)
%PY% -m pip install --upgrade playwright certifi
if errorlevel 1 (
  echo.
  echo インストールに失敗しました。ネット接続を確認して、もう一度実行してください。
  pause
  exit /b 1
)
echo.
echo 準備できました。start.bat で補助プログラムを起動し直してください。
echo （Windowsに入っている Edge をそのまま使うので、ブラウザのダウンロードは不要です）
pause
