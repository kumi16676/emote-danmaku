@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
title 自动投稿到 B 站

REM ============================================================
REM  把本文件复制到录播文件夹里双击，即可投稿该文件夹的视频。
REM  需要项目目录里存在 auto_upload.py。
REM ============================================================

REM ---------- 1. 找到项目目录 ----------
set "TOOL_DIR="
if defined EMOTE_TOOL_DIR if exist "%EMOTE_TOOL_DIR%\auto_upload.py" set "TOOL_DIR=%EMOTE_TOOL_DIR%"
if not defined TOOL_DIR if exist "%~dp0auto_upload.py" set "TOOL_DIR=%~dp0"
if not defined TOOL_DIR if exist "%~dp0_tool_dir.txt" (
    for /f "usebackq delims=" %%p in ("%~dp0_tool_dir.txt") do (
        if not defined TOOL_DIR if exist "%%p\auto_upload.py" set "TOOL_DIR=%%p"
    )
)
REM 再往上找几层，兼容把 bat 放在录播子目录的情况
if not defined TOOL_DIR (
    set "D=%~dp0"
    for /l %%i in (1,1,4) do (
        if not defined TOOL_DIR (
            if exist "!D!auto_upload.py" (
                set "TOOL_DIR=!D!"
            ) else (
                for %%j in ("!D!..") do set "D=%%~fj\"
            )
        )
    )
)
if not defined TOOL_DIR goto :NO_TOOL

REM ---------- 记住项目目录，下次直接读 ----------
if not exist "%~dp0_tool_dir.txt" >"%~dp0_tool_dir.txt" echo %TOOL_DIR%

REM ---------- 2. 找 Python ----------
set "PY="
set "PY_LAUNCHER="
for /f "delims=" %%p in ('where py 2^>nul') do (
    if not defined PY_LAUNCHER set "PY_LAUNCHER=%%p"
)
if defined PY_LAUNCHER call :TRY_PY "%PY_LAUNCHER%"
if not defined PY call :TRY_PY "%TOOL_DIR%python\python.exe"
if not defined PY (
    for /f "delims=" %%p in ('where python 2^>nul') do (
        if not defined PY call :TRY_PY "%%p"
    )
)
if not defined PY goto :NO_PY

REM ---------- 3. 处理「当前目录」----------
echo.
echo =======================================================
echo  目录  %~dp0
echo =======================================================
echo.

REM 拖入了文件/文件夹就用它，否则处理 bat 所在目录
if "%~1"=="" (
    "%PY%" "%TOOL_DIR%\auto_upload.py" "%~dp0." %*
) else (
    "%PY%" "%TOOL_DIR%\auto_upload.py" %*
)
set "RC=%ERRORLEVEL%"

echo.
if "%RC%"=="0" (
    echo 完成。
) else (
    echo 出错，退出码 %RC%。请查看上面的提示。
)
echo.
pause
goto :END

:NO_TOOL
echo =======================================================
echo [错误] 找不到项目目录（auto_upload.py）。
echo.
echo 三种解决办法，任选其一：
echo   1) 设置环境变量 EMOTE_TOOL_DIR 指向项目文件夹
echo   2) 在项目里运行一次 一键出片.bat 的菜单，会自动写 _tool_dir.txt
echo   3) 把本 bat 复制到项目文件夹里再运行
echo =======================================================
pause
goto :END

:NO_PY
echo =======================================================
echo [错误] 没有找到可用的 Python。
echo        请安装 Python 3.9+ 并勾选 "Add python.exe to PATH"
echo =======================================================
pause
goto :END

:TRY_PY
if defined PY exit /b 0
if "%~1"=="" exit /b 0
if not exist "%~1" exit /b 0
"%~1" -c "import sys" >nul 2>nul <nul
if not errorlevel 1 set "PY=%~1"
exit /b 0

:END
endlocal
