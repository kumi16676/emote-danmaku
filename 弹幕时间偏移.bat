@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
title 弹幕时间偏移

set "TOOL_DIR=%~dp0"

REM ---------- 查找 Python（shift_xml.py 只用标准库，不需要 Pillow）----------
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
    echo =======================================================
    echo [错误] 没有找到可用的 Python。
    echo.
    echo 请安装 Python 3.9+ 并勾选 "Add python.exe to PATH"，
    echo 或把便携版 Python 放到:  %TOOL_DIR%python\
    echo =======================================================
    pause
    goto :END
)

if not exist "%TOOL_DIR%shift_xml.py" (
    echo [错误] 同目录下找不到 shift_xml.py
    echo        请把本脚本和 shift_xml.py 放在同一个文件夹里。
    pause
    goto :END
)

REM ---------- 取参数：%1=文件，%2=偏移量（都可省略）----------
set "TARGET=%~1"
set "OFFSET=%~2"

REM 路径没给就提示输入（注意：这之后不能再有 goto 跳回读取输入）
if not defined TARGET (
    echo 请把 .xml 弹幕文件拖到本脚本图标上，
    echo 或在此输入完整路径（也可以直接把文件拖进这个窗口）：
    set /p "TARGET=XML 路径: "
)

if not defined TARGET (
    echo 未提供文件，已退出。
    pause
    goto :END
)

set "TARGET=%TARGET:"=%"
if /i not "%TARGET:~-4%"==".xml" if exist "%TARGET:~0,-4%.xml" set "TARGET=%TARGET:~0,-4%.xml"

if not exist "%TARGET%" (
    echo.
    echo [错误] 文件不存在：%TARGET%
    echo.
    pause
    goto :END
)

echo.
echo =======================================================
echo  文件  %TARGET%
echo =======================================================
if not defined OFFSET (
    echo  偏移量说明：
    echo    正数 = 弹幕变晚（视频前面加了片头）
    echo    负数 = 弹幕变早（录播姬开录晚了、或剪掉了开头）
    echo    格式：-90    1:30    -0:05:00
    echo    直接回车 = 不偏移（只规范化格式）
    echo -------------------------------------------------------
    set /p "OFFSET=偏移量: "
)

echo.
REM set /p 读到空行时变量可能是空格，先去掉空白再判断
set "OFFSET=!OFFSET: =!"
if "!OFFSET!"=="" (
    "%PY%" "%TOOL_DIR%shift_xml.py" "%TARGET%"
) else (
    "%PY%" "%TOOL_DIR%shift_xml.py" "%TARGET%" --offset="!OFFSET!"
)

echo.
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
