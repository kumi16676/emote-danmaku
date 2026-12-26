@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
title 一键出片并投稿

set "TOOL_DIR=%~dp0"

if not exist "%TOOL_DIR%run_from_config.py" (
    echo =======================================================
    echo [错误] 本脚本必须放在项目目录里运行。
    echo        找不到 %TOOL_DIR%run_from_config.py
    echo.
    echo 如果你的录播在别的文件夹，请把【视频文件】直接拖到本脚本上，
    echo 或双击后手动输入路径。
    echo =======================================================
    pause
    exit /b 1
)

cd /d "%TOOL_DIR%"

REM ---------- 找 Python ----------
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
if not defined PY (
    echo [错误] 没有找到可用的 Python（需要 Pillow）。
    pause
    exit /b 1
)

REM ---------- 检查投稿前置条件 ----------
if not exist "%TOOL_DIR%tools\biliup.exe" (
    echo =======================================================
    echo [错误] 找不到 tools\biliup.exe，无法投稿。
    echo        请从 https://github.com/biliup/biliup/releases 下载
    echo        biliupR-*-x86_64-windows.zip，解压后把 biliup.exe 放进 tools\
    echo =======================================================
    pause
    exit /b 1
)
if not exist "%TOOL_DIR%cookies.json" (
    echo =======================================================
    echo [错误] 找不到 cookies.json，还没登录。
    echo        请先双击运行 登录.bat 扫码登录。
    echo =======================================================
    pause
    exit /b 1
)

REM ---------- 目标文件 ----------
set "TARGET=%~1"
if not defined TARGET goto :ASK_PATH
goto :HAVE_PATH

:ASK_PATH
cls
echo =======================================================
echo            一键出片并投稿
echo =======================================================
echo  处理流程：压制（注入弹幕表情）-> 上传到 B 站
echo.
echo  把【视频文件】或【.xml 弹幕文件】拖到本脚本图标上，
echo  或在此输入完整路径（也可以直接把文件拖进这个窗口）：
echo -------------------------------------------------------
set /p "TARGET=路径: "
if not defined TARGET goto :END

:HAVE_PATH
set "TARGET=%TARGET:"=%"
if not exist "%TARGET%" (
    echo.
    echo [错误] 文件不存在：%TARGET%
    pause
    goto :END
)

echo.
echo =======================================================
echo  一键出片并投稿
echo =======================================================
echo  文件  %TARGET%
echo =======================================================
echo  接下来会：
echo    1) 生成 ASS 字幕并注入弹幕表情
echo    2) 压制视频（可能较慢，请耐心等待）
echo    3) 自动上传到 B 站
echo.
echo  投稿参数来自 config.json 的 upload 段：
echo    分区、标签、标题模板、定时发布时间、封面（视频首帧）
echo.
echo  如果这个文件夹已经投过稿（存在 .biliup_done），
echo  投稿环节会自动跳过，不会重复投稿。
echo -------------------------------------------------------
pause

"%PY%" "%TOOL_DIR%run_from_config.py" "%TARGET%" --mode burn --upload --config "%TOOL_DIR%config.json"

echo.
echo =======================================================
if errorlevel 1 (
    echo  流程结束（有错误，请查看上面的输出）
) else (
    echo  流程结束
)
echo =======================================================
echo.
pause
goto :END

:TRY_PY
if defined PY exit /b 0
if "%~1"=="" exit /b 0
if not exist "%~1" exit /b 0
"%~1" -c "import PIL" >nul 2>nul
if not errorlevel 1 set "PY=%~1"
exit /b 0

:END
endlocal
