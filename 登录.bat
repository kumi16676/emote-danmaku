@echo off
chcp 936 >nul
setlocal enabledelayedexpansion
title B 站登录（biliup 投稿 + bem 表情包）

set "TOOL_DIR=%~dp0"

if not exist "%TOOL_DIR%tools\biliup.exe" (
    echo [错误] 找不到 %TOOL_DIR%tools\biliup.exe
    echo        请先下载 biliup CLI 版放到 tools\ 目录。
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
if not defined PY (
    for /f "delims=" %%p in ('where python 2^>nul') do (
        if not defined PY call :TRY_PY "%%p"
    )
)

cls
echo =======================================================
echo                B 站登录
echo =======================================================
echo.
echo  本项目有两处需要 B 站登录：
echo.
echo    1) biliup  —— 投稿用，必须扫码（要 access_token）
echo    2) bem     —— 拉表情包用，只需要 Cookie
echo.
echo  建议先登录 biliup：登录成功后会自动把凭据同步给 bem，
echo  这样两个功能都不用再单独配 cookie。
echo.
echo -------------------------------------------------------
echo   [1] 登录 biliup（扫码，推荐）
echo       登录成功后自动同步给 bem
echo.
echo   [2] 只登录 bem（粘贴 Cookie 字符串）
echo       适合用别的账号，或已有现成 Cookie
echo.
echo   [3] 只同步（biliup 已登录，把凭据推给 bem）
echo.
echo   [4] 查看当前登录状态
echo.
echo   [0] 退出
echo -------------------------------------------------------
set /p "CHOICE=请选择 [1]: "
REM 重定向输入时 set /p 会带上 \r，用延迟展开去空白后再比较
if not defined CHOICE set "CHOICE=1"
set "CHOICE=!CHOICE: =!"
set "CHOICE=!CHOICE:	=!"
if not defined CHOICE set "CHOICE=1"

if "!CHOICE!"=="0" goto :END
if "!CHOICE!"=="1" goto :LOGIN_BILIUP
if "!CHOICE!"=="2" goto :LOGIN_BEM
if "!CHOICE!"=="3" goto :SYNC_ONLY
if "!CHOICE!"=="4" goto :STATUS
echo 无效选择。
pause
goto :END

REM ============================================================
REM  1) biliup 扫码登录 + 同步 bem
REM ============================================================
:LOGIN_BILIUP
cls
echo =======================================================
echo  biliup 扫码登录
echo =======================================================
echo  接下来会出现菜单，选 3（扫码登录）：
echo.
echo    1) 账号密码登录
echo    2) 短信登录
echo    3) 扫码登录      ^<-- 选这个
echo    4) 浏览器登录
echo    5) 网页Cookie登录 1
echo    6) 网页Cookie登录 2
echo    7) 退出
echo.
echo  扫码成功后会在当前目录生成 cookies.json。
echo  这一步拿到的凭据同时用于投稿和拉表情包。
echo -------------------------------------------------------
pause

"%TOOL_DIR%tools\biliup.exe" login
set "RC=%ERRORLEVEL%"

REM login 失败（非 0）或没生成 cookies.json 都算没登录成功
if not "!RC!"=="0" (
    echo =======================================================
    echo  登录未完成（退出码 !RC!）。
    echo  如果你在菜单里选了 7 或直接关了窗口，忽略这条即可。
    echo =======================================================
    pause
    goto :END
)

echo.
if not exist "%TOOL_DIR%cookies.json" (
    echo =======================================================
    echo  没有生成 cookies.json，登录可能失败或已取消。
    echo =======================================================
    pause
    goto :END
)

echo =======================================================
echo  登录成功，已生成 cookies.json
echo =======================================================
echo.
echo  正在把凭据同步给 bem（表情包下载）…
"%PY%" "%TOOL_DIR%sync_login.py" --sync-bem
if errorlevel 1 (
    echo.
    echo  [警告] 同步给 bem 失败，不影响投稿功能。
    echo         可以稍后单独运行本脚本选 [3] 重试。
) else (
    echo.
    echo  完成：biliup 和 bem 都已登录。
)
echo.
pause
goto :END

REM ============================================================
REM  2) 只登录 bem
REM ============================================================
:LOGIN_BEM
cls
echo =======================================================
echo  只登录 bem（表情包下载）
echo =======================================================
echo  需要粘贴浏览器里的 Cookie 字符串，至少包含：
echo     SESSDATA=...; bili_jct=...; DedeUserID=...
echo.
echo  获取方法：
echo    浏览器登录 B 站 - F12 - 网络 - 随便点一个请求 -
echo    复制请求头里的 Cookie 一整行
echo.
echo  提示：如果你已经登录了 biliup，选 [3] 直接同步更省事。
echo -------------------------------------------------------
echo.
set "CK="
set /p "CK=粘贴 Cookie（直接回车取消）: "
if not defined CK (
    echo 已取消。
    pause
    goto :END
)

"%PY%" "%TOOL_DIR%sync_login.py" --bem-cookie "!CK!"
echo.
pause
goto :END

REM ============================================================
REM  3) 只同步
REM ============================================================
:SYNC_ONLY
cls
echo =======================================================
echo  把 biliup 的凭据同步给 bem
echo =======================================================
echo.
"%PY%" "%TOOL_DIR%sync_login.py" --sync-bem
echo.
pause
goto :END

REM ============================================================
REM  4) 状态
REM ============================================================
:STATUS
cls
echo =======================================================
echo  当前登录状态
echo =======================================================
echo.
"%PY%" "%TOOL_DIR%sync_login.py" --status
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
